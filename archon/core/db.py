from collections.abc import Iterator
from contextlib import contextmanager
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import BigInteger, Engine, create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import StaticPool
from sqlalchemy.types import TypeDecorator

from archon.core.config import get_settings


class Base(DeclarativeBase):
    pass


class ScaledDecimal(TypeDecorator):
    """Exact Decimal stored as a scaled integer (rupees as paise), identical on SQLite and Postgres."""

    impl = BigInteger
    cache_ok = True

    def __init__(self, places: int = 2):
        super().__init__()
        self.places = places
        self.factor = Decimal(10) ** places
        self.quantum = Decimal(1).scaleb(-places)

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        return int((Decimal(value) * self.factor).to_integral_value(ROUND_HALF_UP))

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return (Decimal(value) / self.factor).quantize(self.quantum)


Money = ScaledDecimal(2)

SessionLocal = sessionmaker(expire_on_commit=False)
_engine: Engine | None = None


def _sqlite_fixups(engine: Engine) -> None:
    """Enforce foreign keys, and let SQLAlchemy own BEGIN so SAVEPOINTs work (pysqlite breaks them otherwise)."""

    in_memory = engine.url.database in (None, "", ":memory:")

    @event.listens_for(engine, "connect")
    def _connect(dbapi_conn, _record):
        dbapi_conn.isolation_level = None
        dbapi_conn.execute("PRAGMA foreign_keys=ON")
        if not in_memory:
            # Readers never block the writer (API requests run alongside agent tool calls).
            dbapi_conn.execute("PRAGMA journal_mode=WAL")

    @event.listens_for(engine, "begin")
    def _begin(conn):
        # IMMEDIATE takes the write lock up front. With a deferred BEGIN, a transaction that read first
        # and then writes fails instantly ("database is locked") if another writer committed meanwhile,
        # since SQLite won't wait on a stale snapshot; this way it queues on the busy timeout instead.
        conn.exec_driver_sql("BEGIN IMMEDIATE")


def configure(url: str | None = None) -> Engine:
    """Bind the session factory to a database and create missing tables."""
    global _engine
    url = url or get_settings().database_url
    kwargs: dict = {}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
        if url in ("sqlite://", "sqlite:///:memory:"):
            kwargs["poolclass"] = StaticPool
    _engine = create_engine(url, **kwargs)
    if url.startswith("sqlite"):
        _sqlite_fixups(_engine)

    import archon.finance.models  # noqa: F401  register tables
    import archon.marketing.models  # noqa: F401  register tables

    Base.metadata.create_all(_engine)
    SessionLocal.configure(bind=_engine)
    return _engine


def ensure_configured() -> None:
    if _engine is None:
        configure()


@contextmanager
def session_scope() -> Iterator[Session]:
    ensure_configured()
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_session() -> Iterator[Session]:
    """FastAPI dependency: one transaction per request."""
    with session_scope() as session:
        yield session
