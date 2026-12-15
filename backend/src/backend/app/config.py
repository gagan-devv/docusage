from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field, SecretStr

class Settings(BaseSettings):
    db_user: str = Field(default="docusage", validation_alias="POSTGRES_USER")
    db_password: str = Field(default="yourpassword", validation_alias="POSTGRES_PASSWORD")
    db_host: str = "localhost"
    db_port: int = 5432
    db_name: str = Field(default="docusage", validation_alias="POSTGRES_DB")
    redis_host: str = "localhost"
    redis_port: int = 6379
    hf_token: str = ""
    hf_model_name: str = Field(default="meta-llama/Llama-3.1-8B-Instruct", validation_alias="HF_MODEL_NAME")
    celery_broker_url: str = "redis://localhost:6379/0"
    celery_result_backend: str = "redis://localhost:6379/0"
    mlflow_tracking_uri: str = Field(default="http://localhost:5000", validation_alias="MLFLOW_TRACKING_URI")
    mlflow_experiment_name: str = Field(default="docusage-contract-analysis", validation_alias="MLFLOW_EXPERIMENT_NAME")
    mlflow_enabled: bool = Field(default=True, validation_alias="MLFLOW_ENABLED")
    use_api_embeddings: bool = Field(default=False, validation_alias="USE_API_EMBEDDINGS")
    embedding_model_name: str = Field(default="sentence-transformers/all-mpnet-base-v2", validation_alias="EMBEDDING_MODEL_NAME")
    embedding_api_provider: str = Field(default="gemini", validation_alias="EMBEDDING_API_PROVIDER")
    embedding_api_model: str = Field(default="gemini-embedding-001", validation_alias="EMBEDDING_API_MODEL")
    embedding_dimensions: int = Field(default=768, validation_alias="EMBEDDING_DIMENSIONS")
    gemini_api_key: SecretStr = Field(default=SecretStr(""), validation_alias="GEMINI_API_KEY")
    resend_api_key: str = Field(default="", validation_alias="RESEND_API_KEY")
    resend_from_email: str = Field(default="Docusage Security <onboarding@resend.dev>", validation_alias="RESEND_FROM_EMAIL")
    enable_multi_vector: bool = Field(default=True, validation_alias="ENABLE_MULTI_VECTOR")
    enable_reranker: bool = Field(default=False, validation_alias="ENABLE_RERANKER")
    typesafe_api_key: SecretStr = Field(default=SecretStr(""), validation_alias="TYPESAFE_API_KEY")
    typesafe_base_url: str = Field(default="https://api.typesafe.ai/v1", validation_alias="TYPESAFE_BASE_URL")
    enable_jev_grader: bool = Field(default=True, validation_alias="ENABLE_JEV_GRADER")
    docusage_env: str = Field(default="development", validation_alias="DOCUSAGE_ENV")
    jwt_secret: SecretStr = Field(default=SecretStr(""), validation_alias="JWT_SECRET")
    secret_key: SecretStr = Field(default=SecretStr(""), validation_alias="SECRET_KEY")
    enable_dev_otp: bool = Field(default=False, validation_alias="ENABLE_DEV_OTP")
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

    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore"
    )

settings = Settings()