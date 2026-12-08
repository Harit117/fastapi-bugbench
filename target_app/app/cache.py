import redis.asyncio as redis

from .config import settings

_client = redis.from_url(settings.redis_url, decode_responses=True)


def get_redis() -> redis.Redis:
    return _client


def product_key(product_id: int) -> str:
    return f"product:{product_id}"
