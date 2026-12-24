from typing import Annotated

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


def _split(value):
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    return value


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    bot_token: SecretStr
    database_url: SecretStr
    admin_ids: Annotated[frozenset[int], NoDecode] = frozenset()
    source_channels: Annotated[frozenset[str], NoDecode] = frozenset()

    log_level: str = "INFO"
    # Telegram's documented bulk limit is about 30 messages per second.
    send_rate: float = Field(25, gt=0, le=30)
    send_workers: int = Field(5, ge=1, le=20)
    job_ttl_days: int = Field(3, ge=1)
    duplicate_window_days: int = Field(14, ge=1)
    report_limit: int = Field(3, ge=1)  # reports that hold an ad until an admin looks
    channel_format: bool = True  # edit new job posts of the channel into the current layout
    web_interval: int = Field(180, ge=60)  # seconds between reads of the public channel page

    @field_validator("admin_ids", mode="before")
    @classmethod
    def _admins(cls, value):
        return _split(value)

    @field_validator("source_channels", mode="before")
    @classmethod
    def _channels(cls, value):
        return [str(c).lower().lstrip("@") for c in _split(value)]

    @property
    def web_channels(self) -> list[str]:
        """Channels given by username, whose public page can be read."""
        return sorted(c for c in self.source_channels if not c.lstrip("-").isdigit())

    def is_source(self, chat_id: int, username: str | None) -> bool:
        return str(chat_id) in self.source_channels or (
            username is not None and username.lower() in self.source_channels
        )
