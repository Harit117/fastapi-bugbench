import os


class Settings:
    database_url: str = os.environ.get(
        "DATABASE_URL", "postgresql+asyncpg://shop:shop@localhost:5432/shop"
    )
    redis_url: str = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
    jwt_secret: str = os.environ.get("JWT_SECRET", "dev-secret")
    jwt_ttl_minutes: int = int(os.environ.get("JWT_TTL_MINUTES", "30"))
    admin_username: str = os.environ.get("ADMIN_USERNAME", "admin")
    admin_password: str = os.environ.get("ADMIN_PASSWORD", "admin123")
    product_cache_ttl: int = 300


settings = Settings()
