"""db guards: posted-entry immutability triggers, period overlap guard

PostgreSQL: plpgsql triggers on journal_entries/journal_lines plus an
exclusion constraint over daterange for accounting_periods.
SQLite: equivalent BEFORE triggers with RAISE(ABORT, ...); writers are
serialized, so the overlap check inside the INSERT is atomic.

The DDL lives in app.db_guards and is shared with the after_create
listener used by the create_all path, so both routes install identical
guards.

Revision ID: 0002_db_guards
Revises: 0001_initial
Create Date: 2026-12-10
"""

from alembic import op

from app.db_guards import drop_guards, install_guards

revision = "0002_db_guards"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    install_guards(op.get_bind())


def downgrade() -> None:
    drop_guards(op.get_bind())
