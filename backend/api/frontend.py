from __future__ import annotations

from pathlib import Path
import re
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles

ASSET_CACHE_CONTROL = "public, max-age=31536000, immutable"
INDEX_CACHE_CONTROL = "no-store"


class FrontendDistributionError(RuntimeError):
    pass


def validate_frontend_dist(dist_dir: Path | str) -> Path:
    dist = Path(dist_dir)
    assets = dist / "assets"
    if (
        not (dist / "index.html").is_file()
        or not assets.is_dir()
        or not any(path.is_file() for path in assets.rglob("*"))
    ):
        raise FrontendDistributionError(
            "frontend/dist is incomplete; rebuild or restore the packaged frontend"
        )
    return dist


class ImmutableAssetFiles(StaticFiles):
    def file_response(self, *args: Any, **kwargs: Any) -> Response:
        response = super().file_response(*args, **kwargs)
        if response.status_code == 200:
            response.headers["Cache-Control"] = ASSET_CACHE_CONTROL
        return response


def _missing_frontend_response() -> HTMLResponse:
    return HTMLResponse(
        status_code=503,
        headers={"Cache-Control": INDEX_CACHE_CONTROL},
        content=(
            "<!doctype html><html lang='zh-CN'><meta charset='utf-8'>"
            "<title>AI阅卷系统暂时无法启动</title>"
            "<main><h1>前端文件缺失</h1>"
            "<p>请重新解压完整工作机包，确认 frontend/dist 目录完整后重试。</p>"
            "</main></html>"
        ),
    )


def _entry_assets(dist: Path) -> dict[str, tuple[bytes, dict[str, str]]]:
    """Only content-hashed public entry assets. Never cache HTML, API or any exam media."""
    startup: dict[str, tuple[bytes, dict[str, str]]] = {}
    remaining = 3 * 1024 * 1024
    try:
        index = (dist / "index.html").read_text(encoding="utf-8")
        base = (dist / "assets").resolve(strict=True)
        for name in re.findall(r'(?:href|src)="/assets/([A-Za-z0-9_-]+-[A-Za-z0-9_-]{8,}\.(?:js|css))"', index):
            path = base / name
            if path.resolve(strict=True).parent != base:
                continue
            stat = path.stat()
            if stat.st_size > remaining:
                continue
            content = path.read_bytes()
            if len(content) != stat.st_size:
                continue
            file = FileResponse(path, stat_result=stat, headers={"Cache-Control": ASSET_CACHE_CONTROL})
            startup["/assets/" + name] = (content, dict(file.headers))
            remaining -= len(content)
    except (OSError, ValueError):
        return {}
    return startup


def mount_frontend(app: FastAPI, dist_dir: Path | str) -> None:
    try:
        dist = validate_frontend_dist(dist_dir)
    except FrontendDistributionError:
        dist = None

    startup = _entry_assets(dist) if dist else {}
    # 对应用入口直接响应，避免每次打开和刷新都走完整的 404 查找和文件流。
    # 入口不包含用户信息。构建变化时回到原文件服务，绝不复用旧入口。
    index = dist / "index.html" if dist else None
    entry = None
    if index is not None:
        try:
            identity = index.stat()
            entry = index.read_bytes()
        except OSError:
            pass
    if dist is not None:
        app.mount(
            "/assets",
            ImmutableAssetFiles(directory=dist / "assets"),
            name="frontend-assets",
        )

    @app.middleware("http")
    async def serve_frontend_fallback(request: Request, call_next: Any) -> Response:
        # 入口脚本和样式已用内容哈希命名，沿用原文件头。条件、分段及非入口请求仍走 StaticFiles。
        path = request.scope["path"]
        if (request.method == "GET" and path in ("/", "/workbench", "/sessions", "/results")
                and entry is not None and index is not None):
            if not any(key in request.headers for key in ("range", "if-none-match", "if-modified-since")):
                try:
                    stat = index.stat()
                    if (stat.st_ino, stat.st_mtime_ns, stat.st_size) == (
                        identity.st_ino, identity.st_mtime_ns, len(entry)
                    ):
                        return HTMLResponse(entry, headers={"Cache-Control": INDEX_CACHE_CONTROL})
                except OSError:
                    pass
        asset = startup.get(path)
        if asset and request.method == "GET" and not any(
            name in request.headers for name in ("range", "if-none-match", "if-modified-since", "if-match")
        ):
            content, headers = asset
            return Response(content, headers=headers)
        response = await call_next(request)
        if request.method not in {"GET", "HEAD"} or response.status_code != 404:
            return response
        path = request.url.path
        if path == "/api" or path.startswith(("/api/", "/assets/")):
            return response
        route = request.scope.get("route")
        if isinstance(getattr(route, "path", None), str):
            return response
        if dist is None:
            return _missing_frontend_response()
        return FileResponse(
            dist / "index.html",
            media_type="text/html",
            headers={"Cache-Control": INDEX_CACHE_CONTROL},
        )


__all__ = [
    "ASSET_CACHE_CONTROL",
    "FrontendDistributionError",
    "INDEX_CACHE_CONTROL",
    "mount_frontend",
    "validate_frontend_dist",
]
