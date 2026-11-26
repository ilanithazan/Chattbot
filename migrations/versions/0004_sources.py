"""Where a fee and a payout type came from."""
from alembic import op

revision = "0004"
down_revision = "0003"


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE analytics.policies
          ADD COLUMN deposit_fee_source text CHECK (deposit_fee_source IN ('structure', 'actual')),
          ADD COLUMN accumulation_fee_source text CHECK (accumulation_fee_source IN ('structure', 'actual'));
        ALTER TABLE analytics.coverages
          ADD COLUMN payout_type_source text CHECK (payout_type_source IN ('file', 'default'));
        ALTER TABLE analytics.import_runs ADD COLUMN clients_assigned_to_others integer NOT NULL DEFAULT 0;
        """
    )


def downgrade() -> None:
    raise NotImplementedError
