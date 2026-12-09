from __future__ import annotations

from fastapi import FastAPI

from app.api import ledger_error_handler, router
from app.services import LedgerError


def create_app() -> FastAPI:
    app = FastAPI(
        title="Ledger Core",
        description=(
            "Double-entry ledger: accounts, accounting periods, balanced "
            "journal entries with idempotency, posting, reversals and "
            "balance/trial-balance queries. Money is integer cents."
        ),
        version="0.1.0",
    )
    app.add_exception_handler(LedgerError, ledger_error_handler)
    app.include_router(router)
    return app


app = create_app()
