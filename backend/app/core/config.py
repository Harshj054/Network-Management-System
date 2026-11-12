from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # This deployment's own database. It used to default to `nms_db`, which
    # belongs to a different product sharing this PostgreSQL server -- so any
    # script run without DATABASE_URL in the environment (manage.py, alembic,
    # a one-off shell) silently operated on the wrong data. Every run script
    # exports the variable anyway; the default now agrees with them instead of
    # contradicting them.
    # YOTA: the Docker database on :5433, never the original NMS's nms_db_v2 on :5432.
    DATABASE_URL: str = "postgresql+asyncpg://postgres:postgres@localhost:5433/nms_db_yota"
    APP_NAME: str = "NMS API Core"
    SECRET_KEY: str
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 480
    REDIS_URL: str = "redis://localhost:6379"
    POLL_INTERVAL_SECONDS: int = 60
    FERNET_KEY: str
    ALLOWED_ORIGINS: str = "http://localhost:3000"

    # Used once, on first boot, when the users table is empty.
    INITIAL_ADMIN_USERNAME: str = "admin"
    INITIAL_ADMIN_PASSWORD: str = "admin123"

    # Addresses whose X-Forwarded-For header is believed. Empty means never,
    # and the peer address is recorded instead. A client that can choose what
    # the audit trail records as its own source address can point an
    # investigation at an innocent host, so this is opt-in per proxy.
    AUDIT_TRUSTED_PROXIES: str = ""

    model_config = {"env_file": ".env", "extra": "ignore"}

    @property
    def allowed_origins_list(self) -> list[str]:
        return [o.strip() for o in self.ALLOWED_ORIGINS.split(",") if o.strip()]

    @property
    def trusted_proxies_set(self) -> set[str]:
        return {p.strip() for p in self.AUDIT_TRUSTED_PROXIES.split(",") if p.strip()}


settings = Settings()
