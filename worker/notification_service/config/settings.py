import os
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import AliasChoices, Field
from pathlib import Path

# Path to the workspace root .env file
ROOT_ENV_FILE = Path(__file__).resolve().parents[5] / ".env"

class Settings(BaseSettings):
    env: str = Field(default="development", validation_alias=AliasChoices("KALP_ENV", "KALPZERO_ENV"))
    
    # Redis configuration with fallback aliases
    redis_url: str = Field(
        default="redis://localhost:6379/0",
        validation_alias=AliasChoices("KALP_REDIS_URL", "KALPZERO_OPS_REDIS_URL", "KALPZERO_REDIS_URL", "REDIS_URL")
    )
    
    # Database configuration with fallback aliases
    database_url: str = Field(
        default="postgresql://postgres:postgres@localhost:5432/kalpzero",
        validation_alias=AliasChoices("KALP_CONTROL_DATABASE_URL", "KALPZERO_CONTROL_DATABASE_URL", "KALPZERO_DATABASE_URL")
    )

    
    model_config = SettingsConfigDict(
        env_file=str(ROOT_ENV_FILE),
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

settings = Settings()
