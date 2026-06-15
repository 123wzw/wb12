import os
import uuid
import time
import threading
from datetime import datetime
from typing import Optional

import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from shared.config import settings
from shared.database import SessionLocal
from shared.models import TranscodeTask, TaskStatus
from shared.redis_client import redis_client
from shared.s3_uploader import s3_uploader
from worker.transcoder import VideoTranscoder, TranscodeResult, FrameProgress


class TranscodeWorker:
    def __init__(self, worker_id: str = None):
        self.worker_id = worker_id or f"worker-{uuid.uuid4().hex[:8]}"
        self.transcoder = VideoTranscoder()
        self._running = True
        self._current_task_id: str = None
        self._last_control_action: str = None
        self._heartbeat_thread: Optional[threading.Thread] = None
        self._heartbeat_stop = threading.Event()

    def _update_task_status(
        self,
        task_id: str,
        status: TaskStatus = None,
        progress: float = None,
        **kwargs
    ):
        db = SessionLocal()
        try:
            task = db.query(TranscodeTask).filter(TranscodeTask.task_id == task_id).first()
            if task:
                if status:
                    task.status = status
                if progress is not None:
                    task.progress = progress
                for key, value in kwargs.items():
                    setattr(task, key, value)
                if "last_heartbeat" not in kwargs:
                    task.last_heartbeat = datetime.utcnow()
                db.commit()
        finally:
            db.close()

    def _heartbeat_loop(self):
        while not self._heartbeat_stop.is_set():
            if self._current_task_id:
                try:
                    db = SessionLocal()
                    try:
                        task = db.query(TranscodeTask).filter(
                            TranscodeTask.task_id == self._current_task_id
                        ).first()
                        if task:
                            task.last_heartbeat = datetime.utcnow()
                            db.commit()
                    finally:
                        db.close()
                except Exception as e:
                    print(f"Worker {self.worker_id} heartbeat error: {e}")
            time.sleep(settings.HEARTBEAT_INTERVAL)

    def _start_heartbeat(self):
        self._heartbeat_stop.clear()
        self._heartbeat_thread = threading.Thread(target=self._heartbeat_loop, daemon=True)
        self._heartbeat_thread.start()

    def _stop_heartbeat(self):
        self._heartbeat_stop.set()
        if self._heartbeat_thread:
            self._heartbeat_thread.join(timeout=settings.HEARTBEAT_INTERVAL + 2)
            self._heartbeat_thread = None

    def _progress_callback(self, task_id: str, frame_progress: FrameProgress):
        self._update_task_status(
            task_id,
            progress=frame_progress.progress,
            current_frame=frame_progress.current_frame,
            total_frames=frame_progress.total_frames,
            fps=round(frame_progress.fps, 1)
        )
        redis_client.sync_client.setex(
            f"{settings.REDIS_PROGRESS_PREFIX}{task_id}",
            3600,
            f'{{"progress":{frame_progress.progress},"current_frame":{frame_progress.current_frame},"total_frames":{frame_progress.total_frames},"fps":{round(frame_progress.fps, 1)},"status":"{TaskStatus.PROCESSING.value}"}}'
        )
        redis_client.sync_client.publish(
            "progress_updates",
            f'{{"task_id":"{task_id}","progress":{frame_progress.progress},"current_frame":{frame_progress.current_frame},"total_frames":{frame_progress.total_frames},"fps":{round(frame_progress.fps, 1)},"status":"{TaskStatus.PROCESSING.value}"}}'
        )

    def _control_check(self, task_id: str) -> str:
        action = redis_client.sync_get_control(task_id)
        if action in ["pause", "resume", "cancel"]:
            if action == "pause" and self._last_control_action == "pause":
                return None
            if action in ["resume", "cancel"]:
                redis_client.sync_client.delete(f"{settings.REDIS_CONTROL_PREFIX}{task_id}")
            self._last_control_action = action
            return action
        if self._last_control_action == "pause" and action is None:
            self._last_control_action = None
            return "resume"
        return None

    def _upload_to_s3(self, task_id: str, output_path: str, resolution: str) -> Optional[str]:
        if not s3_uploader.enabled:
            return None

        self._update_task_status(task_id, status=TaskStatus.UPLOADING)

        filename = os.path.basename(output_path)
        remote_key = f"{settings.S3_PREFIX}{resolution}/{filename}"

        s3_url = s3_uploader.upload_file(output_path, remote_key=remote_key)
        if s3_url:
            self._update_task_status(task_id, s3_url=s3_url)
            print(f"Worker {self.worker_id} uploaded {task_id} to S3: {s3_url}")
        else:
            print(f"Worker {self.worker_id} S3 upload failed for {task_id}")

        return s3_url

    def _process_task(self, task_data: dict):
        task_id = task_data["task_id"]
        input_path = task_data["input_path"]
        output_path = task_data["output_path"]
        codec = task_data["codec"]
        resolution = task_data.get("resolution", "original")

        self._current_task_id = task_id
        self._last_control_action = None
        redis_client.sync_client.delete(f"{settings.REDIS_CONTROL_PREFIX}{task_id}")

        self._start_heartbeat()

        try:
            self._update_task_status(
                task_id,
                status=TaskStatus.PROCESSING,
                worker_id=self.worker_id,
                started_at=datetime.utcnow(),
                resolution=resolution
            )

            redis_client.sync_set_progress(task_id, 0.0, TaskStatus.PROCESSING.value)
            redis_client.sync_publish_progress(task_id, 0.0, TaskStatus.PROCESSING.value)

            duration = self.transcoder.probe_duration(input_path)
            total_frames = self.transcoder.probe_total_frames(input_path)

            update_kwargs = {}
            if duration:
                update_kwargs["duration"] = duration
            if total_frames:
                update_kwargs["total_frames"] = total_frames
            if update_kwargs:
                self._update_task_status(task_id, **update_kwargs)

            result: TranscodeResult = self.transcoder.transcode(
                input_path=input_path,
                output_path=output_path,
                codec=codec,
                resolution=resolution,
                duration=duration,
                total_frames=total_frames,
                progress_callback=lambda fp: self._progress_callback(task_id, fp),
                control_check=lambda: self._control_check(task_id)
            )

            if result.success:
                s3_url = self._upload_to_s3(task_id, output_path, resolution)

                self._update_task_status(
                    task_id,
                    status=TaskStatus.COMPLETED,
                    progress=100.0,
                    output_size=result.output_size,
                    completed_at=datetime.utcnow()
                )
                redis_client.sync_set_progress(task_id, 100.0, TaskStatus.COMPLETED.value)
                redis_client.sync_publish_progress(task_id, 100.0, TaskStatus.COMPLETED.value)
            else:
                db = SessionLocal()
                try:
                    task = db.query(TranscodeTask).filter(TranscodeTask.task_id == task_id).first()
                    if task and task.status == TaskStatus.CANCELLED:
                        pass
                    else:
                        self._update_task_status(
                            task_id,
                            status=TaskStatus.FAILED,
                            error_message=result.error_message,
                            completed_at=datetime.utcnow()
                        )
                        current_progress = task.progress if task else 0.0
                        redis_client.sync_set_progress(task_id, current_progress, TaskStatus.FAILED.value)
                        redis_client.sync_publish_progress(task_id, current_progress, TaskStatus.FAILED.value)
                finally:
                    db.close()
        finally:
            self._stop_heartbeat()
            self._current_task_id = None

    def run(self):
        print(f"Worker {self.worker_id} started, waiting for tasks...")
        if s3_uploader.enabled:
            print(f"Worker {self.worker_id} S3 upload enabled (bucket: {settings.S3_BUCKET})")

        while self._running:
            try:
                task_data = redis_client.sync_dequeue_task(timeout=5)
                if task_data:
                    print(f"Worker {self.worker_id} received task: {task_data['task_id']} ({task_data.get('resolution', 'original')})")
                    try:
                        self._process_task(task_data)
                        print(f"Worker {self.worker_id} completed task: {task_data['task_id']}")
                    except Exception as e:
                        print(f"Worker {self.worker_id} error processing task: {e}")
                        self._update_task_status(
                            task_data["task_id"],
                            status=TaskStatus.FAILED,
                            error_message=str(e),
                            completed_at=datetime.utcnow()
                        )
            except KeyboardInterrupt:
                print(f"Worker {self.worker_id} stopping...")
                self._running = False
                break
            except Exception as e:
                print(f"Worker {self.worker_id} error: {e}")
                time.sleep(1)

        self._stop_heartbeat()
        print(f"Worker {self.worker_id} stopped")

    def stop(self):
        self._running = False
        self.transcoder.stop()
        self._stop_heartbeat()


def main():
    import argparse
    parser = argparse.ArgumentParser(description="Video Transcode Worker")
    parser.add_argument("--worker-id", help="Worker ID", default=None)
    args = parser.parse_args()

    worker = TranscodeWorker(worker_id=args.worker_id)

    def signal_handler(signum, frame):
        worker.stop()

    import signal
    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    worker.run()


if __name__ == "__main__":
    main()
