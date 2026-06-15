import enum
from datetime import datetime
from sqlalchemy import Column, Integer, String, DateTime, Float, Enum, Text

from shared.database import Base


class TaskStatus(str, enum.Enum):
    PENDING = "pending"
    QUEUED = "queued"
    PROCESSING = "processing"
    UPLOADING = "uploading"
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class VideoCodec(str, enum.Enum):
    H264 = "h264"
    H265 = "h265"


class ResolutionProfile(str, enum.Enum):
    ORIGINAL = "original"
    P480 = "480p"
    P720 = "720p"
    P1080 = "1080p"
    P1440 = "1440p"
    P2160 = "2160p"


RESOLUTION_MAP = {
    ResolutionProfile.ORIGINAL: None,
    ResolutionProfile.P480: {"width": 854, "height": 480, "bitrate": "1500k"},
    ResolutionProfile.P720: {"width": 1280, "height": 720, "bitrate": "3000k"},
    ResolutionProfile.P1080: {"width": 1920, "height": 1080, "bitrate": "5000k"},
    ResolutionProfile.P1440: {"width": 2560, "height": 1440, "bitrate": "8000k"},
    ResolutionProfile.P2160: {"width": 3840, "height": 2160, "bitrate": "15000k"},
}


class TranscodeTask(Base):
    __tablename__ = "transcode_tasks"

    id = Column(Integer, primary_key=True, index=True)
    task_id = Column(String, unique=True, index=True, nullable=False)
    parent_task_id = Column(String, index=True, nullable=True)
    filename = Column(String, nullable=False)
    input_path = Column(String, nullable=False)
    output_path = Column(String, nullable=True)
    codec = Column(Enum(VideoCodec), default=VideoCodec.H264, nullable=False)
    resolution = Column(Enum(ResolutionProfile), default=ResolutionProfile.ORIGINAL, nullable=False)
    status = Column(Enum(TaskStatus), default=TaskStatus.PENDING, nullable=False)
    progress = Column(Float, default=0.0)
    current_frame = Column(Integer, nullable=True)
    total_frames = Column(Integer, nullable=True)
    fps = Column(Float, nullable=True)
    duration = Column(Float, nullable=True)
    file_size = Column(Integer, nullable=True)
    output_size = Column(Integer, nullable=True)
    s3_url = Column(String, nullable=True)
    user_id = Column(String, index=True, nullable=True)
    worker_id = Column(String, nullable=True)
    error_message = Column(Text, nullable=True)
    last_heartbeat = Column(DateTime, nullable=True)
    retry_count = Column(Integer, default=0)
    created_at = Column(DateTime, default=datetime.utcnow)
    started_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)
