from cryptography.fernet import Fernet
from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=("../.env", ".env"), extra="ignore", hide_input_in_errors=True)

    database_url: str = "postgresql://triage:triage@localhost:5433/triage"
    # No default on purpose: without a key the app must not start and store PII.
    encryption_key: str

    # No key: the offline fake model is used, and the UI says so.
    gemini_api_key: str = ""
    gemini_models: str = "gemini-3.1-flash-lite,gemini-3.5-flash-lite"  # primary, then fallbacks
    # Free-tier limits differ by account and change often. Check yours in AI Studio.
    requests_per_minute: int = 15
    requests_per_day: int = 500
    ai_timeout_seconds: float = 60

    # Needed to shortlist, reveal an identity or open an original file. Empty = nobody can.
    recruiter_token: str = ""

    max_request_bytes: int = 300 * 1024 * 1024
    max_file_bytes: int = 10 * 1024 * 1024
    max_unpacked_bytes: int = 500 * 1024 * 1024
    max_files: int = 500

    worker_threads: int = 4
    lease_seconds: float = 60
    max_attempts: int = 5

    @field_validator("encryption_key")
    @classmethod
    def _valid_key(cls, value: str) -> str:
        try:
            Fernet(value)
        except ValueError:
            # hide_input_in_errors keeps the bad value out of the logs.
            raise ValueError("ENCRYPTION_KEY is missing or invalid; run scripts/setup.sh") from None
        return value


settings = Settings()
