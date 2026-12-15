#! /usr/bin/env python
"""See MailFlow running on your own machine, in one command.

Why this exists: the dashboard needs an HttpOnly session cookie, and there is no
login *page* yet -- the API has /v1/auth/login but nothing a browser can type into.
So opening /dashboard in a fresh browser showed a 401 and looked broken, while
everything behind it was fine. This script removes that step.

What it does, in order:

  1. builds a throwaway SQLite database under .demo/ (nothing else is touched)
  2. seeds a demo tenant through the real routes -- register, login, verify a
     domain, create an API key, send one email -- so the page has real numbers
  3. starts the API on an internal port
  4. runs a small proxy in front of it that attaches the session cookie to every
     request, then forwards it
  5. prints the link

Nothing here is a deploy: no Postgres, no SES, no worker, and the database is a file
you can delete. Ctrl+C stops everything.

    backend/.venv/bin/python view.py              # Linux/macOS
    backend\\.venv\\Scripts\\python.exe view.py    # Windows
    ... view.py --fresh                           # start with an empty demo database
    ... view.py --port 8300                       # when 8000 is taken
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BACKEND = ROOT / "backend"
DEMO_DIR = ROOT / ".demo"
DB_FILE = DEMO_DIR / "demo.db"

#: Long enough that the page still works after a coffee break. The app default of 30
#: minutes is right for production and annoying for a demo.
SESSION_MINUTES = "720"

DEMO_EMAIL = "demo@example.com"
DEMO_PASSWORD = "demo-password-123"


def say(text: str = "") -> None:
    print(text, flush=True)


def fail(text: str, hint: str | None = None) -> None:
    print()
    print(f"  {text}", file=sys.stderr)
    if hint:
        for line in hint.splitlines():
            print(f"  {line}", file=sys.stderr)
    print(file=sys.stderr)
    sys.exit(1)


def port_busy(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(1)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def find_interpreter() -> Path | None:
    """The venv's python, whatever the platform calls it."""
    for relative in ("Scripts/python.exe", "bin/python"):
        candidate = BACKEND / ".venv" / relative
        if candidate.exists():
            return candidate
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Run MailFlow locally and open it.")
    parser.add_argument("--fresh", action="store_true", help="delete the demo database first")
    parser.add_argument("--port", type=int, default=8000, help="port for the browser link")
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="bind address; 0.0.0.0 only when a preview proxy sits in front",
    )
    args = parser.parse_args()

    public_port = args.port
    internal_port = public_port + 100
    api = f"http://127.0.0.1:{internal_port}"

    say("============================================")
    say(" MailFlow -- local view")
    say("============================================")
    say()

    if not (BACKEND / "app" / "main.py").exists():
        fail(
            f"cannot find the backend next to this script ({BACKEND})",
            "Run it from the repository root: view.py sits beside the backend/ folder.",
        )

    interpreter = find_interpreter()
    if interpreter is None:
        fail(
            "no virtual environment in backend/.venv",
            "Create it once:\n"
            "    cd backend\n"
            "    python -m venv .venv\n"
            "    .venv/bin/python -m pip install -e \".[dev]\"    # or Scripts/python.exe on Windows",
        )

    for port in (public_port, internal_port):
        if port_busy(port):
            fail(
                f"port {port} is already in use",
                f"Close the other MailFlow window, or run: view.py --port {public_port + 300}",
            )

    DEMO_DIR.mkdir(exist_ok=True)
    if args.fresh and DB_FILE.exists():
        DB_FILE.unlink()
        say(f"wiped: {DB_FILE}")

    # The child process inherits this environment; so does the seeding below.
    os.environ["DATABASE_URL"] = f"sqlite+pysqlite:///{DB_FILE.as_posix()}"
    os.environ["MAIL_PROVIDER"] = "fake"
    os.environ["APP_ENV"] = "development"
    os.environ["AUTH_TOKEN_EXPIRE_MINUTES"] = SESSION_MINUTES
    os.environ.pop("SQS_EVENT_QUEUE_URL", None)

    sys.path.insert(0, str(BACKEND))

    # -------------------------------------------------------------- seeding
    say("seeding a demo tenant ...")
    from fastapi.testclient import TestClient

    from app.config import Settings
    from app.db.base import Base
    from app.database import create_database_engine, create_session_factory
    from app.main import create_app
    from app.models.quota import DEFAULT_PLANS, SendingPlan

    settings = Settings()
    engine = create_database_engine(
        settings.database_url,
        settings.database_connect_timeout_seconds,
        pool_size=settings.database_pool_size,
        max_overflow=settings.database_max_overflow,
        pool_timeout=settings.database_pool_timeout,
    )
    Base.metadata.create_all(engine)

    # create_all builds tables but does not run the seed migration. Without the plan
    # rows every quota check answers "unknown plan" and the counters look broken.
    session_factory = create_session_factory(engine)
    with session_factory() as db:
        present = {row.slug for row in db.query(SendingPlan).all()}
        for plan in DEFAULT_PLANS:
            if plan["slug"] not in present:
                db.add(SendingPlan(**plan))
        db.commit()

    client = TestClient(create_app(settings, database_engine=engine))

    def report(label: str, status: int, ok: tuple[int, ...]) -> None:
        say(f"  [{'ok  ' if status in ok else 'note'}] {label}: HTTP {status}")

    resp = client.post(
        "/v1/auth/register",
        json={"name": "Demo User", "email": DEMO_EMAIL, "password": DEMO_PASSWORD},
    )
    org_id: str | None = None
    if resp.status_code == 201:
        org_id = resp.json()["organization"]["id"]
        report(f"register {DEMO_EMAIL}", resp.status_code, (201,))
    else:
        login = client.post(
            "/v1/auth/login", json={"email": DEMO_EMAIL, "password": DEMO_PASSWORD}
        )
        report(f"login {DEMO_EMAIL} (already registered)", login.status_code, (200,))
        listing = client.get("/v1/organizations")
        if listing.status_code == 200 and listing.json():
            org_id = listing.json()[0]["id"]
        if not org_id:
            fail("could not find the demo organization", "Run again with --fresh")

    login = client.post("/v1/auth/login", json={"email": DEMO_EMAIL, "password": DEMO_PASSWORD})
    report(f"login {DEMO_EMAIL}", login.status_code, (200,))
    token = login.cookies.get("mailflow_access")
    if not token:
        fail("login did not return a session cookie", "Check the output above.")

    domain = f"demo-{org_id[:8]}.example.com"
    resp = client.post(f"/v1/organizations/{org_id}/domains", json={"domain": domain})
    report(f"sender domain {domain}", resp.status_code, (200, 201, 409))

    resp = client.post(
        f"/v1/organizations/{org_id}/api-keys", json={"name": f"demo-{uuid.uuid4().hex[:4]}"}
    )
    api_key = (resp.json() if resp.content else {}).get("key")
    report("api key", resp.status_code, (200, 201))

    if api_key:
        resp = client.post(
            "/v1/emails",
            headers={"X-API-Key": api_key},
            json={
                "from": f"noreply@{domain}",
                "to": ["recipient@example.com"],
                "subject": "Hello from the demo",
                "text_body": "This message was queued by view.py.",
            },
        )
        report("send one email", resp.status_code, (200, 201, 202))

    # One outbox tick so the message is not stuck as "queued". The worker takes a
    # factory and a provider, not a session: it opens its own transactions.
    try:
        from app.providers import get_email_provider
        from app.services.outbox import process_due

        processed = process_due(session_factory, get_email_provider(settings))
        say(f"  [ok  ] outbox processed {processed} message(s)")
    except Exception as error:  # noqa: BLE001 - never block the demo on this
        say(f"  [note] outbox tick skipped: {type(error).__name__}: {error}")

    say()

    # ---------------------------------------------------------------- the API
    say(f"starting the API on 127.0.0.1:{internal_port} ...")
    log_path = DEMO_DIR / "api.log"
    with open(log_path, "w", encoding="utf-8") as handle:
        api_process = subprocess.Popen(
            [
                str(interpreter), "-m", "uvicorn", "app.main:app",
                "--host", "127.0.0.1", "--port", str(internal_port),
            ],
            cwd=BACKEND,
            env=os.environ.copy(),
            stdout=handle,
            stderr=subprocess.STDOUT,
        )

    ready = False
    for _ in range(30):
        time.sleep(1)
        try:
            with urllib.request.urlopen(f"{api}/health/ready", timeout=2) as response:
                if json.loads(response.read() or b"{}").get("status") == "ready":
                    ready = True
                    break
        except (urllib.error.URLError, json.JSONDecodeError):
            continue
    if not ready:
        api_process.terminate()
        tail = log_path.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-15:]
        fail("the API did not become ready", "\n".join(tail) or f"see {log_path}")

    # --------------------------------------------------------------- the proxy
    class CookieProxy(BaseHTTPRequestHandler):
        """Forward to the API with the demo session cookie attached.

        This is what removes the DevTools step: the browser looks signed in because
        the proxy signs it in on every request, at the exact origin the page uses.
        """

        protocol_version = "HTTP/1.1"
        server_version = "MailFlowDemoProxy"

        def _forward(self, method: str) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else None

            headers = {
                key: value
                for key, value in self.headers.items()
                if key.lower() not in {"host", "connection", "cookie", "content-length"}
            }
            headers["Cookie"] = f"mailflow_access={token}"
            if body is not None:
                headers["Content-Length"] = str(len(body))

            request = urllib.request.Request(
                f"{api}{self.path}", data=body, method=method, headers=headers
            )
            try:
                response = urllib.request.urlopen(request, timeout=30)
                status, payload = response.status, response.read()
                extra = [
                    (key, value)
                    for key, value in response.getheaders()
                    if key.lower()
                    in {
                        "content-type",
                        "cache-control",
                        "content-security-policy",
                        "x-content-type-options",
                        "referrer-policy",
                    }
                ]
            except urllib.error.HTTPError as error:
                status, payload, extra = error.code, error.read(), []
            except urllib.error.URLError as error:
                status = 502
                payload = f"proxy could not reach the API: {error.reason}".encode()
                extra = [("Content-Type", "text/plain; charset=utf-8")]

            self.send_response(status)
            for key, value in extra:
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler naming
            self._forward("GET")

        def do_POST(self) -> None:  # noqa: N802
            self._forward("POST")

        def do_DELETE(self) -> None:  # noqa: N802
            self._forward("DELETE")

        def log_message(self, fmt: str, *args) -> None:
            first = args[0] if args else ""
            if "/health" in str(first):
                return
            print(f"  {fmt % args}")

    proxy = ThreadingHTTPServer((args.host, public_port), CookieProxy)
    threading.Thread(target=proxy.serve_forever, daemon=True).start()

    say("  [ok  ] proxy is up")
    say()
    say("============================================")
    say("  Open this in your browser:")
    say()
    say(f"     http://127.0.0.1:{public_port}/dashboard")
    say()
    say("============================================")
    say()
    say(f"  demo login   {DEMO_EMAIL} / {DEMO_PASSWORD}")
    say(f"  database     {DB_FILE}")
    say(f"  API log      {log_path}")
    say("  Ctrl+C stops everything.")
    say()

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        say("stopping ...")
    finally:
        proxy.shutdown()
        api_process.terminate()
        try:
            api_process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            api_process.kill()
    say("stopped. Nothing was left running.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(0)
