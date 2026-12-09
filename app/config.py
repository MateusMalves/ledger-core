from __future__ import annotations

import os


class Settings:
    def __init__(self) -> None:
        self.database_url: str = os.getenv(
            "DATABASE_URL", "sqlite:///./ledger_core.db"
        )
        # Demo-grade shared key. Set LEDGER_API_KEY in real deployments;
        # this is a single-ledger demo, not multi-tenant IAM.
        self.api_key: str = os.getenv("LEDGER_API_KEY", "demo-ledger-key")


settings = Settings()
