from cryptography.fernet import Fernet
from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=("../.env", ".env"), extra="ignore")

    database_url: str = "postgresql://triage:triage@localhost:5433/triage"
    # No default on purpose: without a key the app must not start and store PII.
    encryption_key: str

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
            # Raised without the value, so a bad key never reaches the logs.
            raise ValueError("ENCRYPTION_KEY is missing or invalid; run scripts/setup.sh") from None
        return value


settings = Settings()
