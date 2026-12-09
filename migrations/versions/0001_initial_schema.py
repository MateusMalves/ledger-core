"""initial schema: accounts, periods, journal entries and lines

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-09
"""

from alembic import op
import sqlalchemy as sa


revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "accounts",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("code", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column(
            "type",
            sa.Enum(
                "asset", "liability", "equity", "income", "expense",
                name="accounttype",
            ),
            nullable=False,
        ),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("code", "currency", name="uq_account_code_currency"),
    )
    op.create_table(
        "accounting_periods",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("label", sa.String(length=32), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("end_date >= start_date", name="ck_period_date_range"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("label"),
    )
    op.create_table(
        "journal_entries",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("memo", sa.String(length=500), nullable=False),
        sa.Column("entry_date", sa.Date(), nullable=False),
        sa.Column(
            "status",
            sa.Enum("draft", "posted", "reversed", name="entrystatus"),
            nullable=False,
        ),
        sa.Column("reversal_of_id", sa.String(length=36), nullable=True),
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("request_fingerprint", sa.String(length=64), nullable=True),
        sa.Column("posted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["reversal_of_id"], ["journal_entries.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("reversal_of_id"),
        sa.UniqueConstraint("idempotency_key"),
    )
    op.create_index(
        "ix_journal_entries_status_date",
        "journal_entries",
        ["status", "entry_date"],
    )
    op.create_table(
        "journal_lines",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("entry_id", sa.String(length=36), nullable=False),
        sa.Column("account_id", sa.String(length=36), nullable=False),
        sa.Column("debit_cents", sa.Integer(), nullable=False),
        sa.Column("credit_cents", sa.Integer(), nullable=False),
        sa.Column("memo", sa.String(length=300), nullable=True),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "debit_cents >= 0 AND credit_cents >= 0",
            name="ck_line_non_negative",
        ),
        sa.CheckConstraint(
            "(debit_cents > 0 AND credit_cents = 0) "
            "OR (debit_cents = 0 AND credit_cents > 0)",
            name="ck_line_one_sided",
        ),
        sa.ForeignKeyConstraint(["account_id"], ["accounts.id"]),
        sa.ForeignKeyConstraint(
            ["entry_id"], ["journal_entries.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("entry_id", "position", name="uq_line_entry_position"),
    )


def downgrade() -> None:
    op.drop_table("journal_lines")
    op.drop_index("ix_journal_entries_status_date", table_name="journal_entries")
    op.drop_table("journal_entries")
    op.drop_table("accounting_periods")
    op.drop_table("accounts")
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        sa.Enum(name="entrystatus").drop(bind, checkfirst=True)
        sa.Enum(name="accounttype").drop(bind, checkfirst=True)
