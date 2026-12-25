from typing import Self
from urllib.parse import urlsplit

from pydantic import (
    AnyHttpUrl,
    Field,
    SecretStr,
    TypeAdapter,
    ValidationError,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict


def _is_exact_mcp_url(value: str) -> bool:
    """Whether the address is already in the form Clerk will put in a token's audience."""
    try:
        normalized = str(TypeAdapter(AnyHttpUrl).validate_python(value))
    except ValidationError:
        return False
    url = urlsplit(value)
    return (
        normalized == value
        and value == f"{url.scheme}://{url.netloc}/mcp"
        and "@" not in url.netloc
        and (url.scheme == "https" or url.hostname in ("localhost", "127.0.0.1"))
    )


class Settings(BaseSettings):
    SUPABASE_URL: str
    SUPABASE_SECRET_KEY: str
    CLERK_ISSUER: str
    CLERK_AUTHORIZED_PARTIES: str
    STORAGE_BUCKET: str = "brand-assets"
    ADMIN_EMAILS: str = ""
    CORS_ORIGINS: str = "http://localhost:3001,http://127.0.0.1:3001,http://localhost,http://localhost:3000"

    # Agent access. Off while MCP_SERVER_URL is empty.
    MCP_SERVER_URL: str = ""
    CLERK_SECRET_KEY: SecretStr = SecretStr("")
    # How many Generations a User's Agents can start in any 24 hours, across all
    # their Brands. 0 stops Agents from generating.
    AGENT_DAILY_GENERATION_LIMIT: int = Field(default=50, ge=0, le=100_000)

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
        # Otherwise a startup error would print the secrets.
        hide_input_in_errors=True,
    )

    @model_validator(mode="after")
    def _check_agent_access(self) -> Self:
        if not self.MCP_SERVER_URL:
            return self
        if not _is_exact_mcp_url(self.MCP_SERVER_URL):
            raise ValueError(
                "MCP_SERVER_URL must be the exact address Users give their Agent, such as "
                "https://basar.example.com/mcp: lowercase host, no default port, ending in "
                "/mcp. Only localhost may use http."
            )
        if not self.CLERK_SECRET_KEY.get_secret_value():
            raise ValueError(
                "CLERK_SECRET_KEY is required when MCP_SERVER_URL is set, to check Agent tokens"
            )
        return self


settings = Settings()
