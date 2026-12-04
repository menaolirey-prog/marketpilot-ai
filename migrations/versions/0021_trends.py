"""Public feeds, their dated items and the fetch history.

Revision ID: 0021_trends
Revises: 0020_reel_discards
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0021_trends"
down_revision: str | None = "0020_reel_discards"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CTX = "tenant_id = app_current_tenant()"
_READ = "(app_actor_has_role(ARRAY['viewer', 'editor', 'approver', 'admin', 'owner']) OR app_actor_is_system())"
_WRITERS = "app_actor_has_role(ARRAY['editor', 'approver', 'admin', 'owner'])"


def _secure(table: str, insert_check: str) -> None:
    op.execute(f"REVOKE ALL ON TABLE {table} FROM PUBLIC, mp_app")
    op.execute(f"GRANT SELECT, INSERT ON TABLE {table} TO mp_app")
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {table}_select ON {table} FOR SELECT TO mp_app USING ({_CTX} AND {_READ})"
    )
    op.execute(
        f"CREATE POLICY {table}_insert ON {table} FOR INSERT TO mp_app WITH CHECK ({_CTX} AND {insert_check})"
    )
    op.execute(
        f"CREATE TRIGGER {table}_append_only BEFORE UPDATE OR DELETE ON {table} "
        "FOR EACH ROW EXECUTE FUNCTION camp_reject_change()"
    )
    op.execute(
        f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table} "
        "FOR EACH STATEMENT EXECUTE FUNCTION camp_reject_change()"
    )


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE trend_feeds (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE RESTRICT,
            title text NOT NULL CHECK (char_length(btrim(title)) BETWEEN 2 AND 120),
            url text NOT NULL CHECK (url LIKE 'https://%' AND char_length(url) <= 500),
            active boolean NOT NULL DEFAULT true,
            every_hours integer NOT NULL DEFAULT 24 CHECK (every_hours BETWEEN 1 AND 168),
            created_by uuid NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
            created_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (tenant_id, url),
            UNIQUE (tenant_id, id)
        )
        """
    )
    op.execute(
        """
        CREATE FUNCTION trend_feeds_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'trend_err:immutable';
            END IF;
            IF (NEW.id, NEW.tenant_id, NEW.title, NEW.url, NEW.created_by, NEW.created_at)
               IS DISTINCT FROM (OLD.id, OLD.tenant_id, OLD.title, OLD.url, OLD.created_by, OLD.created_at) THEN
                RAISE EXCEPTION 'trend_err:immutable';
            END IF;
            RETURN NEW;
        END $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION trend_feeds_guard() FROM PUBLIC")
    op.execute("REVOKE ALL ON TABLE trend_feeds FROM PUBLIC, mp_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON TABLE trend_feeds TO mp_app")
    op.execute("ALTER TABLE trend_feeds ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE trend_feeds FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY trend_feeds_select ON trend_feeds FOR SELECT TO mp_app USING ({_CTX} AND {_READ})"
    )
    op.execute(
        "CREATE POLICY trend_feeds_insert ON trend_feeds FOR INSERT TO mp_app "
        f"WITH CHECK ({_CTX} AND {_WRITERS} AND created_by = app_actor_user())"
    )
    op.execute(
        "CREATE POLICY trend_feeds_update ON trend_feeds FOR UPDATE TO mp_app "
        f"USING ({_CTX} AND {_WRITERS}) WITH CHECK ({_CTX} AND {_WRITERS})"
    )
    op.execute(
        "CREATE TRIGGER trend_feeds_guard_trg BEFORE UPDATE OR DELETE ON trend_feeds "
        "FOR EACH ROW EXECUTE FUNCTION trend_feeds_guard()"
    )
    op.execute(
        "CREATE TRIGGER trend_feeds_no_truncate BEFORE TRUNCATE ON trend_feeds "
        "FOR EACH STATEMENT EXECUTE FUNCTION camp_reject_change()"
    )
    op.execute(
        """
        CREATE TABLE trend_items (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL,
            feed_id uuid NOT NULL,
            title text NOT NULL CHECK (char_length(title) BETWEEN 1 AND 300),
            url text NOT NULL CHECK (url LIKE 'https://%' AND char_length(url) <= 800),
            summary text NOT NULL DEFAULT '' CHECK (char_length(summary) <= 600),
            published_at timestamptz NOT NULL,
            fetched_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (tenant_id, url),
            FOREIGN KEY (tenant_id, feed_id) REFERENCES trend_feeds (tenant_id, id) ON DELETE RESTRICT
        )
        """
    )
    op.execute("CREATE INDEX trend_items_recent ON trend_items (tenant_id, published_at DESC)")
    _secure("trend_items", _WRITERS)
    op.execute(
        """
        CREATE TABLE trend_fetches (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id uuid NOT NULL,
            feed_id uuid NOT NULL,
            status text NOT NULL CHECK (char_length(status) BETWEEN 2 AND 60),
            new_items integer NOT NULL CHECK (new_items >= 0),
            actor uuid NOT NULL REFERENCES users (id) ON DELETE RESTRICT,
            created_at timestamptz NOT NULL DEFAULT now(),
            FOREIGN KEY (tenant_id, feed_id) REFERENCES trend_feeds (tenant_id, id) ON DELETE RESTRICT
        )
        """
    )
    op.execute("CREATE INDEX trend_fetches_last ON trend_fetches (feed_id, created_at DESC)")
    _secure("trend_fetches", f"{_WRITERS} AND actor = app_actor_user()")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS trend_fetches")
    op.execute("DROP TABLE IF EXISTS trend_items")
    op.execute("DROP TABLE IF EXISTS trend_feeds")
    op.execute("DROP FUNCTION IF EXISTS trend_feeds_guard()")
