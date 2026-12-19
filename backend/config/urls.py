import hashlib
import mimetypes
from pathlib import Path

from django.conf import settings
from django.http import FileResponse, Http404, HttpResponse
from django.urls import include, path, re_path


def _compute_frontend_version() -> str:
    frontend_dir = Path(settings.FRONTEND_DIR).resolve()
    if not frontend_dir.is_dir():
        return "dev"
    h = hashlib.sha256()
    for file_path in sorted(frontend_dir.rglob("*")):
        if file_path.is_file() and file_path.name != "sw.js":
            h.update(file_path.relative_to(frontend_dir).as_posix().encode("utf-8"))
            h.update(file_path.read_bytes())
    return h.hexdigest()[:12]


def serve_spa_file(request, asset_path=""):
    frontend_dir = Path(settings.FRONTEND_DIR).resolve()
    rel = (asset_path or "index.html").lstrip("/")
    target = (frontend_dir / rel).resolve()
    if not str(target).startswith(str(frontend_dir)) or not target.is_file():
        if "." in rel:
            raise Http404("Asset not found")
        target = frontend_dir / "index.html"
    if not target.is_file():
        return HttpResponse("Frontend build not found.", status=404)

    if target.name == "sw.js":
        sw_body = target.read_text(encoding="utf-8").replace("__SW_VERSION__", _compute_frontend_version())
        resp = HttpResponse(sw_body, content_type="application/javascript; charset=utf-8")
        resp["Cache-Control"] = "no-cache, no-store, must-revalidate"
        return resp

    content_type, _ = mimetypes.guess_type(str(target))
    if target.name == "manifest.webmanifest":
        content_type = "application/manifest+json"
    return FileResponse(open(target, "rb"), content_type=content_type or "application/octet-stream")


urlpatterns = [
    path("api/v1/", include("apps.accounts.urls")),
    path("api/v1/", include("apps.ledger.urls")),
    path("api/v1/", include("apps.core.urls")),
    path("", serve_spa_file, {"asset_path": "index.html"}, name="spa-index"),
    re_path(
        r"^(?P<asset_path>(?:index\.html|manifest\.webmanifest|sw\.js|css/.+|js/.+|lang/.+|icons/.+))$",
        serve_spa_file,
    ),
]
