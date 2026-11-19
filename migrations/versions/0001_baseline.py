"""baseline: revisión inicial vacía (valida la cadena de migraciones).

Revision ID: 0001_baseline
Revises:
"""

from collections.abc import Sequence

revision: str = "0001_baseline"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Sin cambios de esquema en E1; E2 introduce las primeras tablas."""


def downgrade() -> None:
    """Sin cambios de esquema que revertir."""
