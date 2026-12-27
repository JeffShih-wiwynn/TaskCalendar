from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
ENV_FILE = BACKEND_DIR / ".env"


class Settings(BaseSettings):
    database_url: str = "postgresql+psycopg://calendar:calendar@localhost:5432/calendar"
    frontend_origins: str = (
        "http://localhost:5173,http://localhost:5174,http://localhost:5175,"
        "http://localhost:5176,http://localhost:5177,http://localhost:5178"
    )
    app_base_url: str | None = None
    app_timezone: str = "UTC"
    discord_webhook_url: str | None = None
    google_oauth_client_id: str | None = None
    google_oauth_client_secret: str | None = None
    google_oauth_redirect_uri: str | None = None
    google_token_encryption_key: str | None = None
    google_reconcile_continuation_delay_seconds: float = 2.0
    enable_google_sync_worker: bool = True
    frontend_dist_dir: str | None = None
    jwt_secret_key: str = "change-this-secret-in-production-at-least-32-bytes"
    jwt_algorithm: str = "HS256"
    jwt_access_token_expire_minutes: int = 60 * 24 * 30
    mcp_enabled: bool = True
    mcp_oauth_client_id: str | None = None
    mcp_oauth_client_secret: str | None = None
    mcp_oauth_enable_dcr: bool = False
    mcp_oauth_allowed_redirect_hosts: str = (
        "oauth-redirect.googleusercontent.com,"
        "vertexaisearch.cloud.google.com,"
        "gemini.google.com,"
        "localhost,"
        "127.0.0.1"
    )
    mcp_oauth_auth_code_ttl_seconds: int = 300
    mcp_oauth_access_token_ttl_seconds: int = 3600
    mcp_oauth_refresh_token_ttl_days: int = 30

    @property
    def allowed_frontend_origins(self) -> list[str]:
        return [origin.strip() for origin in self.frontend_origins.split(",") if origin.strip()]

    @property
    def allowed_mcp_redirect_hosts(self) -> list[str]:
        return [
            host.strip().lower()
            for host in self.mcp_oauth_allowed_redirect_hosts.split(",")
            if host.strip()
        ]

    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings = Settings()
