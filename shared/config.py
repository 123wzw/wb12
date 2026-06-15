from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    DATABASE_URL: str = "postgresql://postgres:postgres@localhost:5432/video_transcoder"
    REDIS_URL: str = "redis://localhost:6379/0"
    REDIS_QUEUE_NAME: str = "video_transcode_queue"
    REDIS_PROGRESS_PREFIX: str = "transcode_progress:"
    REDIS_CONTROL_PREFIX: str = "transcode_control:"
    UPLOAD_DIR: str = "./uploads"
    OUTPUT_DIR: str = "./outputs"
    FFMPEG_PATH: str = "ffmpeg"
    MAX_WORKERS: int = 4
    HEARTBEAT_INTERVAL: int = 10
    TASK_TIMEOUT_SECONDS: int = 30
    MAX_RETRY_COUNT: int = 3
    CHUNK_SIZE: int = 65536

    S3_ENDPOINT_URL: str = ""
    S3_ACCESS_KEY: str = ""
    S3_SECRET_KEY: str = ""
    S3_BUCKET: str = ""
    S3_REGION: str = "us-east-1"
    S3_PREFIX: str = "transcoded/"
    S3_UPLOAD_ENABLED: bool = False

    class Config:
        env_file = ".env"


settings = Settings()
