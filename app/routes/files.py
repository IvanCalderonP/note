import mimetypes
import re
import uuid
from pathlib import Path

from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import FileResponse

from ..config import MAX_UPLOAD_BYTES, UPLOAD_DIR
from ..deps import CurrentUser

router = APIRouter(prefix="/api", tags=["files"])
INLINE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".pdf"}


@router.post("/uploads", status_code=201)
def upload_file(user: CurrentUser, file: UploadFile = File(...)):
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    original = Path(file.filename or "archivo").name
    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", original)[-80:] or "archivo"
    stored = f"{uuid.uuid4().hex}_{safe_name}"
    path = UPLOAD_DIR / stored
    size = 0
    try:
        with path.open("wb") as out:
            while chunk := file.file.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    raise HTTPException(413, f"El archivo supera {MAX_UPLOAD_BYTES // (1024 * 1024)} MB")
                out.write(chunk)
    except HTTPException:
        path.unlink(missing_ok=True)
        raise
    return {"url": f"/api/files/{stored}", "name": original, "size": size}


@router.get("/files/{name}")
def get_file(name: str, user: CurrentUser):
    if not name or "/" in name or "\\" in name or name.startswith("."):
        raise HTTPException(404, "Archivo no encontrado")
    path = UPLOAD_DIR / name
    if not path.is_file():
        raise HTTPException(404, "Archivo no encontrado")
    headers = {"X-Content-Type-Options": "nosniff"}
    if path.suffix.lower() in INLINE_EXTENSIONS:
        media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        return FileResponse(path, media_type=media_type, content_disposition_type="inline", headers=headers)
    return FileResponse(
        path,
        media_type="application/octet-stream",
        filename=path.name,
        content_disposition_type="attachment",
        headers=headers,
    )
