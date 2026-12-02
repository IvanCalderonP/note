import logging
import re
import shutil
import tempfile
from pathlib import Path

from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import JSONResponse

from ..config import MAX_IMPORT_BYTES
from ..db import transaction
from ..deps import CurrentUser, parse_uuid, workspace_role
from ..importer.archive import collect, safe_display_name, save_upload
from ..importer.builder import NotionImporter

router = APIRouter(prefix="/api", tags=["import"])
log = logging.getLogger("notion.import")
IMPORT_PATH = re.compile(r"/api/workspaces/[^/]+/import/?")


class ImportSizeLimit:
    """Rechaza antes de leer el cuerpo las importaciones sin Content-Length o demasiado grandes."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] == "POST" and IMPORT_PATH.fullmatch(scope["path"]):
            length = dict(scope["headers"]).get(b"content-length")
            problem = None
            if length is None:
                problem = (411, "Falta la cabecera Content-Length")
            elif not length.isdigit() or int(length) > MAX_IMPORT_BYTES + 1024 * 1024:
                problem = (413, f"El archivo supera el máximo de importación ({MAX_IMPORT_BYTES // (1024 * 1024)} MB)")
            if problem:
                await JSONResponse({"detail": problem[1]}, status_code=problem[0])(scope, receive, send)
                return
        await self.app(scope, receive, send)


def _check_writer(cur, workspace_id: str, user_id) -> None:
    if workspace_role(cur, workspace_id, user_id) == "viewer":
        raise HTTPException(403, "Tienes permiso de solo lectura en este espacio")


@router.post("/workspaces/{workspace_id}/import", status_code=201)
def import_from_notion(workspace_id: str, user: CurrentUser, file: UploadFile = File(...)):
    """Síncrono a propósito (def): FastAPI lo ejecuta en un hilo y no bloquea el bucle de eventos."""
    wid = parse_uuid(workspace_id)
    with transaction() as cur:
        _check_writer(cur, wid, user["id"])
    workdir = Path(tempfile.mkdtemp(prefix="notion-import-"))
    importer = None
    try:
        upload = workdir / "upload.bin"
        save_upload(file.file, upload, MAX_IMPORT_BYTES)
        extracted = workdir / "x"
        extracted.mkdir()
        display_name = safe_display_name(file.filename)
        fileset = collect(upload, display_name, extracted)
        # Una sola transacción: si algo falla no queda ninguna página a medias.
        with transaction() as cur:
            _check_writer(cur, wid, user["id"])
            importer = NotionImporter(cur, wid, user["id"], fileset, display_name)
            result = importer.run()
        return result
    except HTTPException:
        if importer is not None:
            importer.discard_files()
        raise
    except Exception:
        log.exception("Fallo inesperado al importar desde Notion")
        if importer is not None:
            importer.discard_files()
        raise HTTPException(
            422, "No se pudo importar el archivo: está dañado o no tiene un formato de exportación de Notion reconocible"
        )
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
