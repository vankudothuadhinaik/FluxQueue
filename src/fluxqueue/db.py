"""Database engine and request-scoped sessions."""

from collections.abc import Generator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from fluxqueue.config import settings

SQLITE_BUSY_TIMEOUT_SECONDS = 30


class Base(DeclarativeBase):
    """Declarative model base."""


def _connection_args(database_url: str) -> dict[str, object]:
    """Return driver options, allowing local SQLite writers time to serialize."""
    connect_args: dict[str, object] = (
        {"check_same_thread": False, "timeout": SQLITE_BUSY_TIMEOUT_SECONDS}
        if database_url.startswith("sqlite")
        else {}
    )
    if settings.database_sslmode:
        connect_args["sslmode"] = settings.database_sslmode
    for name in ("sslrootcert", "sslcert", "sslkey"):
        value = getattr(settings, f"database_{name}")
        if value:
            connect_args[name] = value
    return connect_args


connect_args = _connection_args(settings.database_url)
engine = create_engine(settings.database_url, pool_pre_ping=True, connect_args=connect_args)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_session() -> Generator[Session, None, None]:
    """Yield a request-scoped session."""
    with SessionLocal() as session:
        yield session
