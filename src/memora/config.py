from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Validated Memora configuration."""

    model_config = SettingsConfigDict(
        env_prefix="MEMORA_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    data_dir: Path = Field(default_factory=lambda: Path.home() / ".memora")
    database_path: Path | None = None
    log_level: str = "INFO"
    mcp_transport: str = "stdio"
    agent_token: str | None = None
    http_host: str = "127.0.0.1"
    http_port: int = 8765
    cors_allowed_origins: list[str] = Field(default_factory=lambda: ["http://127.0.0.1:5173"])
    http_auth_token: str | None = None
    vector_backend: str = "disabled"
    vector_provider: str | None = None
    embedding_model: str | None = None
    vector_index_version: str = "1"
    context_default_max_chars: int = Field(default=8000, ge=256, le=64000)
    context_default_max_tokens: int | None = Field(default=None, ge=64, le=32000)
    retention_days: int | None = None

    def resolved_database_path(self) -> Path:
        if self.database_path is not None:
            return self.database_path.expanduser().resolve()
        return self.data_dir.expanduser().resolve() / "memora.db"

    def normalized_transport(self) -> str:
        value = self.mcp_transport.strip().lower()
        if value == "stdio":
            return "stdio"
        if value in {"http", "streamable-http"}:
            return "http"
        raise ValueError(
            f"Unsupported MCP transport '{self.mcp_transport}'. Use 'stdio' or 'http'."
        )
