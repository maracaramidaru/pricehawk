from fastapi.testclient import TestClient

from app import cli
from app.factory import create_app
from tests.conftest import make_settings


def test_cli_created_key_works_even_after_the_bootstrap_window(tmp_path):
    settings = make_settings(tmp_path)
    with TestClient(create_app(settings)) as client:
        client.post("/auth/keys", json={"name": "first"})
        assert client.post("/auth/keys", json={"name": "x"}).status_code == 401
        key = cli.create_key(settings, "from-cli")
        assert client.get("/auth/keys", headers={"X-API-Key": key}).status_code == 200


def test_create_key_command_prints_a_key(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'cli.db'}")
    monkeypatch.setenv("SECRET_KEY", "k")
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
