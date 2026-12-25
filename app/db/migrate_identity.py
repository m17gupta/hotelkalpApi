from __future__ import annotations

from sqlalchemy import inspect, text

from app.core.config import Settings
from app.db.session import get_engine, schema_bootstrap_enabled


def migrate_identity_schema(settings: Settings) -> None:
    """Prevent new globally duplicated user emails without rewriting legacy identities."""
    if not schema_bootstrap_enabled(settings):
        return

    engine = get_engine(settings.database_url)
    if not inspect(engine).has_table("users"):
        return

    with engine.begin() as connection:
        if engine.dialect.name == "postgresql":
            connection.execute(text("SELECT pg_advisory_xact_lock(hashtext('migrate_identity_schema'))"))
            connection.execute(
                text(
                    """
                    CREATE OR REPLACE FUNCTION kalp_guard_global_user_email()
                    RETURNS trigger AS $$
                    BEGIN
                        NEW.email := lower(btrim(NEW.email));
                        IF NEW.email = '' THEN
                            RAISE EXCEPTION 'users.email cannot be empty'
                                USING ERRCODE = '23514';
                        END IF;
                        IF EXISTS (
                            SELECT 1
                            FROM users
                            WHERE id <> NEW.id
                              AND lower(btrim(email)) = NEW.email
                        ) THEN
                            RAISE EXCEPTION 'users.email must be globally unique'
                                USING ERRCODE = '23505',
                                      CONSTRAINT = 'uq_users_email_normalized_guard';
                        END IF;
                        RETURN NEW;
                    END;
                    $$ LANGUAGE plpgsql
                    """
                )
            )
            connection.execute(text("DROP TRIGGER IF EXISTS users_global_email_guard ON users"))
            connection.execute(
                text(
                    """
                    CREATE TRIGGER users_global_email_guard
                    BEFORE INSERT OR UPDATE OF email ON users
                    FOR EACH ROW
                    EXECUTE FUNCTION kalp_guard_global_user_email()
                    """
                )
            )
            return

        if engine.dialect.name == "sqlite":
            connection.execute(
                text(
                    """
                    CREATE TRIGGER IF NOT EXISTS users_global_email_insert_guard
                    BEFORE INSERT ON users
                    FOR EACH ROW
                    WHEN trim(NEW.email) = '' OR EXISTS (
                        SELECT 1
                        FROM users
                        WHERE lower(trim(email)) = lower(trim(NEW.email))
                    )
                    BEGIN
                        SELECT RAISE(ABORT, 'users.email must be globally unique');
                    END
                    """
                )
            )
            connection.execute(
                text(
                    """
                    CREATE TRIGGER IF NOT EXISTS users_global_email_update_guard
                    BEFORE UPDATE OF email ON users
                    FOR EACH ROW
                    WHEN trim(NEW.email) = '' OR EXISTS (
                        SELECT 1
                        FROM users
                        WHERE id <> NEW.id
                          AND lower(trim(email)) = lower(trim(NEW.email))
                    )
                    BEGIN
                        SELECT RAISE(ABORT, 'users.email must be globally unique');
                    END
                    """
                )
            )
