import json
import redis.asyncio as aioredis
import redis as sync_redis
from typing import Optional

from shared.config import settings


class RedisClient:
    def __init__(self):
        self._async_client: Optional[aioredis.Redis] = None
        self._sync_client: Optional[sync_redis.Redis] = None

    @property
    def async_client(self) -> aioredis.Redis:
        if self._async_client is None:
            self._async_client = aioredis.from_url(settings.REDIS_URL, decode_responses=True)
        return self._async_client

    @property
    def sync_client(self) -> sync_redis.Redis:
        if self._sync_client is None:
            self._sync_client = sync_redis.Redis.from_url(settings.REDIS_URL, decode_responses=True)
        return self._sync_client

    async def enqueue_task(self, task_data: dict):
        await self.async_client.lpush(settings.REDIS_QUEUE_NAME, json.dumps(task_data))

    async def get_progress(self, task_id: str) -> Optional[dict]:
        data = await self.async_client.get(f"{settings.REDIS_PROGRESS_PREFIX}{task_id}")
        return json.loads(data) if data else None

    async def set_progress(self, task_id: str, progress: float, status: str):
        await self.async_client.setex(
            f"{settings.REDIS_PROGRESS_PREFIX}{task_id}",
            3600,
            json.dumps({"progress": progress, "status": status})
        )

    async def publish_progress(self, task_id: str, progress: float, status: str):
        await self.async_client.publish(
            f"progress_updates",
            json.dumps({"task_id": task_id, "progress": progress, "status": status})
        )

    async def set_control(self, task_id: str, action: str):
        await self.async_client.setex(
            f"{settings.REDIS_CONTROL_PREFIX}{task_id}",
            60,
            action
        )

    async def get_control(self, task_id: str) -> Optional[str]:
        return await self.async_client.get(f"{settings.REDIS_CONTROL_PREFIX}{task_id}")

    async def clear_control(self, task_id: str):
        await self.async_client.delete(f"{settings.REDIS_CONTROL_PREFIX}{task_id}")

    def sync_dequeue_task(self, timeout: int = 0) -> Optional[dict]:
        result = self.sync_client.brpop(settings.REDIS_QUEUE_NAME, timeout=timeout)
        if result:
            return json.loads(result[1])
        return None

    def sync_get_control(self, task_id: str) -> Optional[str]:
        return self.sync_client.get(f"{settings.REDIS_CONTROL_PREFIX}{task_id}")

    def sync_set_progress(self, task_id: str, progress: float, status: str):
        self.sync_client.setex(
            f"{settings.REDIS_PROGRESS_PREFIX}{task_id}",
            3600,
            json.dumps({"progress": progress, "status": status})
        )

    def sync_publish_progress(self, task_id: str, progress: float, status: str):
        self.sync_client.publish(
            f"progress_updates",
            json.dumps({"task_id": task_id, "progress": progress, "status": status})
        )


redis_client = RedisClient()
