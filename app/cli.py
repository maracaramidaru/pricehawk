"""
Admin commands (run from the project folder):
    python -m app.cli create-key [--name NAME]     print a new API key (works even when keys already exist)
    python -m app.cli backfill-fx --pair EUR/RON [--pair USD/RON] [--days 365]
                                                   track real exchange rates and load their history (safe to re-run)
"""
import argparse
from datetime import date, timedelta
from typing import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import init_db, make_engine, make_session_factory
from app.models import AlertRule, Asset, PricePoint
from app.services import auth, prices
from app.sources import fetch_fx_history, parse_fx_ref

def _session(settings: Settings) -> Session:
    engine = make_engine(settings.database_url)
    init_db(engine)
    return make_session_factory(engine)()


def create_key(settings: Settings, name: str = "cli") -> str:
    with _session(settings) as db:
        _, raw = auth.create_key(db, settings.secret_key, name)
        db.commit()
        return raw


FxFetcher = Callable[..., list[tuple[date, float]]]


def backfill_fx_session(db: Session, settings: Settings, pair: str, days: int = 365, fetch: FxFetcher | None = None) -> dict:
    """
    Make sure the pair ("EUR/RON") is tracked and load its daily history. Safe to run again: days that are already
    stored are skipped, and the history is silent (no alerts or live events for the past).
    `fetch` is a parameter so tests can run without the network.
    """
    base, quote = parse_fx_ref(pair)
    asset = db.scalar(select(Asset).where(Asset.source == "frankfurter", Asset.source_ref == pair))
    created = asset is None
    if asset is None:
        asset = Asset(
            name=pair, source="frankfurter", source_ref=pair,
            quote_currency=quote, refresh_seconds=3600,
        )
        db.add(asset)
        db.flush()
    rates = (fetch or fetch_fx_history)(
        base, quote, date.today() - timedelta(days=days),
        base_url=settings.frankfurter_base_url, providers=settings.frankfurter_providers,
    )
    csv_text = "recorded_at,price\n" + "".join(f"{day.isoformat()}T00:00:00Z,{rate}\n" for day, rate in rates)
    result = prices.import_csv(db, asset, csv_text, max_rows=settings.max_import_rows)
    db.commit()
    return {"pair": pair, "created": created, "imported": result.imported, "skipped": result.skipped_duplicates}


def add_fx_demo_alerts(db: Session, pair: str) -> None:
    """Two alerts a little above and below the latest rate, so the demo has something to trigger. Only if none exist."""
    asset = db.scalar(select(Asset).where(Asset.source == "frankfurter", Asset.source_ref == pair))
    if asset is None or db.scalar(select(AlertRule).where(AlertRule.asset_id == asset.id)):
        return
    last = db.scalar(select(PricePoint.price).where(PricePoint.asset_id == asset.id).order_by(PricePoint.recorded_at.desc()).limit(1))
    if last:
        db.add(AlertRule(asset_id=asset.id, direction="below", threshold=round(last * 0.995, 4)))
        db.add(AlertRule(asset_id=asset.id, direction="above", threshold=round(last * 1.005, 4)))
        db.commit()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    key_cmd = sub.add_parser("create-key")
    key_cmd.add_argument("--name", default="cli")
    fx_cmd = sub.add_parser("backfill-fx")
    fx_cmd.add_argument("--pair", action="append", required=True, help="e.g. EUR/RON (repeat for several pairs)")
    fx_cmd.add_argument("--days", type=int, default=365)
    args = parser.parse_args(argv)
    settings = Settings()

    if args.command == "create-key":
        print(create_key(settings, args.name))
    else:
        with _session(settings) as db:
            for pair in args.pair:
                outcome = backfill_fx_session(db, settings, pair.upper(), max(1, min(args.days, 3650)))
                print(f"{outcome['pair']}: {outcome['imported']} new days, {outcome['skipped']} already stored"
                      + (" (now tracked)" if outcome["created"] else ""))


if __name__ == "__main__":
    main()
