import os
import uuid
import json
import csv
import io
import asyncio
import threading
import time
from datetime import datetime, timedelta
from typing import List, Optional
from fastapi import FastAPI, File, UploadFile, Depends, HTTPException, WebSocket, WebSocketDisconnect, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from shared.config import settings
from shared.database import get_db, init_db, SessionLocal
from shared.models import TranscodeTask, TaskStatus, VideoCodec, ResolutionProfile
from shared.schemas import TaskResponse, TaskControl
from shared.redis_client import redis_client

app = FastAPI(title="分布式视频转码服务")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

frontend_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "frontend")
if os.path.exists(frontend_dir):
    app.mount("/static", StaticFiles(directory=frontend_dir, html=True), name="frontend")

os.makedirs(settings.UPLOAD_DIR, exist_ok=True)
os.makedirs(settings.OUTPUT_DIR, exist_ok=True)

_monitor_thread = None
_monitor_stop = threading.Event()


def _requeue_task(task: TranscodeTask) -> bool:
    if task.retry_count and task.retry_count >= settings.MAX_RETRY_COUNT:
        task.status = TaskStatus.FAILED
        task.error_message = f"Task failed after {settings.MAX_RETRY_COUNT} retries (worker timeout)"
        task.completed_at = datetime.utcnow()
        return False

    task.status = TaskStatus.QUEUED
    task.retry_count = (task.retry_count or 0) + 1
    task.worker_id = None
    task.started_at = None
    task.last_heartbeat = None

    task_data = {
        "task_id": task.task_id,
        "input_path": task.input_path,
        "output_path": task.output_path,
        "codec": task.codec.value,
        "resolution": task.resolution.value,
        "filename": task.filename,
        "retry_count": task.retry_count
    }

    try:
        redis_client.sync_client.lpush(settings.REDIS_QUEUE_NAME, json.dumps(task_data))
        print(f"[Monitor] Requeued task {task.task_id} (retry {task.retry_count}/{settings.MAX_RETRY_COUNT})")
        return True
    except Exception as e:
        print(f"[Monitor] Failed to requeue task {task.task_id}: {e}")
        task.status = TaskStatus.FAILED
        task.error_message = f"Failed to requeue: {e}"
        task.completed_at = datetime.utcnow()
        return False


def _monitor_loop():
    print(f"[Monitor] Task timeout monitor started (timeout={settings.TASK_TIMEOUT_SECONDS}s)")
    while not _monitor_stop.is_set():
        try:
            db = SessionLocal()
            try:
                cutoff_time = datetime.utcnow() - timedelta(seconds=settings.TASK_TIMEOUT_SECONDS)
                stuck_tasks = db.query(TranscodeTask).filter(
                    TranscodeTask.status.in_([TaskStatus.PROCESSING, TaskStatus.PAUSED, TaskStatus.UPLOADING]),
                    (TranscodeTask.last_heartbeat < cutoff_time) |
                    ((TranscodeTask.last_heartbeat.is_(None)) & (TranscodeTask.started_at < cutoff_time))
                ).all()

                for task in stuck_tasks:
                    print(f"[Monitor] Task {task.task_id} timed out (worker: {task.worker_id})")
                    _requeue_task(task)
                    redis_client.sync_set_progress(task.task_id, task.progress, TaskStatus.QUEUED.value)
                    redis_client.sync_publish_progress(task.task_id, task.progress, TaskStatus.QUEUED.value)

                if stuck_tasks:
                    db.commit()
            finally:
                db.close()
        except Exception as e:
            print(f"[Monitor] Error checking timeouts: {e}")

        _monitor_stop.wait(settings.HEARTBEAT_INTERVAL * 2)
    print("[Monitor] Task timeout monitor stopped")


@app.on_event("startup")
async def startup():
    global _monitor_thread
    init_db()
    _monitor_stop.clear()
    _monitor_thread = threading.Thread(target=_monitor_loop, daemon=True)
    _monitor_thread.start()


@app.on_event("shutdown")
async def shutdown():
    _monitor_stop.set()
    if _monitor_thread:
        _monitor_thread.join(timeout=5)


@app.post("/api/upload", response_model=List[TaskResponse])
async def upload_video(
    file: UploadFile = File(...),
    codec: VideoCodec = VideoCodec.H264,
    resolutions: str = "480p,720p,1080p",
    user_id: Optional[str] = None,
    db: Session = Depends(get_db)
):
    parent_task_id = str(uuid.uuid4())
    ext = os.path.splitext(file.filename)[1]
    input_path = os.path.join(settings.UPLOAD_DIR, f"{parent_task_id}{ext}")

    with open(input_path, "wb") as buffer:
        file_size = 0
        while chunk := await file.read(65536):
            buffer.write(chunk)
            file_size += len(chunk)

    res_list = [r.strip() for r in resolutions.split(",") if r.strip()]
    if not res_list:
        res_list = ["original"]

    tasks = []
    for res in res_list:
        try:
            res_profile = ResolutionProfile(res)
        except ValueError:
            continue

        task_id = str(uuid.uuid4())
        output_path = os.path.join(settings.OUTPUT_DIR, f"{task_id}_{res}{ext}")

        task = TranscodeTask(
            task_id=task_id,
            parent_task_id=parent_task_id,
            filename=file.filename,
            input_path=input_path,
            output_path=output_path,
            codec=codec,
            resolution=res_profile,
            status=TaskStatus.QUEUED,
            file_size=file_size,
            user_id=user_id
        )
        db.add(task)
        tasks.append(task)

        await redis_client.enqueue_task({
            "task_id": task_id,
            "parent_task_id": parent_task_id,
            "input_path": input_path,
            "output_path": output_path,
            "codec": codec.value,
            "resolution": res_profile.value,
            "filename": file.filename
        })

    db.commit()
    for t in tasks:
        db.refresh(t)

    return tasks


@app.get("/api/tasks", response_model=List[TaskResponse])
def list_tasks(
    skip: int = 0,
    limit: int = 100,
    user_id: Optional[str] = None,
    parent_task_id: Optional[str] = None,
    status: Optional[str] = None,
    db: Session = Depends(get_db)
):
    query = db.query(TranscodeTask)
    if user_id:
        query = query.filter(TranscodeTask.user_id == user_id)
    if parent_task_id:
        query = query.filter(TranscodeTask.parent_task_id == parent_task_id)
    if status:
        try:
            status_enum = TaskStatus(status)
            query = query.filter(TranscodeTask.status == status_enum)
        except ValueError:
            pass
    return query.order_by(TranscodeTask.created_at.desc()).offset(skip).limit(limit).all()


@app.get("/api/tasks/{task_id}", response_model=TaskResponse)
def get_task(task_id: str, db: Session = Depends(get_db)):
    task = db.query(TranscodeTask).filter(TranscodeTask.task_id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    return task


@app.post("/api/tasks/{task_id}/control")
async def control_task(task_id: str, control: TaskControl, db: Session = Depends(get_db)):
    task = db.query(TranscodeTask).filter(TranscodeTask.task_id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")

    action = control.action.lower()

    if action == "pause":
        if task.status not in [TaskStatus.PROCESSING]:
            raise HTTPException(status_code=400, detail="Task is not processing")
        task.status = TaskStatus.PAUSED
        await redis_client.set_control(task_id, "pause")

    elif action == "resume":
        if task.status != TaskStatus.PAUSED:
            raise HTTPException(status_code=400, detail="Task is not paused")
        task.status = TaskStatus.PROCESSING
        await redis_client.set_control(task_id, "resume")

    elif action == "cancel":
        if task.status in [TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED]:
            raise HTTPException(status_code=400, detail="Task already finished")
        task.status = TaskStatus.CANCELLED
        await redis_client.set_control(task_id, "cancel")

    else:
        raise HTTPException(status_code=400, detail="Invalid action")

    db.commit()
    return {"status": "success", "action": action}


@app.delete("/api/tasks/{task_id}")
def delete_task(task_id: str, db: Session = Depends(get_db)):
    task = db.query(TranscodeTask).filter(TranscodeTask.task_id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")

    for path in [task.input_path, task.output_path]:
        if path and os.path.exists(path):
            try:
                os.remove(path)
            except:
                pass

    db.delete(task)
    db.commit()
    return {"status": "success"}


@app.get("/api/tasks/export/csv")
def export_tasks_csv(
    user_id: Optional[str] = None,
    status: Optional[str] = None,
    db: Session = Depends(get_db)
):
    query = db.query(TranscodeTask)
    if user_id:
        query = query.filter(TranscodeTask.user_id == user_id)
    if status:
        try:
            status_enum = TaskStatus(status)
            query = query.filter(TranscodeTask.status == status_enum)
        except ValueError:
            pass

    tasks = query.order_by(TranscodeTask.created_at.desc()).all()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "task_id", "parent_task_id", "filename", "codec", "resolution",
        "status", "progress", "current_frame", "total_frames", "fps",
        "duration", "file_size", "output_size", "s3_url", "user_id",
        "worker_id", "retry_count", "created_at", "started_at", "completed_at", "error_message"
    ])

    for t in tasks:
        writer.writerow([
            t.task_id, t.parent_task_id or "", t.filename, t.codec.value,
            t.resolution.value, t.status.value, t.progress,
            t.current_frame or "", t.total_frames or "", t.fps or "",
            t.duration or "", t.file_size or "", t.output_size or "",
            t.s3_url or "", t.user_id or "", t.worker_id or "",
            t.retry_count or 0,
            t.created_at.isoformat() if t.created_at else "",
            t.started_at.isoformat() if t.started_at else "",
            t.completed_at.isoformat() if t.completed_at else "",
            t.error_message or ""
        ])

    output.seek(0)
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename=tasks_{datetime.utcnow().strftime('%Y%m%d_%H%M%S')}.csv"}
    )


@app.websocket("/ws/progress")
async def websocket_progress(websocket: WebSocket):
    await websocket.accept()
    pubsub = redis_client.async_client.pubsub()
    await pubsub.subscribe("progress_updates")

    async def listen_redis():
        try:
            while True:
                message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
                if message:
                    data = json.loads(message["data"])
                    await websocket.send_json(data)
                await asyncio.sleep(0.1)
        except Exception:
            pass

    async def listen_websocket():
        try:
            while True:
                data = await websocket.receive_text()
                if data == "ping":
                    await websocket.send_text("pong")
        except WebSocketDisconnect:
            pass
        except Exception:
            pass

    try:
        task_redis = asyncio.create_task(listen_redis())
        task_ws = asyncio.create_task(listen_websocket())
        done, pending = await asyncio.wait(
            [task_redis, task_ws],
            return_when=asyncio.FIRST_COMPLETED
        )
        for task in pending:
            task.cancel()
    finally:
        try:
            await pubsub.unsubscribe("progress_updates")
        except:
            pass


@app.get("/api/tasks/{task_id}/progress")
async def get_task_progress(task_id: str, db: Session = Depends(get_db)):
    progress = await redis_client.get_progress(task_id)
    task = db.query(TranscodeTask).filter(TranscodeTask.task_id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")

    return {
        "task_id": task_id,
        "progress": progress["progress"] if progress else task.progress,
        "current_frame": task.current_frame,
        "total_frames": task.total_frames,
        "fps": task.fps,
        "status": progress["status"] if progress else task.status.value
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
