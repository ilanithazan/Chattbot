"""Per-agency request counter for the chat rate limit."""
from alembic import op

revision = "0002"
down_revision = "0001"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE analytics.rate_windows (
          agency_id    text NOT NULL,
          window_start timestamptz NOT NULL,
          requests     integer NOT NULL DEFAULT 0,
          PRIMARY KEY (agency_id, window_start)
        );
        GRANT SELECT, INSERT, UPDATE, DELETE ON analytics.rate_windows TO formaly_app;
        ALTER TABLE analytics.rate_windows ENABLE ROW LEVEL SECURITY;
        CREATE POLICY agency ON analytics.rate_windows FOR ALL TO formaly_app
          USING (agency_id = analytics.ctx_agency()) WITH CHECK (agency_id = analytics.ctx_agency());
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE analytics.rate_windows")
