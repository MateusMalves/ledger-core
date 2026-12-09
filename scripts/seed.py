"""Seed a demo chart of accounts, one open period and one posted entry.

Usage: python -m scripts.seed   (run after `alembic upgrade head`)
"""

from __future__ import annotations

import calendar
from datetime import date

from app.db import SessionLocal
from app.models import AccountType
from app.schemas import LineIn
from app.services import create_account, create_entry, create_period, post_entry


def main() -> None:
    db = SessionLocal()
    try:
        cash = create_account(
            db, code="1000", name="Cash", type_=AccountType.asset, currency="BRL"
        )
        revenue = create_account(
            db, code="4000", name="Revenue", type_=AccountType.income, currency="BRL"
        )
        rent = create_account(
            db,
            code="5000",
            name="Rent expense",
            type_=AccountType.expense,
            currency="BRL",
        )
        today = date.today()
        period = create_period(
            db,
            label=today.strftime("%Y-%m"),
            start_date=today.replace(day=1),
            end_date=today.replace(
                day=calendar.monthrange(today.year, today.month)[1]
            ),
        )
        entry, _ = create_entry(
            db,
            memo="Seed: initial sale",
            entry_date=today,
            lines=[
                LineIn(account_id=cash.id, debit_cents=10_000),
                LineIn(account_id=revenue.id, credit_cents=10_000),
            ],
            idempotency_key="seed-initial-sale",
        )
        post_entry(db, entry.id)
        entry2, _ = create_entry(
            db,
            memo="Seed: pay rent",
            entry_date=today,
            lines=[
                LineIn(account_id=rent.id, debit_cents=2_500),
                LineIn(account_id=cash.id, credit_cents=2_500),
            ],
            idempotency_key="seed-pay-rent",
        )
        post_entry(db, entry2.id)
        print(
            f"period {period.label} created; "
            f"cash={cash.id} revenue={revenue.id} rent={rent.id}"
        )
    finally:
        db.close()


if __name__ == "__main__":
    main()
