-- Runtime roles. Created without LOGIN; deployment (or scripts/dev_db.sh) sets
-- LOGIN and passwords, so no credential ever lives in a migration.
DO $$
DECLARE r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['formaly_app', 'formaly_import', 'formaly_reid', 'formaly_dlp'] LOOP
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE 'CREATE ROLE ' || quote_ident(r) || ' NOLOGIN';
    END IF;
  END LOOP;
END $$;

CREATE SCHEMA vault;      -- identities. Never readable by formaly_app.
CREATE SCHEMA analytics;  -- tokens only, no direct identifiers.

GRANT USAGE ON SCHEMA analytics TO formaly_app, formaly_import, formaly_reid, formaly_dlp;
GRANT USAGE ON SCHEMA vault TO formaly_import, formaly_reid, formaly_dlp;

-- ---------------------------------------------------------------------------
-- Request context. app/db.py sets these per transaction from the verified JWT.
-- Unset context yields NULL, which matches no row.
-- ---------------------------------------------------------------------------
CREATE FUNCTION analytics.ctx_agency() RETURNS text LANGUAGE sql STABLE AS
  $$ SELECT nullif(current_setting('app.agency_id', true), '') $$;
CREATE FUNCTION analytics.ctx_user() RETURNS text LANGUAGE sql STABLE AS
  $$ SELECT nullif(current_setting('app.user_id', true), '') $$;
CREATE FUNCTION analytics.ctx_role() RETURNS text LANGUAGE sql STABLE AS
  $$ SELECT nullif(current_setting('app.role', true), '') $$;

-- ---------------------------------------------------------------------------
-- Analytics zone
-- ---------------------------------------------------------------------------
CREATE TABLE analytics.client_profile (
  client_token   text PRIMARY KEY,
  agency_id      text NOT NULL,
  age            integer,
  gender         text,
  marital_status text,
  num_children   integer,
  updated_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON analytics.client_profile (agency_id);

CREATE TABLE analytics.client_assignment (
  client_token  text NOT NULL REFERENCES analytics.client_profile ON DELETE CASCADE,
  agent_user_id text NOT NULL,
  agency_id     text NOT NULL,
  PRIMARY KEY (client_token, agent_user_id)
);
CREATE INDEX ON analytics.client_assignment (agency_id, agent_user_id);

CREATE TABLE analytics.policies (
  policy_token         text PRIMARY KEY,
  client_token         text NOT NULL REFERENCES analytics.client_profile ON DELETE CASCADE,
  agency_id            text NOT NULL,
  product_type         text NOT NULL,
  managing_company     text NOT NULL,
  status               text,
  balance              numeric(14,2),
  monthly_deposit      numeric(12,2),
  deposit_fee_pct      numeric(6,3),
  accumulation_fee_pct numeric(6,3),
  investment_track     text,
  join_month           smallint CHECK (join_month BETWEEN 1 AND 12),
  join_year            smallint,
  updated_at           timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON analytics.policies (agency_id, client_token);

CREATE TABLE analytics.coverages (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  policy_token  text NOT NULL REFERENCES analytics.policies ON DELETE CASCADE,
  client_token  text NOT NULL,
  agency_id     text NOT NULL,
  coverage_type text NOT NULL,
  amount        numeric(14,2),
  UNIQUE (policy_token, coverage_type)
);
CREATE INDEX ON analytics.coverages (agency_id, client_token);

CREATE TABLE analytics.conversations (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  agency_id    text NOT NULL,
  user_id      text NOT NULL,
  scope        text NOT NULL CHECK (scope IN ('client', 'all')),
  client_token text,
  created_at   timestamptz NOT NULL DEFAULT now(),
  CHECK ((scope = 'client') = (client_token IS NOT NULL))
);
CREATE INDEX ON analytics.conversations (agency_id, user_id, created_at);

-- Message bodies are stored tokenized. Names never reach this table.
CREATE TABLE analytics.messages (
  id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  conversation_id uuid NOT NULL REFERENCES analytics.conversations ON DELETE CASCADE,
  agency_id       text NOT NULL,
  user_id         text NOT NULL,
  role            text NOT NULL CHECK (role IN ('user', 'assistant')),
  content         text NOT NULL,
  created_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON analytics.messages (conversation_id, id);

CREATE TABLE analytics.audit_log (
  id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  at           timestamptz NOT NULL DEFAULT now(),
  agency_id    text NOT NULL,
  user_id      text NOT NULL,
  action       text NOT NULL,
  client_token text,
  request_id   text,
  detail       jsonb NOT NULL DEFAULT '{}'
);
CREATE INDEX ON analytics.audit_log (agency_id, at);

CREATE TABLE analytics.usage_counters (
  agency_id      text NOT NULL,
  day            date NOT NULL,
  requests       integer NOT NULL DEFAULT 0,
  input_tokens   bigint NOT NULL DEFAULT 0,
  output_tokens  bigint NOT NULL DEFAULT 0,
  cost_micro_usd bigint NOT NULL DEFAULT 0,
  PRIMARY KEY (agency_id, day)
);

CREATE TABLE analytics.agency_settings (
  agency_id             text PRIMARY KEY,
  chatbot_enabled       boolean NOT NULL DEFAULT true,
  rate_limit_per_minute integer NOT NULL DEFAULT 30,
  daily_spend_limit_usd numeric(10,2) NOT NULL DEFAULT 50
);

-- Is this client visible to the current principal? Runs with the caller's
-- rights, so the lookup into client_assignment is itself filtered by RLS.
CREATE FUNCTION analytics.can_see_client(p_agency text, p_client text)
RETURNS boolean LANGUAGE sql STABLE AS $$
  SELECT p_agency = analytics.ctx_agency()
     AND ( analytics.ctx_role() = 'agency_admin'
        OR ( analytics.ctx_role() = 'agent'
         AND EXISTS (SELECT 1 FROM analytics.client_assignment a
                      WHERE a.agency_id = p_agency
                        AND a.client_token = p_client
                        AND a.agent_user_id = analytics.ctx_user()) ) )
$$;

-- ---------------------------------------------------------------------------
-- Identity vault. Every personal field is encrypted (AES-256-GCM) by the
-- application before it reaches the database. *_lookup_hmac is a keyed HMAC
-- used only to recognise a re-uploaded client/policy; it is never a token.
-- ---------------------------------------------------------------------------
CREATE TABLE vault.client_identity (
  client_token      text PRIMARY KEY,
  agency_id         text NOT NULL,
  id_number_enc     bytea NOT NULL,
  id_lookup_hmac    bytea NOT NULL,
  first_name_enc    bytea,
  last_name_enc     bytea,
  phone_enc         bytea,
  email_enc         bytea,
  address_enc       bytea,
  date_of_birth_enc bytea,
  created_at        timestamptz NOT NULL DEFAULT now(),
  updated_at        timestamptz NOT NULL DEFAULT now(),
  UNIQUE (agency_id, id_lookup_hmac)
);

CREATE TABLE vault.policy_identity (
  policy_token       text PRIMARY KEY,
  agency_id          text NOT NULL,
  client_token       text NOT NULL REFERENCES vault.client_identity ON DELETE CASCADE,
  managing_company   text NOT NULL,
  policy_number_enc  bytea NOT NULL,
  policy_lookup_hmac bytea NOT NULL,
  created_at         timestamptz NOT NULL DEFAULT now(),
  UNIQUE (agency_id, managing_company, policy_lookup_hmac)
);
CREATE INDEX ON vault.policy_identity (agency_id, client_token);

-- ---------------------------------------------------------------------------
-- Grants. Anything not granted here is denied.
-- ---------------------------------------------------------------------------
GRANT SELECT ON analytics.client_profile, analytics.policies, analytics.coverages TO formaly_app;
GRANT SELECT, INSERT, DELETE ON analytics.client_assignment TO formaly_app;
GRANT SELECT, INSERT, DELETE ON analytics.conversations TO formaly_app;
GRANT SELECT, INSERT ON analytics.messages TO formaly_app;
GRANT SELECT, INSERT ON analytics.audit_log TO formaly_app;
GRANT SELECT, INSERT, UPDATE ON analytics.usage_counters TO formaly_app;
GRANT SELECT ON analytics.agency_settings TO formaly_app;

GRANT SELECT, INSERT, UPDATE, DELETE
  ON analytics.client_profile, analytics.policies, analytics.coverages TO formaly_import;
GRANT SELECT, INSERT ON analytics.client_assignment TO formaly_import;
GRANT INSERT ON analytics.audit_log TO formaly_import;
GRANT SELECT, INSERT, UPDATE ON vault.client_identity, vault.policy_identity TO formaly_import;

GRANT SELECT ON vault.client_identity, vault.policy_identity TO formaly_reid;
GRANT SELECT ON analytics.client_assignment TO formaly_reid;

GRANT SELECT (client_token, agency_id, id_number_enc, first_name_enc, last_name_enc,
              phone_enc, email_enc, address_enc)
  ON vault.client_identity TO formaly_dlp;
GRANT SELECT (policy_token, agency_id, policy_number_enc) ON vault.policy_identity TO formaly_dlp;

-- ---------------------------------------------------------------------------
-- Row-level security. No policy for a role on a table means no rows.
-- ---------------------------------------------------------------------------
ALTER TABLE analytics.client_profile    ENABLE ROW LEVEL SECURITY;
ALTER TABLE analytics.client_assignment ENABLE ROW LEVEL SECURITY;
ALTER TABLE analytics.policies          ENABLE ROW LEVEL SECURITY;
ALTER TABLE analytics.coverages         ENABLE ROW LEVEL SECURITY;
ALTER TABLE analytics.conversations     ENABLE ROW LEVEL SECURITY;
ALTER TABLE analytics.messages          ENABLE ROW LEVEL SECURITY;
ALTER TABLE analytics.audit_log         ENABLE ROW LEVEL SECURITY;
ALTER TABLE analytics.usage_counters    ENABLE ROW LEVEL SECURITY;
ALTER TABLE analytics.agency_settings   ENABLE ROW LEVEL SECURITY;
ALTER TABLE vault.client_identity       ENABLE ROW LEVEL SECURITY;
ALTER TABLE vault.policy_identity       ENABLE ROW LEVEL SECURITY;

-- Client data: agency admins see the agency, agents see their assigned clients.
CREATE POLICY app_read ON analytics.client_profile FOR SELECT TO formaly_app
  USING (analytics.can_see_client(agency_id, client_token));
CREATE POLICY app_read ON analytics.policies FOR SELECT TO formaly_app
  USING (analytics.can_see_client(agency_id, client_token));
CREATE POLICY app_read ON analytics.coverages FOR SELECT TO formaly_app
  USING (analytics.can_see_client(agency_id, client_token));

-- Assignments: an agent sees only their own; only an agency admin may change them.
CREATE POLICY read_own ON analytics.client_assignment FOR SELECT TO formaly_app, formaly_reid
  USING (agency_id = analytics.ctx_agency()
         AND (analytics.ctx_role() = 'agency_admin' OR agent_user_id = analytics.ctx_user()));
CREATE POLICY admin_insert ON analytics.client_assignment FOR INSERT TO formaly_app
  WITH CHECK (agency_id = analytics.ctx_agency() AND analytics.ctx_role() = 'agency_admin');
CREATE POLICY admin_delete ON analytics.client_assignment FOR DELETE TO formaly_app
  USING (agency_id = analytics.ctx_agency() AND analytics.ctx_role() = 'agency_admin');

-- Import service: confined to the uploading user's agency.
CREATE POLICY import_all ON analytics.client_profile FOR ALL TO formaly_import
  USING (agency_id = analytics.ctx_agency()) WITH CHECK (agency_id = analytics.ctx_agency());
CREATE POLICY import_all ON analytics.policies FOR ALL TO formaly_import
  USING (agency_id = analytics.ctx_agency()) WITH CHECK (agency_id = analytics.ctx_agency());
CREATE POLICY import_all ON analytics.coverages FOR ALL TO formaly_import
  USING (agency_id = analytics.ctx_agency()) WITH CHECK (agency_id = analytics.ctx_agency());
CREATE POLICY import_all ON analytics.client_assignment FOR ALL TO formaly_import
  USING (agency_id = analytics.ctx_agency()) WITH CHECK (agency_id = analytics.ctx_agency());
CREATE POLICY import_all ON vault.client_identity FOR ALL TO formaly_import
  USING (agency_id = analytics.ctx_agency()) WITH CHECK (agency_id = analytics.ctx_agency());
CREATE POLICY import_all ON vault.policy_identity FOR ALL TO formaly_import
  USING (agency_id = analytics.ctx_agency()) WITH CHECK (agency_id = analytics.ctx_agency());

-- Re-identification: only clients the principal may see.
CREATE POLICY reid_read ON vault.client_identity FOR SELECT TO formaly_reid
  USING (analytics.can_see_client(agency_id, client_token));
CREATE POLICY reid_read ON vault.policy_identity FOR SELECT TO formaly_reid
  USING (analytics.can_see_client(agency_id, client_token));

-- DLP blocklist: every identity of the agency (an agent may type the name of a
-- colleague's client; it must still be caught). Never crosses agencies.
CREATE POLICY dlp_read ON vault.client_identity FOR SELECT TO formaly_dlp
  USING (agency_id = analytics.ctx_agency());
CREATE POLICY dlp_read ON vault.policy_identity FOR SELECT TO formaly_dlp
  USING (agency_id = analytics.ctx_agency());

-- Conversations belong to the user who had them.
CREATE POLICY own ON analytics.conversations FOR ALL TO formaly_app
  USING (agency_id = analytics.ctx_agency() AND user_id = analytics.ctx_user())
  WITH CHECK (agency_id = analytics.ctx_agency() AND user_id = analytics.ctx_user());
CREATE POLICY own ON analytics.messages FOR ALL TO formaly_app
  USING (agency_id = analytics.ctx_agency() AND user_id = analytics.ctx_user())
  WITH CHECK (agency_id = analytics.ctx_agency() AND user_id = analytics.ctx_user());

-- Audit log: anyone writes their own entries; only agency admins read.
CREATE POLICY write_own ON analytics.audit_log FOR INSERT TO formaly_app, formaly_import
  WITH CHECK (agency_id = analytics.ctx_agency() AND user_id = analytics.ctx_user());
CREATE POLICY admin_read ON analytics.audit_log FOR SELECT TO formaly_app
  USING (agency_id = analytics.ctx_agency() AND analytics.ctx_role() = 'agency_admin');

CREATE POLICY agency ON analytics.usage_counters FOR ALL TO formaly_app
  USING (agency_id = analytics.ctx_agency()) WITH CHECK (agency_id = analytics.ctx_agency());
CREATE POLICY agency ON analytics.agency_settings FOR SELECT TO formaly_app
  USING (agency_id = analytics.ctx_agency());
