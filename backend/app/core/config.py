from pathlib import Path
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[3]
BACKEND_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    APP_NAME: str = "HackFusion Grievance AI"
    APP_VERSION: str = "1.0.0"
    DATABASE_URL: str
    AGENT6_ENVIRONMENT: str = "development"
    AGENT6_EXTERNAL_MODE: str = "mock"
    AGENT6_DRY_RUN: bool = False
    AGENT6_WORKER_POLL_SECONDS: int = 3
    AGENT6_MAX_RETRIES: int = 5
    AGENT6_WEBHOOK_TIMEOUT_SECONDS: float = 10
    AGENT6_WEBHOOK_LOCK_SECONDS: int = 60
    AGENT6_WEBHOOK_PROVIDER: str = "mock"
    N8N_WEBHOOK_URL: str | None = None
    ZAPIER_CATCH_HOOK_URL: str | None = None
    AGENT6_WEBHOOK_SIGNING_SECRET: SecretStr | None = None
    AGENT6_EMAIL_MODE: str = "mock"
    SMTP_HOST: str | None = None
    SMTP_PORT: int = 587
    SMTP_USERNAME: str | None = None
    SMTP_PASSWORD: SecretStr | None = None
    SMTP_FROM_EMAIL: str | None = None
    SMTP_USE_STARTTLS: bool = True
    SMTP_TIMEOUT_SECONDS: float = 10
    AGENT6_WHATSAPP_MODE: str = "mock"
    META_WHATSAPP_ACCESS_TOKEN: SecretStr | None = None
    META_WHATSAPP_PHONE_NUMBER_ID: str | None = None
    META_WHATSAPP_BUSINESS_ACCOUNT_ID: str | None = None
    META_GRAPH_API_VERSION: str | None = None
    META_WHATSAPP_TEMPLATE_NAME: str | None = None
    META_WHATSAPP_TEMPLATE_LANGUAGE: str = "en"

    model_config = SettingsConfigDict(
        env_file=(BACKEND_ROOT / ".env", PROJECT_ROOT / ".env"),
        extra="ignore"
    )


settings = Settings()