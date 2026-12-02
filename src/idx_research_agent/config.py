import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def find_project_root(package: Path, cwd: Path) -> Path:
    """The folder with .env, data/ and secrets/, from whichever folder a command is started."""
    checkout = package.parent.parent  # <root>/src/idx_research_agent
    return checkout if (checkout / "pyproject.toml").is_file() else cwd


PROJECT_ROOT = find_project_root(Path(__file__).resolve().parent, Path.cwd())


def shown_path(path: Path) -> str:
    """For the model and the page: without the home folder, which names the user."""
    return str(path.relative_to(PROJECT_ROOT) if path.is_relative_to(PROJECT_ROOT) else path)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="IDX_AGENT_",
        env_file=PROJECT_ROOT / ".env",
        extra="ignore",
        validate_default=True,
    )

    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_format: Literal["text", "json"] = "text"
    # For a server anyone can open: recorded answers only, and a limit on how many stocks outside
    # the indices are downloaded.
    public: bool = False
    # Disclosure documents saved by hand, one folder per share code (data/ is not in Git).
    disclosure_dir: Path = Path("data/disclosures")

    # Local copies of downloaded data, so repeated runs rarely read Firestore.
    cache_dir: Path = Path("data/cache")
    # Service-account key file of the Firebase project. Without it nothing leaves this computer.
    firestore_credentials: Path | None = None

    # Any OpenAI-compatible chat-completions API. "openrouter/free" picks a free model that
    # supports tool calling.
    llm_base_url: str = "https://openrouter.ai/api/v1"
    llm_model: str = "openrouter/free"
    llm_api_key: SecretStr | None = None  # SecretStr keeps the key out of logs and reprs

    @field_validator("disclosure_dir", "cache_dir", "firestore_credentials")
    @classmethod
    def _from_project_root(cls, value: Path | None) -> Path | None:
        return None if value is None else PROJECT_ROOT / value  # absolute paths stay as they are


# Fields every LogRecord has; anything else was passed via `extra=`.
_STANDARD_FIELDS = set(vars(logging.makeLogRecord({}))) | {"message", "taskName"}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        entry |= {k: v for k, v in vars(record).items() if k not in _STANDARD_FIELDS}
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(entry, default=str)


def configure_logging(level: str = "INFO", fmt: Literal["text", "json"] = "text") -> None:
    handler = logging.StreamHandler()
    if fmt == "json":
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s"))
    # Configure only our package so third-party log levels stay untouched.
    logger = logging.getLogger("idx_research_agent")
    logger.handlers = [handler]
    logger.setLevel(level)
    logger.propagate = False
