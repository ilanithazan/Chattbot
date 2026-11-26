"""Two zones (vault, analytics), four runtime roles, row-level security."""
from pathlib import Path

from alembic import op

revision = "0001"
down_revision = None


def upgrade() -> None:
    sql = (Path(__file__).parent / "0001_init.sql").read_text(encoding="utf-8")
    op.get_bind().exec_driver_sql(sql)


def downgrade() -> None:
    op.execute("DROP SCHEMA IF EXISTS vault CASCADE")
    op.execute("DROP SCHEMA IF EXISTS analytics CASCADE")
