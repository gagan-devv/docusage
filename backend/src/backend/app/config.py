from urllib.parse import quote_plus

from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field, SecretStr, model_validator

class Settings(BaseSettings):
    db_user: str = Field(default="docusage", validation_alias="POSTGRES_USER")
    db_password: str = Field(default="yourpassword", validation_alias="POSTGRES_PASSWORD")
    db_host: str = "localhost"
    db_port: int = 5432
    db_name: str = Field(default="docusage", validation_alias="POSTGRES_DB")
    redis_host: str = Field(default="localhost", validation_alias="REDIS_HOST")
    redis_port: int = Field(default=6379, validation_alias="REDIS_PORT")
    redis_password: str = Field(default="", validation_alias="REDIS_PASSWORD")
    hf_token: str = ""
    hf_model_name: str = Field(default="meta-llama/Llama-3.1-8B-Instruct", validation_alias="HF_MODEL_NAME")
    celery_broker_url: str = Field(default="", validation_alias="CELERY_BROKER_URL")
    celery_result_backend: str = Field(default="", validation_alias="CELERY_RESULT_BACKEND")
    mlflow_tracking_uri: str = Field(default="http://localhost:5000", validation_alias="MLFLOW_TRACKING_URI")
    mlflow_experiment_name: str = Field(default="docusage-contract-analysis", validation_alias="MLFLOW_EXPERIMENT_NAME")
    mlflow_enabled: bool = Field(default=True, validation_alias="MLFLOW_ENABLED")
    embedding_model_name: str = Field(default="sentence-transformers/all-mpnet-base-v2", validation_alias="EMBEDDING_MODEL_NAME")
    enable_multi_vector: bool = Field(default=True, validation_alias="ENABLE_MULTI_VECTOR")
    enable_reranker: bool = Field(default=False, validation_alias="ENABLE_RERANKER")
    typesafe_api_key: SecretStr = Field(default=SecretStr(""), validation_alias="TYPESAFE_API_KEY")
    typesafe_base_url: str = Field(default="https://api.typesafe.ai/v1", validation_alias="TYPESAFE_BASE_URL")
    enable_jev_grader: bool = Field(default=True, validation_alias="ENABLE_JEV_GRADER")
    environment: str = Field(default="development", validation_alias="ENVIRONMENT")
    docusage_env: str = Field(default="development", validation_alias="DOCUSAGE_ENV")
    qa_auth_bypass: bool = Field(default=False, validation_alias="QA_AUTH_BYPASS")
    secret_key: SecretStr = Field(default=SecretStr(""), validation_alias="SECRET_KEY")
    clerk_issuer: str = Field(default="", validation_alias="CLERK_ISSUER")
    clerk_jwks_url: str = Field(default="", validation_alias="CLERK_JWKS_URL")
    clerk_authorized_parties: str = Field(
        default="http://localhost:3000,http://127.0.0.1:3000",
        validation_alias="CLERK_AUTHORIZED_PARTIES",
    )
    clerk_audience: str = Field(default="", validation_alias="CLERK_AUDIENCE")
    clerk_jwks_cache_ttl_seconds: int = Field(default=3600, validation_alias="CLERK_JWKS_CACHE_TTL_SECONDS")
    clerk_webhook_secret: SecretStr = Field(default=SecretStr(""), validation_alias="CLERK_WEBHOOK_SECRET")
    cors_origins: str = Field(
        default="http://localhost:3000,http://127.0.0.1:3000",
        validation_alias="CORS_ORIGINS",
    )
    ollama_base_url: str = Field(default="http://localhost:11434", validation_alias="OLLAMA_BASE_URL")
    storage_backend: str = Field(default="r2", validation_alias="STORAGE_BACKEND")
    r2_fallback_enabled: bool = Field(default=True, validation_alias="R2_FALLBACK_ENABLED")
    r2_auto_migrate_enabled: bool = Field(default=True, validation_alias="R2_AUTO_MIGRATE_ENABLED")
    r2_migration_interval_seconds: int = Field(default=300, validation_alias="R2_MIGRATION_INTERVAL_SECONDS")
    r2_account_id: str = Field(default="", validation_alias="R2_ACCOUNT_ID")
    r2_access_key_id: SecretStr = Field(default=SecretStr(""), validation_alias="R2_ACCESS_KEY_ID")
    r2_secret_access_key: SecretStr = Field(default=SecretStr(""), validation_alias="R2_SECRET_ACCESS_KEY")
    r2_bucket_name: str = Field(default="docusage-contracts", validation_alias="R2_BUCKET_NAME")
    r2_endpoint_url: str = Field(default="", validation_alias="R2_ENDPOINT_URL")
    circuit_breaker_failure_threshold: int = Field(
        default=5, validation_alias="CIRCUIT_BREAKER_FAILURE_THRESHOLD"
    )
    circuit_breaker_cooldown_seconds: float = Field(
        default=30.0, validation_alias="CIRCUIT_BREAKER_COOLDOWN_SECONDS"
    )
    circuit_breaker_max_retries: int = Field(
        default=2, validation_alias="CIRCUIT_BREAKER_MAX_RETRIES"
    )
    circuit_breaker_base_backoff_seconds: float = Field(
        default=0.5, validation_alias="CIRCUIT_BREAKER_BASE_BACKOFF_SECONDS"
    )
    circuit_breaker_max_backoff_seconds: float = Field(
        default=8.0, validation_alias="CIRCUIT_BREAKER_MAX_BACKOFF_SECONDS"
    )

    # Platform & BYOK Rate Limits (Package G)
    platform_rpm_limit_workspace: int = Field(default=60, validation_alias="PLATFORM_RPM_LIMIT_WORKSPACE")
    platform_rpm_limit_user: int = Field(default=30, validation_alias="PLATFORM_RPM_LIMIT_USER")
    platform_tpd_limit_workspace: int = Field(default=500_000, validation_alias="PLATFORM_TPD_LIMIT_WORKSPACE")
    platform_tpd_limit_user: int = Field(default=200_000, validation_alias="PLATFORM_TPD_LIMIT_USER")
    platform_max_concurrent_audits_workspace: int = Field(default=5, validation_alias="PLATFORM_MAX_CONCURRENT_AUDITS_WORKSPACE")
    platform_max_concurrent_audits_user: int = Field(default=3, validation_alias="PLATFORM_MAX_CONCURRENT_AUDITS_USER")
    byok_max_concurrent_per_provider: int = Field(default=10, validation_alias="BYOK_MAX_CONCURRENT_PER_PROVIDER")

    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore"
    )

    def build_redis_url(self, db: int = 0) -> str:
        """Build a Redis connection URL using configured host, port, and optional password."""
        if self.redis_password:
            return f"redis://:{quote_plus(self.redis_password)}@{self.redis_host}:{self.redis_port}/{db}"
        return f"redis://{self.redis_host}:{self.redis_port}/{db}"

    @model_validator(mode="after")
    def _populate_celery_urls(self) -> "Settings":
        if not self.celery_broker_url:
            self.celery_broker_url = self.build_redis_url(db=0)
        if not self.celery_result_backend:
            self.celery_result_backend = self.build_redis_url(db=0)
        return self

settings = Settings()