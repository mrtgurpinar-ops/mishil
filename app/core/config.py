from typing import List
import os
from pydantic import Field, field_validator, model_validator

try:
    from pydantic_settings import BaseSettings, SettingsConfigDict
except ImportError:
    from pydantic import BaseModel as BaseSettings
    SettingsConfigDict = dict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore"
    )

    # General App Config
    APP_NAME: str = "mishil"
    APP_TITLE: str = "Mishil API - Baby Sleep & Routines"
    APP_VERSION: str = "4.56.0"
    ENVIRONMENT: str = "development"
    DEBUG: bool = False  # Default False — production-safe. Set DEBUG=True in .env for local dev.
    PORT: int = 8000
    HOST: str = "0.0.0.0"
    API_V1_STR: str = "/api/v1"

    # Security & Authentication
    JWT_SECRET: str = Field(
        default="mishil_default_dev_jwt_secret_key_change_in_production_32_bytes",
        description="Secret key for signing JWT tokens. MUST be overridden in production via JWT_SECRET env var."
    )
    RELAY_HMAC_SECRET: str = Field(
        default="",
        description="Dedicated HMAC secret for WebSocket realtime_token & HTTP relay."
    )
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 43200  # 30 days for mobile apps
    API_KEY_HEADER_NAME: str = "X-Mishil-API-Key"

    # Database
    DATABASE_URL: str = "sqlite:///./mishil.db"

    @field_validator("DATABASE_URL", mode="before")
    @classmethod
    def assemble_db_connection(cls, v: str) -> str:
        if isinstance(v, str):
            if v.startswith("postgres://"):
                return v.replace("postgres://", "postgresql+psycopg2://", 1)
            if v.startswith("postgresql://") and not v.startswith("postgresql+"):
                return v.replace("postgresql://", "postgresql+psycopg2://", 1)
        return v

    @model_validator(mode="after")
    def warn_insecure_defaults(self) -> "Settings":
        """Block startup in production if JWT_SECRET is left at the embedded development default."""
        default_secret = "mishil_default_dev_jwt_secret_key_change_in_production_32_bytes"
        if self.ENVIRONMENT.strip().lower() == "production":
            if self.JWT_SECRET == default_secret:
                raise RuntimeError(
                    "FATAL SECURITY ERROR: JWT_SECRET is set to the default development value in production! "
                    "Set a strong JWT_SECRET environment variable before starting the production server."
                )
            if self.REVENUECAT_WEBHOOK_SECRET in ("", "rc_webhook_secret_example_key"):
                import logging
                logging.getLogger("mishil.config").warning(
                    "SECURITY WARNING: REVENUECAT_WEBHOOK_SECRET is not configured in production; "
                    "incoming RevenueCat webhooks will fail-closed (HTTP 503) until configured."
                )
        return self

    # RevenueCat & Subscription (v4.55.0: Free trial retired -> Intro 1st month paid offer)
    REVENUECAT_WEBHOOK_SECRET: str = "rc_webhook_secret_example_key"
    TRIAL_DURATION_DAYS: int = 0
    INTRO_FIRST_MONTH_PRICE_TRY: float = 49.99

    # Meta (Facebook) Server-Side App Events CAPI Bridge
    META_APP_ID: str = "1093539003520092"
    META_CLIENT_TOKEN: str = "0677cfcf38d59f7d215c61be841091f0"
    META_GRAPH_API_VERSION: str = "v21.0"
    META_CAPI_ENABLED: bool = True

    # Audio & Cry Analysis Constraints
    MAX_AUDIO_UPLOAD_SIZE_BYTES: int = 10 * 1024 * 1024  # 10 MB
    ALLOWED_AUDIO_MIME_TYPES: List[str] = [
        "audio/wav",
        "audio/x-wav",
        "audio/wave",
        "audio/m4a",
        "audio/x-m4a",
        "audio/mp4",
        "audio/mpeg",
        "audio/mp3",
        "audio/aac",
        "application/octet-stream"  # Mobile client upload fallbacks
    ]

    # CORS
    CORS_ORIGINS: List[str] = ["*"]

    # Sounds base URL — override in production if using external CDN
    SOUNDS_BASE_URL: str = ""  # Empty = serve from local /sounds mount


settings = Settings()

