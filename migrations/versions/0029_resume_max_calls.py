"""Per-resumption cap on real provider calls.

Revision ID: 0029_resume_max_calls
Revises: 0028_generation_resumes

max_calls = 1: exactly ONE request to the provider (no second attempt after an invalid answer, no
in-request retries, and no new automatic resumption if it fails). Default 2 keeps the previous behaviour.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0029_resume_max_calls"
down_revision: str | None = "0028_generation_resumes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE generation_resumes ADD COLUMN max_calls smallint NOT NULL DEFAULT 2 "
        "CONSTRAINT generation_resumes_max_calls CHECK (max_calls BETWEEN 1 AND 2)"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE generation_resumes DROP COLUMN max_calls")
