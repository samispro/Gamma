from collections.abc import Generator, Iterator
from contextlib import contextmanager

from sqlalchemy import Engine, event, inspect, text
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


_ADDITIVE_COLUMNS: dict[str, dict[str, str]] = {
    "incidents": {
        "summary": "VARCHAR(512) NOT NULL DEFAULT ''",
        "recovery_status": "VARCHAR(32) NOT NULL DEFAULT 'not_applicable'",
        "recovery_detail": "VARCHAR(512)",
        "updated_at": "DATETIME",
    },
    "approval_requests": {
        "policy_validated": "BOOLEAN NOT NULL DEFAULT 1",
        "policy_note": "VARCHAR(255)",
    },
}


def _ensure_additive_columns(engine: Engine) -> None:
    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())
    statements: list[str] = []

    for table_name, columns in _ADDITIVE_COLUMNS.items():
        if table_name not in existing_tables:
            continue
        existing_cols = {col["name"] for col in inspector.get_columns(table_name)}
        for col_name, col_ddl in columns.items():
            if col_name not in existing_cols:
                statements.append(
                    f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_ddl}"
                )

    if statements:
        with engine.begin() as conn:
            for stmt in statements:
                conn.execute(text(stmt))


def init_db(engine: Engine | None = None) -> None:
    import app.models  # noqa: F401

    target_engine = engine or get_engine()
    SQLModel.metadata.create_all(target_engine)
    _ensure_additive_columns(target_engine)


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
