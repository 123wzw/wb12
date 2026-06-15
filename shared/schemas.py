from datetime import datetime
from pydantic import BaseModel
from typing import Optional, List

from shared.models import TaskStatus, VideoCodec, ResolutionProfile


class TaskBase(BaseModel):
    filename: str
    codec: VideoCodec = VideoCodec.H264
    resolutions: List[ResolutionProfile] = [ResolutionProfile.ORIGINAL]


class TaskCreate(TaskBase):
    user_id: Optional[str] = None


class TaskResponse(BaseModel):
    task_id: str
    parent_task_id: Optional[str] = None
    filename: str
    codec: VideoCodec
    resolution: ResolutionProfile = ResolutionProfile.ORIGINAL
    status: TaskStatus
    progress: float
    current_frame: Optional[int] = None
    total_frames: Optional[int] = None
    fps: Optional[float] = None
    duration: Optional[float] = None
    file_size: Optional[int] = None
    output_size: Optional[int] = None
    s3_url: Optional[str] = None
    user_id: Optional[str] = None
    worker_id: Optional[str] = None
    error_message: Optional[str] = None
    retry_count: Optional[int] = 0
    created_at: datetime
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class ProgressUpdate(BaseModel):
    task_id: str
    progress: float
    current_frame: Optional[int] = None
    total_frames: Optional[int] = None
    fps: Optional[float] = None
    status: Optional[TaskStatus] = None


class TaskControl(BaseModel):
    action: str


class MultiResolutionUpload(BaseModel):
    codec: VideoCodec = VideoCodec.H264
    resolutions: List[ResolutionProfile] = [ResolutionProfile.P480, ResolutionProfile.P720, ResolutionProfile.P1080]
    user_id: Optional[str] = None
