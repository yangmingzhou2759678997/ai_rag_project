from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):

    # =========================
    # LLM
    # =========================
    openai_api_key: str
    openai_base_url: str
    chat_model: str
    openai_temperature: float = 0.1

    # =========================
    # RAG
    # =========================
    embedding_model: str = "BAAI/bge-m3"

    chunk_size: int = 300
    chunk_overlap: int = 30

    recall_top_k: int = 30
    rerank_top_k: int = 5
    rerank_score_threshold: float = 0.10

    # =========================
    # Reranker
    # =========================
    reranker_api_url: str = "https://api.siliconflow.cn/v1/rerank"
    reranker_api_key: str
    reranker_model: str = "BAAI/bge-reranker-v2-m3"

    # =========================
    # PostgreSQL
    # =========================
    db_host: str
    db_port: int = 5432
    db_user: str
    db_password: str
    db_name: str

    # =========================
    # JWT
    # =========================
    SECRET_KEY: str
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60

    # =========================
    # Knowledge Base
    # =========================
    max_upload_size: int = 10_485_760
    allowed_extensions: str = "txt,md,pdf,docx,xlsx"

    # =========================
    # External Tool
    # =========================
    weather_api_timeout: int = 10
    amap_web_key: str
    tavily_api_key: str = ""

    # =========================
    # CORS
    # =========================
    cors_allow_origins: str = (
        "http://localhost:3000,"
        "http://127.0.0.1:3000,"
        "http://127.0.0.1:8000"
    )

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )


settings = Settings()
