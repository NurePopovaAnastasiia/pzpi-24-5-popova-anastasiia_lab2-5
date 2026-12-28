"""Обмеження джерел записів щоденника."""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_check_constraint(
        "ck_symptoms_source", "symptoms", "source IN ('web','android')"
    )


def downgrade() -> None:
    op.drop_constraint("ck_symptoms_source", "symptoms", type_="check")
