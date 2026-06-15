import os
import logging
from typing import Optional

import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from shared.config import settings

logger = logging.getLogger(__name__)


class S3Uploader:
    def __init__(self):
        self._client = None
        self._bucket = settings.S3_BUCKET
        self._prefix = settings.S3_PREFIX
        self._enabled = settings.S3_UPLOAD_ENABLED

    def _get_client(self):
        if self._client is None and self._enabled:
            try:
                import boto3
                kwargs = {
                    "aws_access_key_id": settings.S3_ACCESS_KEY,
                    "aws_secret_access_key": settings.S3_SECRET_KEY,
                    "region_name": settings.S3_REGION,
                }
                if settings.S3_ENDPOINT_URL:
                    kwargs["endpoint_url"] = settings.S3_ENDPOINT_URL
                self._client = boto3.client("s3", **kwargs)
            except ImportError:
                logger.error("boto3 not installed, S3 upload disabled")
                self._enabled = False
            except Exception as e:
                logger.error(f"Failed to create S3 client: {e}")
                self._enabled = False
        return self._client

    @property
    def enabled(self) -> bool:
        return self._enabled and bool(settings.S3_BUCKET)

    def upload_file(
        self,
        local_path: str,
        remote_key: Optional[str] = None,
        content_type: str = "video/mp4"
    ) -> Optional[str]:
        if not self.enabled:
            return None

        if not os.path.exists(local_path):
            logger.error(f"Local file not found: {local_path}")
            return None

        client = self._get_client()
        if client is None:
            return None

        if remote_key is None:
            filename = os.path.basename(local_path)
            remote_key = f"{self._prefix}{filename}"

        try:
            file_size = os.path.getsize(local_path)

            if file_size > 100 * 1024 * 1024:
                self._multipart_upload(client, local_path, remote_key, content_type)
            else:
                client.upload_file(
                    local_path,
                    self._bucket,
                    remote_key,
                    ExtraArgs={"ContentType": content_type}
                )

            if settings.S3_ENDPOINT_URL:
                url = f"{settings.S3_ENDPOINT_URL}/{self._bucket}/{remote_key}"
            else:
                url = f"https://{self._bucket}.s3.{settings.S3_REGION}.amazonaws.com/{remote_key}"

            logger.info(f"Uploaded {local_path} to {url}")
            return url

        except Exception as e:
            logger.error(f"Failed to upload {local_path} to S3: {e}")
            return None

    def _multipart_upload(self, client, local_path: str, remote_key: str, content_type: str):
        part_size = 50 * 1024 * 1024
        file_size = os.path.getsize(local_path)

        mpu = client.create_multipart_upload(
            Bucket=self._bucket,
            Key=remote_key,
            ContentType=content_type
        )
        upload_id = mpu["UploadId"]

        parts = []
        part_number = 1

        with open(local_path, "rb") as f:
            while True:
                data = f.read(part_size)
                if not data:
                    break
                part = client.upload_part(
                    Bucket=self._bucket,
                    Key=remote_key,
                    PartNumber=part_number,
                    UploadId=upload_id,
                    Body=data
                )
                parts.append({"PartNumber": part_number, "ETag": part["ETag"]})
                part_number += 1

        client.complete_multipart_upload(
            Bucket=self._bucket,
            Key=remote_key,
            UploadId=upload_id,
            MultipartUpload={"Parts": parts}
        )

    def delete_file(self, remote_key: str) -> bool:
        if not self.enabled:
            return False

        client = self._get_client()
        if client is None:
            return False

        try:
            client.delete_object(Bucket=self._bucket, Key=remote_key)
            return True
        except Exception as e:
            logger.error(f"Failed to delete {remote_key} from S3: {e}")
            return False


s3_uploader = S3Uploader()
