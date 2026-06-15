import os
import time
import json
from datetime import datetime, timedelta

import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from shared.config import settings
from shared.database import SessionLocal, init_db
from shared.models import TranscodeTask, TaskStatus
from shared.redis_client import redis_client


class TaskMonitor:
    def __init__(self):
        self._running = True
        self.check_interval = settings.HEARTBEAT_INTERVAL * 2
        self.timeout_seconds = settings.TASK_TIMEOUT_SECONDS
        self.max_retry = settings.MAX_RETRY_COUNT

    def _requeue_task(self, task: TranscodeTask) -> bool:
        if task.retry_count >= self.max_retry:
            task.status = TaskStatus.FAILED
            task.error_message = f"Task failed after {self.max_retry} retries (worker timeout)"
            task.completed_at = datetime.utcnow()
            return False

        task.status = TaskStatus.QUEUED
        task.retry_count = task.retry_count + 1 if task.retry_count else 1
        task.worker_id = None
        task.started_at = None
        task.last_heartbeat = None

        task_data = {
            "task_id": task.task_id,
            "input_path": task.input_path,
            "output_path": task.output_path,
            "codec": task.codec.value,
            "filename": task.filename,
            "retry_count": task.retry_count
        }

        try:
            redis_client.sync_client.lpush(settings.REDIS_QUEUE_NAME, json.dumps(task_data))
            print(f"[{datetime.utcnow()}] Requeued task {task.task_id} (retry {task.retry_count}/{self.max_retry})")
            return True
        except Exception as e:
            print(f"[{datetime.utcnow()}] Failed to requeue task {task.task_id}: {e}")
            task.status = TaskStatus.FAILED
            task.error_message = f"Failed to requeue: {e}"
            task.completed_at = datetime.utcnow()
            return False

    def _check_timeouts(self):
        db = SessionLocal()
        try:
            cutoff_time = datetime.utcnow() - timedelta(seconds=self.timeout_seconds)

            stuck_tasks = db.query(TranscodeTask).filter(
                TranscodeTask.status.in_([TaskStatus.PROCESSING, TaskStatus.PAUSED]),
                (TranscodeTask.last_heartbeat < cutoff_time) | (TranscodeTask.last_heartbeat.is_(None) & (TranscodeTask.started_at < cutoff_time))
            ).all()

            for task in stuck_tasks:
                print(f"[{datetime.utcnow()}] Task {task.task_id} timed out (worker: {task.worker_id})")
                self._requeue_task(task)
                redis_client.sync_set_progress(task.task_id, task.progress, TaskStatus.QUEUED.value)
                redis_client.sync_publish_progress(task.task_id, task.progress, TaskStatus.QUEUED.value)

            if stuck_tasks:
                db.commit()

            return len(stuck_tasks)

        except Exception as e:
            print(f"[{datetime.utcnow()}] Error checking timeouts: {e}")
            db.rollback()
            return 0
        finally:
            db.close()

    def run(self):
        print(f"[{datetime.utcnow()}] Task monitor started")
        print(f"  Check interval: {self.check_interval}s")
        print(f"  Task timeout: {self.timeout_seconds}s")
        print(f"  Max retries: {self.max_retry}")

        while self._running:
            try:
                count = self._check_timeouts()
                if count > 0:
                    print(f"[{datetime.utcnow()}] Recovered {count} timed out tasks")
            except KeyboardInterrupt:
                print(f"[{datetime.utcnow()}] Monitor stopping...")
                self._running = False
                break
            except Exception as e:
                print(f"[{datetime.utcnow()}] Monitor error: {e}")

            time.sleep(self.check_interval)

        print(f"[{datetime.utcnow()}] Task monitor stopped")

    def stop(self):
        self._running = False


def main():
    init_db()
    monitor = TaskMonitor()

    def signal_handler(signum, frame):
        monitor.stop()

    import signal
    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    monitor.run()


if __name__ == "__main__":
    main()
