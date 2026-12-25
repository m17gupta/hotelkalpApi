from pydantic import model_validator
from pydantic_settings import BaseSettings

from app.core.config import get_settings as get_core_settings


class Settings(BaseSettings):
    MONGODB_URI: str | None = None
    MONGO_URI: str | None = None
    MONGODB_DB: str | None = None
    MASTER_DB_NAME: str | None = None
    JWT_SECRET_KEY: str | None = None
    ADMIN_USERNAME: str = "admin"
    ADMIN_PASSWORD_HASH: str = ""
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60
    OPENAI_API_KEY: str | None = None
    GITHUB_TOKEN: str | None = None  # For Kalpa AI Council GitHub learning
    SENTINEL_MODEL: str = "gpt-4o"
    SENTINEL_CODE_MODEL: str | None = None
    SENTINEL_IMAGE_MODEL: str = "gpt-image-1"
    SENTINEL_VIDEO_MODEL: str = "sora-2"
    # Atlas replica-set discovery can take longer during elections/network jitter.
    MONGODB_SERVER_SELECTION_TIMEOUT_MS: int = 30000
    MONGODB_CONNECT_TIMEOUT_MS: int = 10000
    MONGODB_SOCKET_TIMEOUT_MS: int = 30000
    API_RATE_LIMIT_PER_MINUTE: int = 240
    REFRESH_TOKEN_EXPIRE_DAYS: int = 14
    SESSION_MAX_ACTIVE_PER_USER: int = 20
    REDIS_URL: str | None = None
    REDIS_JOB_QUEUE_KEY: str = "kalpos:jobs"
    JOB_WORKER_CONCURRENCY: int = 2
    JOB_STORE_COLLECTION: str = "async_jobs"
    METRICS_NAMESPACE: str = "kalpos"
    METRICS_ENABLED: bool = True
    TENANT_DEFAULT_MONTHLY_WORKFLOW_RUN_LIMIT: int = 500
    TENANT_DEFAULT_MONTHLY_WEBSITE_LIMIT: int = 80
    TENANT_DEFAULT_MONTHLY_TRAINING_FILE_LIMIT: int = 50000
    AI_TRAINING_UPLOAD_DIR: str = "data/ai_training_uploads"
    KALPZERO_SOURCE_PATH: str = "/Users/upendra/Documents/GitHub/kalpzero"
    # Format: "api_key_one,api_key_two:tenant_id,api_key_three:another_tenant"
    # If tenant_id is provided, that key can only access that tenant in public Sentinel APIs.
    SENTINEL_PUBLIC_API_KEYS: str | None = None

    @model_validator(mode="after")
    def apply_kalpzero_mongo_aliases(self) -> "Settings":
        core = get_core_settings()
        if not self.MONGODB_URI and self.MONGO_URI:
            self.MONGODB_URI = self.MONGO_URI
        if not self.MONGODB_URI:
            self.MONGODB_URI = core.runtime_mongo_url
        if not self.MONGODB_DB and self.MASTER_DB_NAME:
            self.MONGODB_DB = self.MASTER_DB_NAME
        if not self.MONGODB_DB:
            self.MONGODB_DB = getattr(core, "ai_intelligence_master_db", None) or "kalp_master"
        if not self.JWT_SECRET_KEY:
            self.JWT_SECRET_KEY = core.jwt_secret
        if not self.OPENAI_API_KEY:
            self.OPENAI_API_KEY = getattr(core, "openai_api_key", None)
        if not self.REDIS_URL:
            self.REDIS_URL = getattr(core, "redis_url", None)
        return self

    model_config = {"env_file": ".env", "extra": "ignore"}


settings = Settings()
