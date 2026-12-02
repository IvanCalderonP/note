import uuid
from typing import Annotated

from fastapi import Cookie, Depends, Header, HTTPException

from . import permissions
from .db import transaction
from .realtime import clean_client_id

SESSION_COOKIE = "notion_session"


def parse_uuid(value) -> str:
    try:
        return str(uuid.UUID(str(value)))
    except ValueError:
        raise HTTPException(404, "No encontrado")


def current_user(notion_session: str | None = Cookie(default=None)) -> dict:
    if not notion_session:
        raise HTTPException(401, "No autenticado")
    with transaction() as cur:
        cur.execute(
            """
            SELECT u.id, u.email, u.name
            FROM sessions s JOIN users u ON u.id = s.user_id
            WHERE s.token = %s AND s.expires_at > now()
            """,
            (notion_session,),
        )
        user = cur.fetchone()
    if not user:
        raise HTTPException(401, "La sesión expiró, inicia sesión de nuevo")
    return user


CurrentUser = Annotated[dict, Depends(current_user)]


def request_client_id(x_client_id: str | None = Header(default=None)) -> str | None:
    """Identificador de la pestaña que hace el cambio, para no reenviarle su propio cambio."""
    return clean_client_id(x_client_id)


ClientId = Annotated[str | None, Depends(request_client_id)]


def workspace_role(cur, workspace_id: str, user_id) -> str:
    cur.execute(
        "SELECT role FROM workspace_members WHERE workspace_id = %s AND user_id = %s",
        (workspace_id, user_id),
    )
    row = cur.fetchone()
    if not row:
        raise HTTPException(404, "Espacio de trabajo no encontrado")
    return row["role"]


def page_access(cur, page_id, user_id, write: bool = False, need: str | None = None,
                allow_archived: bool = False) -> dict:
    """Página con el nivel efectivo del usuario (ver app/permissions.py).

    Sin acceso (no miembro, nivel ``none`` o inexistente) → 404 uniforme. ``write`` exige ``edit``;
    ``need`` permite exigir ``comment``. El diccionario incluye ``role`` (rol en el espacio),
    ``level``, ``can_write``, ``can_comment``, ``can_manage`` y ``can_restore``. En la papelera
    (la página o un antecesor) toda escritura da 409 salvo ``allow_archived`` (restaurar/eliminar).
    """
    pid = parse_uuid(page_id)
    page = permissions.require(cur, pid, user_id, "edit" if write else (need or "view"), allow_archived)
    page.update(permissions.capabilities(page["role"], page["level"], page["in_trash"]))
    return page
