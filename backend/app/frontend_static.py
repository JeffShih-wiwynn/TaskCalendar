from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse

RESERVED_PREFIXES = ("api/", "auth/", "admin/", "backup/", "mcp/", "oauth/", ".well-known/")
RESERVED_EXACT_PATHS = {"api", "auth", "admin", "backup", "health", "mcp", "oauth", ".well-known"}
NO_CACHE_FILES = {"sw.js", "registerSW.js", "manifest.webmanifest"}
IMMUTABLE_CACHE_CONTROL = "public, max-age=31536000, immutable"
NO_CACHE_CONTROL = "no-cache"


def _is_reserved_path(full_path: str) -> bool:
    return full_path in RESERVED_EXACT_PATHS or full_path.startswith(RESERVED_PREFIXES)


def _resolve_static_file(dist_path: Path, full_path: str) -> Path | None:
    if not full_path:
        return None
    candidate = (dist_path / full_path).resolve()
    if not candidate.is_relative_to(dist_path) or not candidate.is_file():
        return None
    return candidate


def mount_frontend_static(app: FastAPI, dist_dir: str | Path) -> bool:
    dist_path = Path(dist_dir).resolve()
    index_file = dist_path / "index.html"
    if not index_file.is_file():
        return False

    @app.get("/{full_path:path}", include_in_schema=False)
    def serve_frontend(full_path: str) -> FileResponse:
        if _is_reserved_path(full_path):
            raise HTTPException(status_code=404, detail="Not Found")

        static_file = _resolve_static_file(dist_path, full_path)
        if static_file is not None:
            headers: dict[str, str] = {}
            if full_path.startswith("assets/"):
                headers["Cache-Control"] = IMMUTABLE_CACHE_CONTROL
            elif full_path in NO_CACHE_FILES:
                headers["Cache-Control"] = NO_CACHE_CONTROL
            return FileResponse(static_file, headers=headers)

        return FileResponse(index_file, headers={"Cache-Control": NO_CACHE_CONTROL})

    return True
