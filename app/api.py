from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Account, AccountingPeriod, EntryStatus, JournalEntry
from app.schemas import (
    AccountCreate,
    AccountOut,
    AccountPatch,
    BalanceOut,
    EntryCreate,
    EntryOut,
    PeriodCreate,
    PeriodOut,
    ReverseIn,
    TrialBalanceOut,
)
from app.security import require_api_key
from app.services import (
    LedgerError,
    account_balance,
    close_period,
    create_account,
    create_entry,
    create_period,
    get_entry_or_404,
    post_entry,
    reverse_entry,
    set_account_active,
    trial_balance,
)

router = APIRouter()


async def ledger_error_handler(_: Request, exc: LedgerError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.message})


@router.get("/health")
def health() -> dict:
    return {"status": "ok"}


# ---------------------------------------------------------------- accounts


@router.post(
    "/accounts",
    response_model=AccountOut,
    status_code=201,
    dependencies=[Depends(require_api_key)],
)
def create_account_endpoint(payload: AccountCreate, db: Session = Depends(get_db)):
    return create_account(
        db,
        code=payload.code,
        name=payload.name,
        type_=payload.type,
        currency=payload.currency,
    )


@router.get(
    "/accounts",
    response_model=list[AccountOut],
    dependencies=[Depends(require_api_key)],
)
def list_accounts(db: Session = Depends(get_db)):
    return db.scalars(select(Account).order_by(Account.code)).all()


@router.patch(
    "/accounts/{account_id}",
    response_model=AccountOut,
    dependencies=[Depends(require_api_key)],
)
def patch_account(
    account_id: str, payload: AccountPatch, db: Session = Depends(get_db)
):
    return set_account_active(db, account_id, payload.is_active)


# ----------------------------------------------------------------- periods


@router.post(
    "/periods",
    response_model=PeriodOut,
    status_code=201,
    dependencies=[Depends(require_api_key)],
)
def create_period_endpoint(payload: PeriodCreate, db: Session = Depends(get_db)):
    return create_period(
        db,
        label=payload.label,
        start_date=payload.start_date,
        end_date=payload.end_date,
    )


@router.get(
    "/periods",
    response_model=list[PeriodOut],
    dependencies=[Depends(require_api_key)],
)
def list_periods(db: Session = Depends(get_db)):
    return db.scalars(
        select(AccountingPeriod).order_by(AccountingPeriod.start_date)
    ).all()


@router.post(
    "/periods/{period_id}/close",
    response_model=PeriodOut,
    dependencies=[Depends(require_api_key)],
)
def close_period_endpoint(period_id: str, db: Session = Depends(get_db)):
    return close_period(db, period_id)


# ------------------------------------------------------------------ entries


@router.post(
    "/entries",
    response_model=EntryOut,
    status_code=201,
    dependencies=[Depends(require_api_key)],
)
def create_entry_endpoint(
    payload: EntryCreate,
    response: Response,
    db: Session = Depends(get_db),
    idempotency_key: str | None = Header(default=None),
):
    entry, replayed = create_entry(
        db,
        memo=payload.memo,
        entry_date=payload.entry_date,
        lines=payload.lines,
        idempotency_key=idempotency_key,
    )
    if replayed:
        response.status_code = 200
    return entry


@router.get(
    "/entries",
    response_model=list[EntryOut],
    dependencies=[Depends(require_api_key)],
)
def list_entries(
    status: EntryStatus | None = Query(default=None),
    db: Session = Depends(get_db),
):
    query = select(JournalEntry).order_by(JournalEntry.created_at)
    if status is not None:
        query = query.where(JournalEntry.status == status)
    return db.scalars(query).all()


@router.get(
    "/entries/{entry_id}",
    response_model=EntryOut,
    dependencies=[Depends(require_api_key)],
)
def get_entry_endpoint(entry_id: str, db: Session = Depends(get_db)):
    return get_entry_or_404(db, entry_id)


@router.post(
    "/entries/{entry_id}/post",
    response_model=EntryOut,
    dependencies=[Depends(require_api_key)],
)
def post_entry_endpoint(entry_id: str, db: Session = Depends(get_db)):
    return post_entry(db, entry_id)


@router.post(
    "/entries/{entry_id}/reverse",
    response_model=EntryOut,
    status_code=201,
    dependencies=[Depends(require_api_key)],
)
def reverse_entry_endpoint(
    entry_id: str, payload: ReverseIn, db: Session = Depends(get_db)
):
    return reverse_entry(
        db, entry_id, entry_date=payload.entry_date, memo=payload.memo
    )


# ----------------------------------------------------------------- balances


@router.get(
    "/accounts/{account_id}/balance",
    response_model=BalanceOut,
    dependencies=[Depends(require_api_key)],
)
def account_balance_endpoint(
    account_id: str,
    as_of: date | None = Query(default=None),
    db: Session = Depends(get_db),
):
    return account_balance(db, account_id, as_of=as_of)


@router.get(
    "/trial-balance",
    response_model=TrialBalanceOut,
    dependencies=[Depends(require_api_key)],
)
def trial_balance_endpoint(
    as_of: date | None = Query(default=None), db: Session = Depends(get_db)
):
    return trial_balance(db, as_of=as_of)
