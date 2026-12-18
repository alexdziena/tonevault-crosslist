"""Shared pytest fixtures for unit, REST API integration, and Playwright E2E tests."""

from __future__ import annotations

import json
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Generator, Tuple

import pytest
import requests

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app as app_module
import db as db_module
import materials as materials_module
from marketplaces import toggle_marketplace


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[Tuple[Path, Path], None, None]:
    """Provide an isolated SQLite DB and materials output directory per test."""
    test_db = tmp_path / "test_gear_crosslist.db"
    test_mats = tmp_path / "test_materials"
    test_mats.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(db_module, "DEFAULT_DB_PATH", test_db)
    monkeypatch.setattr(materials_module, "MATERIALS_DIR", test_mats)
    monkeypatch.setenv("COMMUNITY_DISCOVERY_OFFLINE", "1")
    db_module.init_db(db_path=test_db)
    try:
        yield test_db, test_mats
    finally:
        db_module.close_connections()


@pytest.fixture()
def enable_primary_channels(isolated_env: Tuple[Path, Path]):
    """Helper fixture that enables Reverb, Sweetwater, eBay, and Etsy on the isolated DB."""
    test_db, _ = isolated_env

    def _enable(*mp_ids: str) -> None:
        targets = mp_ids or ("reverb", "sweetwater", "ebay", "etsy")
        for mp_id in targets:
            toggle_marketplace(mp_id, enabled=True, accepted_fee_disclosure=True, db_path=test_db)

    return _enable


@pytest.fixture()
def live_server_url(isolated_env: Tuple[Path, Path]) -> Generator[str, None, None]:
    """Start an isolated ThreadingHTTPServer on an ephemeral port backed by temp DB."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), app_module.CrosslistRequestHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, name=f"pytest-server-{port}", daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3.0)
        db_module.close_connections()


@pytest.fixture()
def api_client(live_server_url: str) -> requests.Session:
    """Requests session pre-bound to the isolated live server (no proxy for 127.0.0.1)."""
    session = requests.Session()
    session.trust_env = False  # Bypass any sandbox HTTP_PROXY for localhost calls
    session.headers.update({"Content-Type": "application/json"})
    return session


@pytest.fixture()
def ui_page(page, live_server_url: str, request: pytest.FixtureRequest):
    """Playwright Page bound to isolated live server with console/pageerror assertions."""
    console_errors = []
    page_errors = []
    failed_requests = []
    allow_409 = bool(request.node.get_closest_marker("allow_409_console"))

    def _on_console(msg):
        if msg.type == "error":
            if allow_409 and "status of 409 (Conflict)" in msg.text:
                return
            console_errors.append(msg.text)

    def _on_pageerror(err):
        page_errors.append(str(err))

    def _on_requestfailed(req):
        failed_requests.append(f"{req.method} {req.url}: {req.failure}")

    page.on("console", _on_console)
    page.on("pageerror", _on_pageerror)
    page.on("requestfailed", _on_requestfailed)
    page.set_viewport_size({"width": 1366, "height": 900})
    page.goto(live_server_url, wait_until="load", timeout=45000)
    page.wait_for_function(
        """() => Boolean(
            customElements.get('md-dialog')
            && customElements.get('md-outlined-text-field')
            && customElements.get('md-switch')
            && (
                document.querySelector('#panel-marketplaces .m3-card')
                || document.querySelector('#auth-screen:not([hidden])')
            )
        )""",
        timeout=30000,
    )

    yield page

    assert not page_errors, f"Uncaught page errors: {page_errors}"
    assert not console_errors, f"Browser console errors: {console_errors}"
    assert not failed_requests, f"Failed network requests: {failed_requests}"


class MockHttpResponse:
    """Reusable urllib response mock for testing external marketplace HTTP integrations."""

    def __init__(self, status: int, body: Any):
        self.status = status
        if isinstance(body, (dict, list)):
            self._raw = json.dumps(body).encode("utf-8")
        else:
            self._raw = str(body).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False
