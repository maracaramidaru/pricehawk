"""Engine / session factory, SQLite pragmas, schema + SQL view creation."""
from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker

from app.models import Base

SUMMARY_VIEW_SQL = """
CREATE VIEW IF NOT EXISTS v_asset_summary AS
SELECT
    a.id   AS asset_id,
    a.name AS asset_name,
    a.source,
    a.quote_currency,
    MIN(p.price)            AS min_price,
    MAX(p.price)            AS max_price,
    ROUND(AVG(p.price), 6)  AS avg_price,
    COUNT(p.id)             AS points,
    MAX(p.recorded_at)      AS last_recorded_at
FROM assets a
LEFT JOIN price_history p ON p.asset_id = a.id
GROUP BY a.id, a.name, a.source, a.quote_currency
"""


def make_engine(url: str) -> Engine:
    is_sqlite = url.startswith("sqlite")
    connect_args = {"check_same_thread": False, "timeout": 15} if is_sqlite else {}
    engine = create_engine(url, connect_args=connect_args)
    if is_sqlite:
        in_memory = url in ("sqlite://", "sqlite:///:memory:")

        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(dbapi_connection, _record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=5000")
            if not in_memory:
                cursor.execute("PRAGMA journal_mode=WAL")
            cursor.close()

    return engine


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False)


def init_db(engine: Engine) -> None:
    Base.metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(text(SUMMARY_VIEW_SQL))
