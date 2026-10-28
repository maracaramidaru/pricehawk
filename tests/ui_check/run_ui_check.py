"""Starts a real server on a temp database, runs ui_check.js against it (optional dev check; needs Node + jsdom)."""
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PORT = os.environ.get("UI_CHECK_PORT", "8765")


def main() -> int:
    if not shutil.which("node"):
        print("Node.js not found - skipping the optional UI check.")
        return 0
    tmp = tempfile.mkdtemp()
    env = {**os.environ, "DATABASE_URL": f"sqlite:///{tmp}/ui.db", "SCHEDULER_TICK_SECONDS": "0.2",
           "RATE_LIMIT_ENABLED": "false", "SECRET_KEY": "ui-check", "LOG_LEVEL": "WARNING"}
    server = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", PORT, "--log-level", "warning"], cwd=ROOT, env=env)
    try:
        for _ in range(60):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=1)
                break
            except Exception:
                time.sleep(0.25)
        here = os.path.dirname(os.path.abspath(__file__))
        return subprocess.call(["node", "ui_check.js", f"http://127.0.0.1:{PORT}"], cwd=here, env=os.environ)
    finally:
        server.terminate()
        server.wait(10)
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
