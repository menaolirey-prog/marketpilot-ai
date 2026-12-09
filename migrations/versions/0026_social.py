"""Social connections (official OAuth), simulator and real publishing modes with four-eyes confirmation.

Revision ID: 0026_social
Revises: 0025_reel_jobs

- social_connections: one row per authorised Facebook Page, Instagram account or LinkedIn author.
  Real connections keep the token sealed (AES-GCM, key outside the database); simulator ones have none.
- oauth_states: single-use, short-lived, stored as a hash.
- publications gain mode SIMULADOR / REAL, LinkedIn, the connection, and a confirmation: a REAL
  publication can only be sent after a DIFFERENT person with the approver or owner role confirms it.
  «enviando» is written before calling the network; if the process dies there the row goes to
  «revisar» (a person checks the page) and is never retried automatically: nothing is posted twice.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0026_social"
down_revision: str | None = "0025_reel_jobs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CTX = "tenant_id = app_current_tenant()"
_READ = "(app_actor_has_role(ARRAY['viewer', 'editor', 'approver', 'admin', 'owner']) OR app_actor_is_system())"
_ADMINS = "app_actor_has_role(ARRAY['admin', 'owner'])"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE social_connections (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE RESTRICT,
            provider text NOT NULL CHECK (provider IN ('meta', 'linkedin')),
            kind text NOT NULL CHECK (kind IN ('facebook_page', 'instagram', 'linkedin_member', 'linkedin_organization')),
            external_id text NOT NULL CHECK (char_length(external_id) BETWEEN 1 AND 120),
            display_name text NOT NULL CHECK (char_length(display_name) BETWEEN 1 AND 160),
            page_id text CHECK (page_id IS NULL OR char_length(page_id) <= 60),
            mode text NOT NULL CHECK (mode IN ('simulador', 'real')),
            token_ciphertext bytea,
            token_expires_at timestamptz,
            status text NOT NULL DEFAULT 'activa' CHECK (status IN ('activa', 'revocada')),
            created_by uuid NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
            created_at timestamptz NOT NULL DEFAULT now(),
            revoked_at timestamptz,
            UNIQUE (tenant_id, id),
            CONSTRAINT social_token_mode CHECK ((token_ciphertext IS NOT NULL) = (mode = 'real' AND status = 'activa')),
            CONSTRAINT social_kind_provider CHECK ((provider = 'meta') = (kind IN ('facebook_page', 'instagram'))),
            CONSTRAINT social_revoked CHECK ((status = 'revocada') = (revoked_at IS NOT NULL))
        )
        """
    )
    op.execute(
        "CREATE UNIQUE INDEX social_connections_active ON social_connections "
        "(tenant_id, kind, external_id, mode) WHERE status = 'activa'"
    )
    op.execute(
        """
        CREATE TABLE oauth_states (
            state_hash text PRIMARY KEY CHECK (state_hash ~ '^[0-9a-f]{64}$'),
            tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE RESTRICT,
            provider text NOT NULL CHECK (provider IN ('meta', 'linkedin')),
            organization boolean NOT NULL DEFAULT false,
            created_by uuid NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
            created_at timestamptz NOT NULL DEFAULT now(),
            expires_at timestamptz NOT NULL,
            used_at timestamptz,
            CONSTRAINT oauth_states_ttl CHECK (expires_at <= created_at + interval '15 minutes')
        )
        """
    )
    for table, grants, policies in (
        ("social_connections", "SELECT, INSERT, UPDATE", {
            "select": f"FOR SELECT TO mp_app USING ({_CTX} AND {_READ})",
            "insert": f"FOR INSERT TO mp_app WITH CHECK ({_CTX} AND {_ADMINS} AND created_by = app_actor_user())",
            "update": f"FOR UPDATE TO mp_app USING ({_CTX} AND {_ADMINS}) WITH CHECK ({_CTX} AND {_ADMINS})",
        }),
        ("oauth_states", "SELECT, INSERT, UPDATE", {
            "select": f"FOR SELECT TO mp_app USING ({_CTX} AND ({_ADMINS} OR app_actor_is_system()))",
            "insert": f"FOR INSERT TO mp_app WITH CHECK ({_CTX} AND {_ADMINS} AND created_by = app_actor_user())",
            "update": f"FOR UPDATE TO mp_app USING ({_CTX} AND app_actor_is_system()) WITH CHECK ({_CTX} AND app_actor_is_system())",
        }),
    ):  # fmt: skip
        op.execute(f"REVOKE ALL ON TABLE {table} FROM PUBLIC, mp_app")
        op.execute(f"GRANT {grants} ON TABLE {table} TO mp_app")
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        for name, body in policies.items():
            op.execute(f"CREATE POLICY {table}_{name} ON {table} {body}")
        op.execute(
            f"CREATE TRIGGER {table}_no_delete BEFORE DELETE OR TRUNCATE ON {table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION camp_reject_change()"
        )

    op.execute("ALTER TABLE publications DROP CONSTRAINT publications_mode")
    op.execute("ALTER TABLE publications DROP CONSTRAINT publications_channel")
    op.execute("ALTER TABLE publications DROP CONSTRAINT publications_status")
    op.execute(
        "ALTER TABLE publications ADD CONSTRAINT publications_mode CHECK (mode IN ('DEMO', 'SIMULADOR', 'REAL'))"
    )
    op.execute(
        "ALTER TABLE publications ADD CONSTRAINT publications_channel CHECK (channel IN ('instagram', 'facebook', 'linkedin'))"
    )
    op.execute(
        "ALTER TABLE publications ADD CONSTRAINT publications_status CHECK "
        "(status IN ('programada', 'enviando', 'publicada', 'cancelada', 'fallida', 'revisar'))"
    )
    op.execute("ALTER TABLE publications ADD COLUMN connection_id uuid")
    op.execute(
        "ALTER TABLE publications ADD COLUMN confirmed_by uuid REFERENCES users (id) ON DELETE RESTRICT"
    )
    op.execute("ALTER TABLE publications ADD COLUMN confirmed_at timestamptz")
    op.execute(
        "ALTER TABLE publications ADD CONSTRAINT publications_connection_fk FOREIGN KEY (tenant_id, connection_id) "
        "REFERENCES social_connections (tenant_id, id) ON DELETE RESTRICT"
    )
    op.execute(
        "ALTER TABLE publications ADD CONSTRAINT publications_connection CHECK ((mode = 'DEMO') = (connection_id IS NULL))"
    )
    op.execute(
        "ALTER TABLE publications ADD CONSTRAINT publications_confirmation CHECK ("
        "(confirmed_by IS NULL) = (confirmed_at IS NULL) AND (confirmed_by IS NULL OR "
        "(mode = 'REAL' AND confirmed_by <> scheduled_by)))"
    )
    op.execute("DROP INDEX publications_once")
    op.execute(
        "CREATE UNIQUE INDEX publications_once ON publications (tenant_id, render_id, channel) "
        "WHERE status IN ('programada', 'enviando', 'publicada', 'revisar')"
    )
    op.execute("DROP POLICY publications_pending ON publications")
    op.execute(
        "CREATE POLICY publications_pending ON publications FOR SELECT TO mp_scheduler "
        "USING (status IN ('programada', 'enviando'))"
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION publication_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            mutable text[] := ARRAY['status', 'attempts', 'next_attempt_at', 'scheduled_at', 'last_error',
                                    'external_ref', 'published_at', 'scheduled_by', 'confirmed_by', 'confirmed_at'];
            conn record;
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'publication_err:append_only';
            END IF;
            IF TG_OP = 'INSERT' THEN
                IF NOT EXISTS (SELECT 1 FROM creative_pieces p WHERE p.render_id = NEW.render_id
                               AND p.campaign_id = NEW.campaign_id AND p.artifact_id = NEW.artifact_id
                               AND p.piece_ref = NEW.piece_ref)
                   OR EXISTS (SELECT 1 FROM creative_pieces p WHERE p.render_id = NEW.render_id
                              AND p.status <> 'aprobado') THEN
                    RAISE EXCEPTION 'publication_err:render_not_approved';
                END IF;
                IF NEW.confirmed_by IS NOT NULL THEN
                    RAISE EXCEPTION 'publication_err:confirm_after_schedule';
                END IF;
                IF NEW.mode <> 'DEMO' THEN
                    SELECT kind, mode, status INTO conn FROM social_connections WHERE id = NEW.connection_id;
                    IF conn IS NULL OR conn.status <> 'activa'
                       OR conn.mode <> lower(NEW.mode)
                       OR NOT ((NEW.channel = 'instagram' AND conn.kind = 'instagram')
                               OR (NEW.channel = 'facebook' AND conn.kind = 'facebook_page')
                               OR (NEW.channel = 'linkedin' AND conn.kind IN ('linkedin_member', 'linkedin_organization'))) THEN
                        RAISE EXCEPTION 'publication_err:connection_mismatch';
                    END IF;
                END IF;
                RETURN NEW;
            END IF;
            IF (to_jsonb(NEW) - mutable) IS DISTINCT FROM (to_jsonb(OLD) - mutable) THEN
                RAISE EXCEPTION 'publication_err:immutable';
            END IF;
            IF OLD.status NOT IN ('programada', 'enviando') THEN
                RAISE EXCEPTION 'publication_err:final_state';
            END IF;
            IF app_actor_is_system() THEN
                IF NEW.status = 'cancelada' OR NEW.scheduled_at <> OLD.scheduled_at
                   OR NEW.scheduled_by <> OLD.scheduled_by OR NEW.attempts < OLD.attempts
                   OR NEW.confirmed_by IS DISTINCT FROM OLD.confirmed_by
                   OR (OLD.status = 'programada' AND NEW.status NOT IN ('programada', 'enviando', 'publicada', 'fallida'))
                   OR (OLD.status = 'enviando' AND NEW.status NOT IN ('publicada', 'fallida', 'programada', 'revisar'))
                   OR (NEW.status = 'enviando' AND NEW.mode = 'REAL' AND NEW.confirmed_by IS NULL)
                   OR (NEW.status = 'publicada' AND OLD.status = 'programada' AND NEW.mode <> 'DEMO') THEN
                    RAISE EXCEPTION 'publication_err:invalid_transition';
                END IF;
            ELSE
                IF OLD.status = 'enviando' THEN
                    RAISE EXCEPTION 'publication_err:in_flight';
                END IF;
                IF NEW.status NOT IN ('programada', 'cancelada') OR NEW.attempts <> OLD.attempts
                   OR NEW.external_ref IS NOT NULL OR NEW.published_at IS NOT NULL
                   OR (NEW.scheduled_by <> OLD.scheduled_by AND NEW.scheduled_by IS DISTINCT FROM app_actor_user()) THEN
                    RAISE EXCEPTION 'publication_err:invalid_transition';
                END IF;
                IF NEW.scheduled_at <> OLD.scheduled_at OR NEW.scheduled_by <> OLD.scheduled_by THEN
                    -- A new date or a new responsible person needs a new confirmation.
                    NEW.confirmed_by := NULL;
                    NEW.confirmed_at := NULL;
                ELSIF NEW.confirmed_by IS DISTINCT FROM OLD.confirmed_by THEN
                    IF OLD.confirmed_by IS NOT NULL OR NEW.mode <> 'REAL'
                       OR NEW.confirmed_by IS DISTINCT FROM app_actor_user()
                       OR NOT app_actor_has_role(ARRAY['approver', 'owner'])
                       OR NEW.confirmed_by = NEW.scheduled_by THEN
                        RAISE EXCEPTION 'publication_err:confirmation_invalid';
                    END IF;
                    NEW.confirmed_at := now();
                END IF;
            END IF;
            RETURN NEW;
        END $$
        """
    )


_ORIGINAL_GUARD = """
        CREATE OR REPLACE FUNCTION publication_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            mutable text[] := ARRAY['status', 'attempts', 'next_attempt_at', 'scheduled_at', 'last_error',
                                    'external_ref', 'published_at', 'scheduled_by'];
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'publication_err:append_only';
            END IF;
            IF TG_OP = 'INSERT' THEN
                -- The piece must exist in this campaign and be approved in full.
                IF NOT EXISTS (SELECT 1 FROM creative_pieces p WHERE p.render_id = NEW.render_id
                               AND p.campaign_id = NEW.campaign_id AND p.artifact_id = NEW.artifact_id
                               AND p.piece_ref = NEW.piece_ref)
                   OR EXISTS (SELECT 1 FROM creative_pieces p WHERE p.render_id = NEW.render_id
                              AND p.status <> 'aprobado') THEN
                    RAISE EXCEPTION 'publication_err:render_not_approved';
                END IF;
                RETURN NEW;
            END IF;
            IF (to_jsonb(NEW) - mutable) IS DISTINCT FROM (to_jsonb(OLD) - mutable) THEN
                RAISE EXCEPTION 'publication_err:immutable';
            END IF;
            IF OLD.status <> 'programada' THEN
                RAISE EXCEPTION 'publication_err:final_state';
            END IF;
            IF app_actor_is_system() THEN
                IF NEW.status = 'cancelada' OR NEW.scheduled_at <> OLD.scheduled_at
                   OR NEW.scheduled_by <> OLD.scheduled_by OR NEW.attempts < OLD.attempts THEN
                    RAISE EXCEPTION 'publication_err:invalid_transition';
                END IF;
            ELSE
                -- People may only cancel or reschedule; rescheduling makes them responsible for it.
                IF NEW.status NOT IN ('programada', 'cancelada') OR NEW.attempts <> OLD.attempts
                   OR NEW.external_ref IS NOT NULL OR NEW.published_at IS NOT NULL
                   OR (NEW.scheduled_by <> OLD.scheduled_by AND NEW.scheduled_by IS DISTINCT FROM app_actor_user()) THEN
                    RAISE EXCEPTION 'publication_err:invalid_transition';
                END IF;
            END IF;
            RETURN NEW;
        END $$
"""


def downgrade() -> None:
    # Going back removes what the old schema cannot represent (simulator/real publications).
    op.execute("ALTER TABLE publications DISABLE TRIGGER publications_guard_trg")
    op.execute("ALTER TABLE publications DISABLE TRIGGER publications_history_trg")
    op.execute("ALTER TABLE publication_events DISABLE TRIGGER USER")
    op.execute(
        "DELETE FROM publication_events WHERE publication_id IN (SELECT id FROM publications WHERE mode <> 'DEMO')"
    )
    op.execute("DELETE FROM publications WHERE mode <> 'DEMO'")
    op.execute(
        "UPDATE publications SET status = 'fallida', last_error = 'downgrade' WHERE status IN ('enviando', 'revisar')"
    )
    op.execute("ALTER TABLE publication_events ENABLE TRIGGER USER")
    op.execute("ALTER TABLE publications ENABLE TRIGGER publications_history_trg")
    op.execute("ALTER TABLE publications ENABLE TRIGGER publications_guard_trg")
    op.execute(_ORIGINAL_GUARD)
    op.execute("DROP POLICY publications_pending ON publications")
    op.execute(
        "CREATE POLICY publications_pending ON publications FOR SELECT TO mp_scheduler USING (status = 'programada')"
    )
    op.execute("DROP INDEX publications_once")
    op.execute(
        "CREATE UNIQUE INDEX publications_once ON publications (tenant_id, render_id, channel) "
        "WHERE status IN ('programada', 'publicada')"
    )
    for constraint in ("publications_confirmation", "publications_connection", "publications_connection_fk",
                       "publications_status", "publications_channel", "publications_mode"):  # fmt: skip
        op.execute(f"ALTER TABLE publications DROP CONSTRAINT {constraint}")
    op.execute("ALTER TABLE publications DROP COLUMN confirmed_at")
    op.execute("ALTER TABLE publications DROP COLUMN confirmed_by")
    op.execute("ALTER TABLE publications DROP COLUMN connection_id")
    op.execute("ALTER TABLE publications ADD CONSTRAINT publications_mode CHECK (mode = 'DEMO')")
    op.execute(
        "ALTER TABLE publications ADD CONSTRAINT publications_channel CHECK (channel IN ('instagram', 'facebook'))"
    )
    op.execute(
        "ALTER TABLE publications ADD CONSTRAINT publications_status CHECK "
        "(status IN ('programada', 'publicada', 'cancelada', 'fallida'))"
    )
    op.execute("DROP TABLE IF EXISTS oauth_states")
    op.execute("DROP TABLE IF EXISTS social_connections")
