"""Cache-Control headers and GZip compression on static SPA assets."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.testclient import TestClient

from app.main import app as main_app, mount_frontend


def _build_test_client(dist_dir: Path) -> TestClient:
    (dist_dir / "index.html").write_text("<!doctype html><html><body>Opus Note</body></html>")
    assets_dir = dist_dir / "assets"
    assets_dir.mkdir()
    # >= 1024 bytes of repetitive JS so GZipMiddleware triggers compression.
    (assets_dir / "app-abc123.js").write_text("console.log('opus');\n" * 100)

    test_app = FastAPI()
    test_app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=5)
    mount_frontend(test_app, dist_dir)
    return TestClient(test_app)


def test_root_and_index_serve_no_cache(tmp_path: Path) -> None:
    client = _build_test_client(tmp_path)

    root_resp = client.get("/")
    assert root_resp.status_code == 200
    assert root_resp.headers.get("cache-control") == "no-cache"

    index_resp = client.get("/index.html")
    assert index_resp.status_code == 200
    assert index_resp.headers.get("cache-control") == "no-cache"


def test_hashed_asset_serves_immutable_and_gzip(tmp_path: Path) -> None:
    client = _build_test_client(tmp_path)

    resp = client.get("/assets/app-abc123.js", headers={"Accept-Encoding": "gzip"})
    assert resp.status_code == 200
    assert resp.headers.get("cache-control") == "public, max-age=31536000, immutable"
    assert resp.headers.get("content-encoding") == "gzip"


def test_missing_asset_returns_404_without_immutable_cache(tmp_path: Path) -> None:
    client = _build_test_client(tmp_path)

    resp = client.get("/assets/missing.js")
    assert resp.status_code == 404
    assert "immutable" not in resp.headers.get("cache-control", "")


def test_missing_asset_with_404_html_does_not_set_immutable(tmp_path: Path) -> None:
    (tmp_path / "404.html").write_text("<html><body>Not found</body></html>")
    client = _build_test_client(tmp_path)

    resp = client.get("/assets/missing.js")
    assert resp.status_code == 404
    assert "immutable" not in resp.headers.get("cache-control", "")


def test_main_app_uses_gzip_compresslevel_5() -> None:
    gzip_middlewares = [m for m in main_app.user_middleware if m.cls is GZipMiddleware]
    assert len(gzip_middlewares) == 1
    assert gzip_middlewares[0].kwargs.get("compresslevel") == 5
