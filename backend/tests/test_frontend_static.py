from __future__ import annotations

from pathlib import Path
from threading import Event

from fastapi.testclient import TestClient

from app.core.config import settings
from app.frontend_static import (
    IMMUTABLE_CACHE_CONTROL,
    NO_CACHE_CONTROL,
    mount_frontend_static,
)
from app.google_calendar import worker as google_worker
from app.main import create_app


def _make_dist_dir(tmp_path: Path) -> Path:
    dist_dir = tmp_path / "dist"
    (dist_dir / "assets").mkdir(parents=True)
    (dist_dir / "index.html").write_text("<html><body>spa</body></html>", encoding="utf-8")
    (dist_dir / "assets" / "app-123.js").write_text("console.log('ok')", encoding="utf-8")
    (dist_dir / "sw.js").write_text("// sw", encoding="utf-8")
    (dist_dir / "registerSW.js").write_text("// register", encoding="utf-8")
    (dist_dir / "manifest.webmanifest").write_text("{}", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("nope", encoding="utf-8")
    return dist_dir


def test_frontend_static_serves_spa_assets_and_cache_headers(tmp_path: Path) -> None:
    dist_dir = _make_dist_dir(tmp_path)
    app = create_app(start_worker=False, frontend_dist_dir=dist_dir)

    with TestClient(app) as client:
        root = client.get("/")
        assert root.status_code == 200
        assert "spa" in root.text
        assert root.headers["cache-control"] == NO_CACHE_CONTROL

        spa_route = client.get("/settings/integrations")
        assert spa_route.status_code == 200
        assert "spa" in spa_route.text
        assert spa_route.headers["cache-control"] == NO_CACHE_CONTROL

        asset = client.get("/assets/app-123.js")
        assert asset.status_code == 200
        assert asset.headers["cache-control"] == IMMUTABLE_CACHE_CONTROL

        for filename in ("sw.js", "registerSW.js", "manifest.webmanifest"):
            res = client.get(f"/{filename}")
            assert res.status_code == 200
            assert res.headers["cache-control"] == NO_CACHE_CONTROL


def test_frontend_static_does_not_shadow_reserved_or_health_routes(tmp_path: Path) -> None:
    dist_dir = _make_dist_dir(tmp_path)
    app = create_app(start_worker=False, frontend_dist_dir=dist_dir)

    with TestClient(app) as client:
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"

        for missing in (
            "/api/nope",
            "/auth/nope",
            "/admin/nope",
            "/backup/nope",
            "/mcp/nope",
            "/oauth/nope",
            "/.well-known/nope",
        ):
            res = client.get(missing)
            assert res.status_code == 404


def test_frontend_static_blocks_path_traversal_and_missing_dist(tmp_path: Path) -> None:
    dist_dir = _make_dist_dir(tmp_path)
    app = create_app(start_worker=False, frontend_dist_dir=dist_dir)

    with TestClient(app) as client:
        traversal = client.get("/..%2Fsecret.txt")
        assert traversal.status_code == 200
        assert "nope" not in traversal.text
        assert "spa" in traversal.text

    empty_app = create_app(start_worker=False)
    assert mount_frontend_static(empty_app, tmp_path / "does-not-exist") is False


def test_lifespan_starts_and_respects_google_sync_worker_flag(monkeypatch) -> None:
    calls: list[str] = []

    def fake_notification_worker():
        event = Event()
        calls.append("notification-start")
        return event, _DummyThread(event, calls, "notification-join")

    def fake_google_worker():
        event = Event()
        calls.append("google-start")
        return event, _DummyThread(event, calls, "google-join")

    monkeypatch.setattr("app.main.start_notification_worker", fake_notification_worker)
    monkeypatch.setattr("app.main.start_google_sync_worker", fake_google_worker)

    monkeypatch.setattr(settings, "enable_google_sync_worker", True)
    with TestClient(create_app(start_worker=True)):
        assert calls == ["notification-start", "google-start"]
    assert calls == [
        "notification-start",
        "google-start",
        "notification-join",
        "google-join",
    ]

    calls.clear()
    monkeypatch.setattr(settings, "enable_google_sync_worker", False)
    with TestClient(create_app(start_worker=True)):
        assert calls == ["notification-start"]
    assert calls == ["notification-start", "notification-join"]


def test_google_worker_survives_transient_error(monkeypatch) -> None:
    stop_event = Event()
    attempts = 0

    def fake_process_available_jobs(*, worker_id: str) -> int:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("transient db error")
        stop_event.set()
        return 0

    monkeypatch.setattr(google_worker, "enqueue_periodic_reconciliations", lambda _db: 0)
    monkeypatch.setattr(google_worker, "process_available_jobs", fake_process_available_jobs)

    google_worker.run_worker(
        worker_id="test-worker",
        poll_interval_seconds=0,
        stop_event=stop_event,
    )
    assert attempts == 2


class _DummyThread:
    def __init__(self, event: Event, calls: list[str], label: str) -> None:
        self._event = event
        self._calls = calls
        self._label = label

    def join(self, timeout: float | None = None) -> None:
        assert self._event.is_set()
        self._calls.append(self._label)
