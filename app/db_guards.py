"""Database-level guards: posted-entry immutability and period overlap.

Installed both by the Alembic migration (0002) and by ``after_create``
listeners (see app/models.py) so the ``create_all`` path used in tests
gets the same protection as a migrated database.

Guarantees per dialect:

- PostgreSQL: plpgsql triggers block UPDATE/DELETE on posted/reversed
  entries and their lines (the only legal mutation of a posted entry is
  the ``posted -> reversed`` status flip with every other column
  unchanged), and an exclusion constraint over ``daterange`` makes
  overlapping accounting periods impossible even under concurrency.
- SQLite: equivalent BEFORE triggers using ``RAISE(ABORT, ...)``.
  SQLite serializes writers, so the overlap trigger check inside the
  INSERT statement is atomic with respect to other writers.

Draft entries stay mutable/deletable at the DB level (the API exposes no
edit/delete endpoints either way); lines may only be inserted/changed
while their entry is a draft. That is why ``reverse_entry`` creates the
reversal as a draft, flushes its lines, and only then posts it.
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.engine import Connection

# ------------------------------------------------------------------ sqlite

SQLITE_GUARDS: tuple[str, ...] = (
    # Entries: posted/reversed rows cannot be deleted.
    """
    CREATE TRIGGER trg_journal_entries_no_delete_posted
    BEFORE DELETE ON journal_entries
    WHEN OLD.status != 'draft'
    BEGIN
        SELECT RAISE(ABORT, 'posted journal entries are immutable');
    END
    """,
    # Entries: a reversed entry accepts no update at all.
    """
    CREATE TRIGGER trg_journal_entries_no_update_reversed
    BEFORE UPDATE ON journal_entries
    WHEN OLD.status = 'reversed'
    BEGIN
        SELECT RAISE(ABORT, 'reversed journal entries are immutable');
    END
    """,
    # Entries: a posted entry may only flip to reversed, nothing else.
    """
    CREATE TRIGGER trg_journal_entries_posted_only_reverse
    BEFORE UPDATE ON journal_entries
    WHEN OLD.status = 'posted' AND NOT (
        NEW.status = 'reversed'
        AND NEW.id IS OLD.id
        AND NEW.memo IS OLD.memo
        AND NEW.entry_date IS OLD.entry_date
        AND NEW.reversal_of_id IS OLD.reversal_of_id
        AND NEW.idempotency_key IS OLD.idempotency_key
        AND NEW.request_fingerprint IS OLD.request_fingerprint
        AND NEW.posted_at IS OLD.posted_at
        AND NEW.created_at IS OLD.created_at
    )
    BEGIN
        SELECT RAISE(ABORT, 'posted journal entries are immutable');
    END
    """,
    # Entries: drafts may only stay draft or be posted (never jump
    # straight to reversed).
    """
    CREATE TRIGGER trg_journal_entries_draft_transition
    BEFORE UPDATE ON journal_entries
    WHEN OLD.status = 'draft' AND NEW.status NOT IN ('draft', 'posted')
    BEGIN
        SELECT RAISE(ABORT, 'invalid journal entry status transition');
    END
    """,
    # Lines: insert only while the parent entry is a draft.
    """
    CREATE TRIGGER trg_journal_lines_no_insert_posted
    BEFORE INSERT ON journal_lines
    WHEN EXISTS (
        SELECT 1 FROM journal_entries
        WHERE id = NEW.entry_id AND status != 'draft'
    )
    BEGIN
        SELECT RAISE(ABORT, 'lines of posted journal entries are immutable');
    END
    """,
    # Lines: update only while both old and new parents are drafts.
    """
    CREATE TRIGGER trg_journal_lines_no_update_posted
    BEFORE UPDATE ON journal_lines
    WHEN EXISTS (
        SELECT 1 FROM journal_entries
        WHERE id IN (OLD.entry_id, NEW.entry_id) AND status != 'draft'
    )
    BEGIN
        SELECT RAISE(ABORT, 'lines of posted journal entries are immutable');
    END
    """,
    # Lines: delete only while the parent is a draft. A missing parent
    # means FK cascade from deleting a draft entry, which is allowed;
    # deleting a posted entry is blocked by the entry trigger above and
    # the whole statement rolls back.
    """
    CREATE TRIGGER trg_journal_lines_no_delete_posted
    BEFORE DELETE ON journal_lines
    WHEN EXISTS (
        SELECT 1 FROM journal_entries
        WHERE id = OLD.entry_id AND status != 'draft'
    )
    BEGIN
        SELECT RAISE(ABORT, 'lines of posted journal entries are immutable');
    END
    """,
    # Periods: no overlap, checked inside the writing statement.
    """
    CREATE TRIGGER trg_accounting_periods_no_overlap_insert
    BEFORE INSERT ON accounting_periods
    WHEN EXISTS (
        SELECT 1 FROM accounting_periods
        WHERE start_date <= NEW.end_date AND end_date >= NEW.start_date
    )
    BEGIN
        SELECT RAISE(ABORT, 'accounting period overlaps an existing period');
    END
    """,
    """
    CREATE TRIGGER trg_accounting_periods_no_overlap_update
    BEFORE UPDATE OF start_date, end_date ON accounting_periods
    WHEN EXISTS (
        SELECT 1 FROM accounting_periods
        WHERE id != OLD.id
          AND start_date <= NEW.end_date AND end_date >= NEW.start_date
    )
    BEGIN
        SELECT RAISE(ABORT, 'accounting period overlaps an existing period');
    END
    """,
)

SQLITE_GUARD_NAMES: tuple[str, ...] = (
    "trg_journal_entries_no_delete_posted",
    "trg_journal_entries_no_update_reversed",
    "trg_journal_entries_posted_only_reverse",
    "trg_journal_entries_draft_transition",
    "trg_journal_lines_no_insert_posted",
    "trg_journal_lines_no_update_posted",
    "trg_journal_lines_no_delete_posted",
    "trg_accounting_periods_no_overlap_insert",
    "trg_accounting_periods_no_overlap_update",
)

# --------------------------------------------------------------- postgresql

POSTGRES_GUARDS: tuple[str, ...] = (
    """
    CREATE OR REPLACE FUNCTION guard_journal_entry_immutable()
    RETURNS trigger AS $$
    BEGIN
        IF TG_OP = 'DELETE' THEN
            IF OLD.status != 'draft' THEN
                RAISE EXCEPTION 'posted journal entries are immutable'
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN OLD;
        END IF;
        IF OLD.status = 'reversed' THEN
            RAISE EXCEPTION 'reversed journal entries are immutable'
                USING ERRCODE = 'check_violation';
        END IF;
        IF OLD.status = 'posted' AND NOT (
            NEW.status = 'reversed'
            AND NEW.id IS NOT DISTINCT FROM OLD.id
            AND NEW.memo IS NOT DISTINCT FROM OLD.memo
            AND NEW.entry_date IS NOT DISTINCT FROM OLD.entry_date
            AND NEW.reversal_of_id IS NOT DISTINCT FROM OLD.reversal_of_id
            AND NEW.idempotency_key IS NOT DISTINCT FROM OLD.idempotency_key
            AND NEW.request_fingerprint
                IS NOT DISTINCT FROM OLD.request_fingerprint
            AND NEW.posted_at IS NOT DISTINCT FROM OLD.posted_at
            AND NEW.created_at IS NOT DISTINCT FROM OLD.created_at
        ) THEN
            RAISE EXCEPTION 'posted journal entries are immutable'
                USING ERRCODE = 'check_violation';
        END IF;
        IF OLD.status = 'draft' AND NEW.status NOT IN ('draft', 'posted') THEN
            RAISE EXCEPTION 'invalid journal entry status transition'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END;
    $$ LANGUAGE plpgsql
    """,
    """
    CREATE TRIGGER trg_journal_entries_immutable
    BEFORE UPDATE OR DELETE ON journal_entries
    FOR EACH ROW EXECUTE FUNCTION guard_journal_entry_immutable()
    """,
    """
    CREATE OR REPLACE FUNCTION guard_journal_line_immutable()
    RETURNS trigger AS $$
    DECLARE
        parent_status entrystatus;
    BEGIN
        IF TG_OP = 'INSERT' THEN
            SELECT status INTO parent_status FROM journal_entries
            WHERE id = NEW.entry_id;
            IF parent_status IS NOT NULL AND parent_status != 'draft' THEN
                RAISE EXCEPTION
                    'lines of posted journal entries are immutable'
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END IF;
        SELECT status INTO parent_status FROM journal_entries
        WHERE id = OLD.entry_id;
        IF parent_status IS NOT NULL AND parent_status != 'draft' THEN
            RAISE EXCEPTION 'lines of posted journal entries are immutable'
                USING ERRCODE = 'check_violation';
        END IF;
        IF TG_OP = 'UPDATE' AND NEW.entry_id != OLD.entry_id THEN
            SELECT status INTO parent_status FROM journal_entries
            WHERE id = NEW.entry_id;
            IF parent_status IS NOT NULL AND parent_status != 'draft' THEN
                RAISE EXCEPTION
                    'lines of posted journal entries are immutable'
                    USING ERRCODE = 'check_violation';
            END IF;
        END IF;
        IF TG_OP = 'DELETE' THEN
            RETURN OLD;
        END IF;
        RETURN NEW;
    END;
    $$ LANGUAGE plpgsql
    """,
    """
    CREATE TRIGGER trg_journal_lines_immutable
    BEFORE INSERT OR UPDATE OR DELETE ON journal_lines
    FOR EACH ROW EXECUTE FUNCTION guard_journal_line_immutable()
    """,
    # Overlapping periods are impossible, including under concurrency:
    # the exclusion constraint arbitrates between simultaneous writers.
    """
    ALTER TABLE accounting_periods
    ADD CONSTRAINT ex_accounting_periods_no_overlap
    EXCLUDE USING gist (daterange(start_date, end_date, '[]') WITH &&)
    """,
)

POSTGRES_GUARD_DROPS: tuple[str, ...] = (
    "ALTER TABLE accounting_periods "
    "DROP CONSTRAINT IF EXISTS ex_accounting_periods_no_overlap",
    "DROP TRIGGER IF EXISTS trg_journal_lines_immutable ON journal_lines",
    "DROP TRIGGER IF EXISTS trg_journal_entries_immutable ON journal_entries",
    "DROP FUNCTION IF EXISTS guard_journal_line_immutable()",
    "DROP FUNCTION IF EXISTS guard_journal_entry_immutable()",
)


def install_guards(connection: Connection) -> None:
    """Create the guards for the connection's dialect (idempotent-ish).

    Callers run this right after the tables are created (migration or
    ``after_create``), so plain CREATE is correct; re-running against a
    database that already has them will fail loudly instead of silently
    masking drift.
    """
    dialect = connection.dialect.name
    if dialect == "sqlite":
        statements = SQLITE_GUARDS
    elif dialect == "postgresql":
        statements = POSTGRES_GUARDS
    else:  # pragma: no cover - only sqlite/postgresql are supported
        raise RuntimeError(f"unsupported dialect for ledger guards: {dialect}")
    for statement in statements:
        connection.execute(text(statement))


def drop_guards(connection: Connection) -> None:
    dialect = connection.dialect.name
    if dialect == "sqlite":
        statements = tuple(
            f"DROP TRIGGER IF EXISTS {name}" for name in SQLITE_GUARD_NAMES
        )
    elif dialect == "postgresql":
        statements = POSTGRES_GUARD_DROPS
    else:  # pragma: no cover
        raise RuntimeError(f"unsupported dialect for ledger guards: {dialect}")
    for statement in statements:
        connection.execute(text(statement))
