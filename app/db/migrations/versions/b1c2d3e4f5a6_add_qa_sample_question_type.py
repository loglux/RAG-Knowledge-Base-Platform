"""add question_type to qa_samples

Revision ID: b1c2d3e4f5a6
Revises: 4fff0bc2e365
Create Date: 2026-12-13 00:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b1c2d3e4f5a6"
down_revision: Union[str, None] = "4fff0bc2e365"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Apply migration."""
    op.add_column(
        "qa_samples",
        sa.Column(
            "question_type",
            sa.String(length=20),
            nullable=True,
            comment="factual | summary | comparison | multi_hop (optional, for per-type score breakdown)",
        ),
    )


def downgrade() -> None:
    """Revert migration."""
    op.drop_column("qa_samples", "question_type")
