from fastapi.testclient import TestClient

from app import cli
from app.factory import create_app
from tests.conftest import make_settings


def test_seed_demo_is_idempotent_and_the_app_serves_it(tmp_path):
    settings = make_settings(tmp_path)
    first = cli.seed_demo(settings, days=40)
    assert len(first) == 4
    assert cli.seed_demo(settings, days=40) == []

    with TestClient(create_app(settings)) as client:
        items = {i["name"]: i for i in client.get("/api/v1/analytics/overview").json()}
        assert len(items) == 4
        tech = items["Demo: Tech Index (simulated)"]
        assert tech["points"] == 40 and tech["alerts_active"] == 2 and tech["direction"] in ("up", "down", "same")
        assert items["Demo: Laptop (manual entries)"]["points"] == 30
        assert items["Demo: Laptop (manual entries)"]["source"] == "manual"


def test_demo_history_is_identical_on_every_run(tmp_path):
    def history(folder):
        settings = make_settings(folder)
        cli.seed_demo(settings, days=20)
        with TestClient(create_app(settings)) as client:
            asset = next(a for a in client.get("/api/v1/assets").json()["items"] if "Tech" in a["name"])
            return [p["price"] for p in client.get(f"/api/v1/assets/{asset['id']}/prices", params={"limit": 50}).json()["items"]]
    a_dir, b_dir = tmp_path / "a", tmp_path / "b"
    a_dir.mkdir(), b_dir.mkdir()
    assert history(a_dir) == history(b_dir)


def test_cli_created_key_works_even_after_the_bootstrap_window(tmp_path):
    settings = make_settings(tmp_path)
    with TestClient(create_app(settings)) as client:
        client.post("/auth/keys", json={"name": "first"})
        assert client.post("/auth/keys", json={"name": "x"}).status_code == 401
        key = cli.create_key(settings, "from-cli")
        assert client.get("/auth/keys", headers={"X-API-Key": key}).status_code == 200


def test_main_prints_results(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'cli.db'}")
    monkeypatch.setenv("SECRET_KEY", "k")
    cli.main(["seed-demo", "--days", "10"])
    assert "Demo: Tech Index" in capsys.readouterr().out
    cli.main(["seed-demo"])
    assert "already present" in capsys.readouterr().out
    cli.main(["create-key", "--name", "me"])
    assert capsys.readouterr().out.strip().startswith("phk_")


def test_backfill_command_tracks_the_pair_and_is_safe_to_repeat(tmp_path, monkeypatch, capsys):
    from datetime import date
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'fx.db'}")
    monkeypatch.setenv("SECRET_KEY", "k")
    monkeypatch.setattr(cli, "fetch_fx_history", lambda base, quote, start, **kw: [(date(2026, 12, 1), 5.0), (date(2026, 12, 2), 5.1)])
    cli.main(["backfill-fx", "--pair", "eur/ron"])
    assert "EUR/RON: 2 new days, 0 already stored (now tracked)" in capsys.readouterr().out
    cli.main(["backfill-fx", "--pair", "EUR/RON"])
    assert "EUR/RON: 0 new days, 2 already stored" in capsys.readouterr().out
