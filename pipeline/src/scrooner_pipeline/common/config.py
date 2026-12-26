from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# keepalives live with the other transport limits (db/client.py); re-exported for the callers that import them from here
from scrooner_pipeline.db.client import CONNECTION_KEEPALIVE_PARAMS, with_keepalives

__all__ = ["CONNECTION_KEEPALIVE_PARAMS", "Settings", "settings", "with_keepalives"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str

    @field_validator("database_url")
    @classmethod
    def _add_keepalives(cls, value: str) -> str:
        return with_keepalives(value)

    supabase_url: str
    supabase_service_role_key: str
    sec_user_agent: str

    # Market-price vendor (doc 02, resolved 2026-08-17 -- see that doc's
    # decision register). Optional so the pipeline still runs without it
    # (e.g. any job that doesn't touch market prices) -- required only by
    # whatever module actually calls Alpaca.
    alpaca_api_key: str | None = None
    alpaca_api_secret: str | None = None

    # Root CLAUDE.md hard rule (founder 2026-11-17): SEC access is at most 2 requests per second in total for the
    # machine (SEC's own ceiling is 10/s). common/sec_rate.py clamps any configured value, so an env override
    # cannot exceed it; a workflow that fetches on several runners at once lowers this per runner.
    sec_max_requests_per_second: float = 2.0

    # Day 4: local cache dir for bulk zips (companyfacts.zip/submissions.zip),
    # keyed by date since SEC recompiles them nightly (doc 07 §5). Without
    # this, every invocation -- including a resume after a kill, and any
    # small-scope test run -- re-downloads the full ~1.4GB archive from
    # scratch even though most of it gets thrown away or skipped. See
    # doc/learnings/day-04-retry-and-resume.md.
    bulk_zip_cache_dir: Path = Path(".cache/bulk-zips")


settings = Settings()
