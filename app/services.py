from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import (
    Account,
    AccountingPeriod,
    AccountType,
    EntryStatus,
    JournalEntry,
    JournalLine,
)
from app.schemas import LineIn


class LedgerError(Exception):
    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def _now() -> datetime:
    return datetime.now(UTC)


# ---------------------------------------------------------------- accounts


def create_account(
    db: Session, *, code: str, name: str, type_: AccountType, currency: str
) -> Account:
    account = Account(code=code, name=name, type=type_, currency=currency)
    db.add(account)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise LedgerError(
            409, f"account code {code!r} already exists for currency {currency}"
        ) from None
    db.refresh(account)
    return account


def get_account_or_404(db: Session, account_id: str) -> Account:
    account = db.get(Account, account_id)
    if account is None:
        raise LedgerError(404, "account not found")
    return account


def set_account_active(db: Session, account_id: str, is_active: bool) -> Account:
    account = get_account_or_404(db, account_id)
    account.is_active = is_active
    db.commit()
    db.refresh(account)
    return account


# ----------------------------------------------------------------- periods


def create_period(
    db: Session, *, label: str, start_date: date, end_date: date
) -> AccountingPeriod:
    overlap = db.scalar(
        select(AccountingPeriod).where(
            AccountingPeriod.start_date <= end_date,
            AccountingPeriod.end_date >= start_date,
        )
    )
    if overlap is not None:
        raise LedgerError(
            409,
            f"period overlaps existing period {overlap.label!r} "
            f"({overlap.start_date}..{overlap.end_date})",
        )
    period = AccountingPeriod(label=label, start_date=start_date, end_date=end_date)
    db.add(period)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise LedgerError(409, f"period label {label!r} already exists") from None
    db.refresh(period)
    return period


def get_period_or_404(db: Session, period_id: str) -> AccountingPeriod:
    period = db.get(AccountingPeriod, period_id)
    if period is None:
        raise LedgerError(404, "period not found")
    return period


def close_period(db: Session, period_id: str) -> AccountingPeriod:
    period = get_period_or_404(db, period_id)
    if period.closed_at is not None:
        raise LedgerError(409, f"period {period.label!r} is already closed")
    period.closed_at = _now()
    db.commit()
    db.refresh(period)
    return period


def _period_is_closed(db: Session, on: date) -> bool:
    period = db.scalar(
        select(AccountingPeriod).where(
            AccountingPeriod.start_date <= on,
            AccountingPeriod.end_date >= on,
            AccountingPeriod.closed_at.is_not(None),
        )
    )
    return period is not None


# ------------------------------------------------------------------ entries


def _fingerprint(memo: str, entry_date: date, lines: list[LineIn]) -> str:
    payload = {
        "memo": memo,
        "entry_date": entry_date.isoformat(),
        "lines": [
            {
                "account_id": line.account_id,
                "debit_cents": line.debit_cents,
                "credit_cents": line.credit_cents,
                "memo": line.memo,
            }
            for line in lines
        ],
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _validate_lines(db: Session, lines: list[LineIn]) -> None:
    total_debit = sum(line.debit_cents for line in lines)
    total_credit = sum(line.credit_cents for line in lines)
    if total_debit != total_credit or total_debit == 0:
        raise LedgerError(
            422,
            f"entry is not balanced: debits={total_debit} credits={total_credit}",
        )
    for line in lines:
        account = db.get(Account, line.account_id)
        if account is None:
            raise LedgerError(422, f"unknown account_id {line.account_id!r}")
        if not account.is_active:
            raise LedgerError(
                422, f"account {account.code!r} is inactive and cannot be posted to"
            )


def create_entry(
    db: Session,
    *,
    memo: str,
    entry_date: date,
    lines: list[LineIn],
    idempotency_key: str | None = None,
) -> tuple[JournalEntry, bool]:
    """Create a draft entry. Returns (entry, replayed)."""
    fingerprint = _fingerprint(memo, entry_date, lines) if idempotency_key else None
    if idempotency_key:
        existing = db.scalar(
            select(JournalEntry).where(
                JournalEntry.idempotency_key == idempotency_key
            )
        )
        if existing is not None:
            if existing.request_fingerprint != fingerprint:
                raise LedgerError(
                    409,
                    "idempotency key already used with a different payload",
                )
            return existing, True

    _validate_lines(db, lines)
    entry = JournalEntry(
        memo=memo,
        entry_date=entry_date,
        status=EntryStatus.draft,
        idempotency_key=idempotency_key,
        request_fingerprint=fingerprint,
    )
    entry.lines = [
        JournalLine(
            account_id=line.account_id,
            debit_cents=line.debit_cents,
            credit_cents=line.credit_cents,
            memo=line.memo,
            position=position,
        )
        for position, line in enumerate(lines)
    ]
    db.add(entry)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise LedgerError(
            409, "idempotency key already used with a different payload"
        ) from None
    db.refresh(entry)
    return entry, False


def get_entry_or_404(db: Session, entry_id: str) -> JournalEntry:
    entry = db.get(JournalEntry, entry_id)
    if entry is None:
        raise LedgerError(404, "entry not found")
    return entry


def post_entry(db: Session, entry_id: str) -> JournalEntry:
    entry = get_entry_or_404(db, entry_id)
    if entry.status is not EntryStatus.draft:
        raise LedgerError(
            409, f"only draft entries can be posted (status={entry.status.value})"
        )
    if _period_is_closed(db, entry.entry_date):
        raise LedgerError(
            409, f"period containing {entry.entry_date} is closed"
        )
    _validate_lines(
        db,
        [
            LineIn(
                account_id=line.account_id,
                debit_cents=line.debit_cents,
                credit_cents=line.credit_cents,
                memo=line.memo,
            )
            for line in entry.lines
        ],
    )
    entry.status = EntryStatus.posted
    entry.posted_at = _now()
    db.commit()
    db.refresh(entry)
    return entry


def reverse_entry(
    db: Session, entry_id: str, *, entry_date: date, memo: str | None = None
) -> JournalEntry:
    original = get_entry_or_404(db, entry_id)
    if original.status is not EntryStatus.posted:
        raise LedgerError(
            409,
            f"only posted entries can be reversed (status={original.status.value})",
        )
    existing_reversal = db.scalar(
        select(JournalEntry).where(JournalEntry.reversal_of_id == original.id)
    )
    if existing_reversal is not None:
        raise LedgerError(409, "entry has already been reversed")
    if _period_is_closed(db, entry_date):
        raise LedgerError(409, f"period containing {entry_date} is closed")

    reversal = JournalEntry(
        memo=memo or f"Reversal of entry {original.id}: {original.memo}",
        entry_date=entry_date,
        status=EntryStatus.posted,
        reversal_of_id=original.id,
        posted_at=_now(),
    )
    reversal.lines = [
        JournalLine(
            account_id=line.account_id,
            debit_cents=line.credit_cents,
            credit_cents=line.debit_cents,
            memo=line.memo,
            position=line.position,
        )
        for line in original.lines
    ]
    original.status = EntryStatus.reversed
    db.add(reversal)
    db.commit()
    db.refresh(reversal)
    return reversal


# ----------------------------------------------------------------- balances


def _balance_from_totals(account: Account, total_debit: int, total_credit: int) -> int:
    if account.type.normal_balance == "debit":
        return total_debit - total_credit
    return total_credit - total_debit


def account_balance(
    db: Session, account_id: str, *, as_of: date | None = None
) -> dict:
    account = get_account_or_404(db, account_id)
    stmt = (
        select(
            func.coalesce(func.sum(JournalLine.debit_cents), 0),
            func.coalesce(func.sum(JournalLine.credit_cents), 0),
        )
        .join(JournalEntry, JournalLine.entry_id == JournalEntry.id)
        .where(
            JournalLine.account_id == account.id,
            JournalEntry.status.in_([EntryStatus.posted, EntryStatus.reversed]),
        )
    )
    if as_of is not None:
        stmt = stmt.where(JournalEntry.entry_date <= as_of)
    total_debit, total_credit = db.execute(stmt).one()
    return {
        "account_id": account.id,
        "code": account.code,
        "type": account.type,
        "currency": account.currency,
        "normal_balance": account.type.normal_balance,
        "as_of": as_of,
        "total_debit_cents": int(total_debit),
        "total_credit_cents": int(total_credit),
        "balance_cents": _balance_from_totals(
            account, int(total_debit), int(total_credit)
        ),
    }


def trial_balance(db: Session, *, as_of: date | None = None) -> dict:
    accounts = db.scalars(select(Account).order_by(Account.code)).all()
    rows = []
    total_debit = 0
    total_credit = 0
    for account in accounts:
        balance = account_balance(db, account.id, as_of=as_of)
        rows.append(balance)
        total_debit += balance["total_debit_cents"]
        total_credit += balance["total_credit_cents"]
    return {
        "as_of": as_of,
        "accounts": rows,
        "total_debit_cents": total_debit,
        "total_credit_cents": total_credit,
        "balanced": total_debit == total_credit,
    }
