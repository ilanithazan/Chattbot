"""Import support: id types, owner link, premium, payout type, distributor map, import runs."""
from alembic import op

revision = "0003"
down_revision = "0002"


def upgrade() -> None:
    op.execute(
        """
        -- Passport-identified clients. The lookup HMAC includes the id type.
        ALTER TABLE vault.client_identity
          ADD COLUMN id_type text NOT NULL DEFAULT 'israeli_id'
          CHECK (id_type IN ('israeli_id', 'passport'));

        -- Policy owner, kept only when the owner is a person other than the
        -- insured member. Corporate owners are not stored.
        ALTER TABLE vault.policy_identity
          ADD COLUMN owner_id_enc bytea,
          ADD COLUMN owner_id_type text CHECK (owner_id_type IN ('israeli_id', 'passport')),
          ADD COLUMN owner_name_enc bytea;
        GRANT SELECT (owner_id_enc, owner_name_enc) ON vault.policy_identity TO formaly_dlp;

        -- Har HaBituach premium is kept apart from pension deposits.
        ALTER TABLE analytics.policies ADD COLUMN monthly_premium numeric(12,2);

        -- A policy can hold several covers of one type (e.g. lump sum and monthly).
        ALTER TABLE analytics.coverages
          ADD COLUMN payout_type text CHECK (payout_type IN ('monthly', 'lump_sum'));
        ALTER TABLE analytics.coverages DROP CONSTRAINT coverages_policy_token_coverage_type_key;

        -- Admin-maintained: which agent a managing company's distributor number belongs to.
        CREATE TABLE analytics.distributor_map (
          agency_id          text NOT NULL,
          managing_company   text NOT NULL,
          distributor_number text NOT NULL,
          agent_user_id      text NOT NULL,
          PRIMARY KEY (agency_id, managing_company, distributor_number)
        );
        GRANT SELECT, INSERT, UPDATE, DELETE ON analytics.distributor_map TO formaly_app;
        GRANT SELECT ON analytics.distributor_map TO formaly_import;
        ALTER TABLE analytics.distributor_map ENABLE ROW LEVEL SECURITY;
        CREATE POLICY admin_all ON analytics.distributor_map FOR ALL TO formaly_app
          USING (agency_id = analytics.ctx_agency() AND analytics.ctx_role() = 'agency_admin')
          WITH CHECK (agency_id = analytics.ctx_agency() AND analytics.ctx_role() = 'agency_admin');
        CREATE POLICY import_read ON analytics.distributor_map FOR SELECT TO formaly_import
          USING (agency_id = analytics.ctx_agency());

        -- One row per upload: counts and rejection categories only. No file
        -- name, no file content, no identifier.
        CREATE TABLE analytics.import_runs (
          id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          at              timestamptz NOT NULL DEFAULT now(),
          agency_id       text NOT NULL,
          user_id         text NOT NULL,
          source          text NOT NULL,
          clients_found   integer NOT NULL,
          clients_new     integer NOT NULL,
          policies_new    integer NOT NULL,
          policies_updated integer NOT NULL,
          rows_rejected   integer NOT NULL,
          rejections      jsonb NOT NULL DEFAULT '{}'
        );
        GRANT SELECT, INSERT ON analytics.import_runs TO formaly_import;
        GRANT SELECT ON analytics.import_runs TO formaly_app;
        ALTER TABLE analytics.import_runs ENABLE ROW LEVEL SECURITY;
        CREATE POLICY import_write ON analytics.import_runs FOR ALL TO formaly_import
          USING (agency_id = analytics.ctx_agency())
          WITH CHECK (agency_id = analytics.ctx_agency() AND user_id = analytics.ctx_user());
        CREATE POLICY read_own_or_admin ON analytics.import_runs FOR SELECT TO formaly_app
          USING (agency_id = analytics.ctx_agency()
                 AND (analytics.ctx_role() = 'agency_admin' OR user_id = analytics.ctx_user()));
        """
    )


def downgrade() -> None:
    raise NotImplementedError
