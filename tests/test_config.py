"""Runtime configuration safety checks."""

from fluxqueue.config import Settings


def test_database_password_is_url_encoded_when_compose_builds_url(monkeypatch):
    # CI sets DATABASE_URL globally for the SQLite test suite; clear it so this
    # focused test exercises the PostgreSQL URL derived from the supplied secret.
    monkeypatch.delenv("DATABASE_URL", raising=False)
    configured = Settings(postgres_password="p@ss:word/with?chars#")

    assert configured.database_url == (
        "postgresql+psycopg://fluxqueue:p%40ss%3Aword%2Fwith%3Fchars%23@db:5432/fluxqueue"
    )


def test_explicit_database_url_takes_precedence_over_compose_components():
    configured = Settings(
        database_url="postgresql+psycopg://external.example/fluxqueue",
        postgres_password="unused",
    )

    assert configured.database_url == "postgresql+psycopg://external.example/fluxqueue"


def test_production_requires_a_database_configuration(monkeypatch):
    import pytest
    from pydantic import ValidationError

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)
    with pytest.raises(ValidationError, match="DATABASE_URL or POSTGRES_PASSWORD"):
        Settings(app_env="production", api_key="test-key")


def test_production_postgres_requires_certificate_verified_tls():
    import pytest
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="DATABASE_SSLMODE"):
        Settings(
            app_env="production",
            database_url="postgresql+psycopg://db.example/fluxqueue",
            api_key="test-key",
        )


def test_configuration_errors_do_not_echo_secret_values():
    import pytest
    from pydantic import ValidationError

    secret = "do-not-echo-this-secret"
    with pytest.raises(ValidationError) as error:
        Settings(api_keys={secret: ""})

    assert secret not in str(error.value)


def test_sqlite_engine_configures_a_busy_timeout():
    from sqlalchemy import create_engine

    from fluxqueue.db import SQLITE_BUSY_TIMEOUT_SECONDS, _connection_args

    engine = create_engine("sqlite://", connect_args=_connection_args("sqlite://"))
    try:
        with engine.connect() as connection:
            busy_timeout_ms = connection.exec_driver_sql("PRAGMA busy_timeout").scalar_one()
    finally:
        engine.dispose()

    assert busy_timeout_ms == SQLITE_BUSY_TIMEOUT_SECONDS * 1000


def test_postgres_connection_args_preserve_configured_tls(monkeypatch):
    from types import SimpleNamespace

    import fluxqueue.db as db

    monkeypatch.setattr(
        db,
        "settings",
        SimpleNamespace(
            database_sslmode="verify-full",
            database_sslrootcert="/tmp/root.crt",
            database_sslcert="/tmp/client.crt",
            database_sslkey="/tmp/client.key",
        ),
    )

    assert db._connection_args("postgresql+psycopg://localhost/fluxqueue") == {
        "sslmode": "verify-full",
        "sslrootcert": "/tmp/root.crt",
        "sslcert": "/tmp/client.crt",
        "sslkey": "/tmp/client.key",
    }


def test_postgres_connection_args_omit_unconfigured_tls(monkeypatch):
    from types import SimpleNamespace

    import fluxqueue.db as db

    monkeypatch.setattr(
        db,
        "settings",
        SimpleNamespace(
            database_sslmode="",
            database_sslrootcert="",
            database_sslcert="",
            database_sslkey="",
        ),
    )

    assert db._connection_args("postgresql+psycopg://localhost/fluxqueue") == {}


def test_managed_provider_postgres_urls_use_the_installed_psycopg_driver():
    for given in (
        "postgres://user:secret@host.example:5432/fluxqueue",
        "postgresql://user:secret@host.example:5432/fluxqueue",
    ):
        configured = Settings(database_url=given)
        assert configured.database_url == (
            "postgresql+psycopg://user:secret@host.example:5432/fluxqueue"
        ), given

    explicit = "postgresql+psycopg://user:secret@host.example/fluxqueue"
    assert Settings(database_url=explicit).database_url == explicit
    assert Settings(database_url="sqlite:///./x.db").database_url == "sqlite:///./x.db"
