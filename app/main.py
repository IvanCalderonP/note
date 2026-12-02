from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import access_sync  # noqa: F401  (registra la redacción por receptor de hub.publish)
from .db import init_db, pool
from .realtime import hub
from .routes import auth, blocks, databases, files, imports, invites, pages, permissions, realtime, workspaces

STATIC_DIR = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    hub.start()
    yield
    await hub.stop()
    pool.close()


app = FastAPI(title="Note", version="1.0.0", lifespan=lifespan)

for router in (
    auth.router, workspaces.router, invites.router, pages.router, blocks.router,
    databases.router, files.router, imports.router, realtime.router, permissions.router,
):
    app.include_router(router)

app.add_middleware(imports.ImportSizeLimit)

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


def _spa():
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-store"})


@app.get("/", include_in_schema=False)
def index():
    return _spa()


@app.get("/papelera", include_in_schema=False)
def trash_view():
    return _spa()


@app.get("/p/{path:path}", include_in_schema=False)
def page_view(path: str):
    # Rutas limpias /p/<slug>-<uuid32>: el SPA extrae el id y lo pide a /api/pages/<uuid>, que aplica
    # los permisos y el 404 uniforme. Aquí no se consulta nada: cualquier /p/… sirve la misma app.
    return _spa()


@app.get("/join/{token}", include_in_schema=False)
def join(token: str):
    # El SPA lee el token de la URL y continúa la invitación (también tras iniciar sesión).
    return _spa()
