import pytest
from sqlalchemy import create_engine, inspect, text

from app.db.migrate_hotel_assignments import migrate


@pytest.fixture
def engine():
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE tenants (id VARCHAR(36) PRIMARY KEY)"))
        connection.execute(text("CREATE TABLE users (id VARCHAR(36) PRIMARY KEY)"))
    yield engine
    engine.dispose()


def test_check_is_read_only_and_apply_is_repeatable(engine):
    assert migrate(engine).startswith("pending:")
    assert not inspect(engine).has_table("hotel_property_assignments")
    assert migrate(engine, apply=True).startswith("created:")
    with engine.begin() as connection:
        connection.execute(text("INSERT INTO hotel_property_assignments VALUES "
            "('a', 't', 'p', 'u', '[]', 1, 1, 'u', CURRENT_TIMESTAMP)"))
    assert migrate(engine, apply=True).startswith("ready:")
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT COUNT(*) FROM hotel_property_assignments")) == 1
    assert set(inspect(engine).get_table_names()) == {"tenants", "users", "hotel_property_assignments"}


def test_missing_prerequisites_fail_without_mutation():
    engine = create_engine("sqlite:///:memory:")
    with pytest.raises(RuntimeError, match="Required control tables"):
        migrate(engine, apply=True)
    assert inspect(engine).get_table_names() == []
    engine.dispose()


def test_existing_incompatible_table_is_not_changed(engine):
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE hotel_property_assignments (id TEXT)"))
    with pytest.raises(RuntimeError, match="columns differ"):
        migrate(engine, apply=True)
    assert len(inspect(engine).get_columns("hotel_property_assignments")) == 1
