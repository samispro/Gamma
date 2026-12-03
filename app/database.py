from collections.abc import Generator, Iterator
from contextlib import contextmanager

from sqlalchemy import Engine, event
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from app.config import get_settings

_engine: Engine | None = None


def _is_sqlite_memory(database_url: str) -> bool:
    normalized = database_url.strip().lower()
    return (
        normalized in ("sqlite://", "sqlite:///:memory:")
        or ":memory:" in normalized
        or "mode=memory" in normalized
    )


def create_db_engine(database_url: str | None = None) -> Engine:
    url = database_url or get_settings().database_url
    is_sqlite = url.startswith("sqlite")

    if is_sqlite:
        is_memory = _is_sqlite_memory(url)
        kwargs: dict = {
            "connect_args": {"check_same_thread": False},
        }
        if is_memory:
            kwargs["poolclass"] = StaticPool
        engine = create_engine(url, **kwargs)

        @event.listens_for(engine, "connect")
        def _set_sqlite_pragmas(dbapi_connection, _connection_record) -> None:
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("PRAGMA foreign_keys=ON")
                if not is_memory:
                    cursor.execute("PRAGMA journal_mode=WAL")
                    cursor.execute("PRAGMA synchronous=NORMAL")
            finally:
                cursor.close()

        return engine

    return create_engine(url, pool_pre_ping=True)


def configure_database(database_url: str) -> Engine:
    global _engine
    if _engine is not None:
        _engine.dispose()
    _engine = create_db_engine(database_url)
    return _engine


def get_engine() -> Engine:
    global _engine
    if _engine is None:
        _engine = create_db_engine()
    return _engine


def init_db(engine: Engine | None = None) -> None:
    import app.models  # noqa: F401

    target_engine = engine or get_engine()
    SQLModel.metadata.create_all(target_engine)


def get_session() -> Generator[Session, None, None]:
    with Session(get_engine()) as session:
        yield session


@contextmanager
def session_scope(engine: Engine | None = None) -> Iterator[Session]:
    target_engine = engine or get_engine()
    with Session(target_engine) as session:
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
