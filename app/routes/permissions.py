"""API de permisos por página. Solo el propietario del espacio los gestiona.

GET    /api/pages/{id}/permissions             miembros con nivel efectivo, origen y nivel propio
PUT    /api/pages/{id}/permissions/{user_id}   {level: none|view|comment|edit} crea/actualiza
DELETE /api/pages/{id}/permissions/{user_id}   quita el nivel propio (vuelve a heredar)
POST   /api/pages/{id}/permissions/reset       quita todos los niveles propios de la página
"""

from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import access_sync, permissions
from ..db import transaction
from ..deps import CurrentUser, page_access, parse_uuid

router = APIRouter(prefix="/api", tags=["permissions"])

MANAGE_DENIED = "Solo el propietario del espacio puede gestionar los permisos de las páginas"


class PermissionIn(BaseModel):
    level: Literal["none", "view", "comment", "edit"]


def _summary(cur, page: dict, viewer_id, manage: bool) -> dict:
    members = permissions.member_levels(cur, page["id"], page["workspace_id"])
    restricted = any(
        m["role"] != "owner" and permissions.RANK[m["level"]] < permissions.RANK[m["workspace_level"]]
        for m in members
    )
    own_count = sum(1 for m in members if m["explicit"] is not None)
    if not manage:
        # Quien no gestiona solo ve su propia fila (no se revela el acceso del resto).
        members = [m for m in members if m["user_id"] == str(viewer_id)]
        for m in members:
            if m["inherited_from"] is not None:
                level = permissions.effective_level(cur, m["inherited_from"]["id"], viewer_id)
                if level == "none":
                    m["inherited_from"] = {"id": None, "title": permissions.HIDDEN_TITLE, "icon": None}
    return {
        "page_id": page["id"],
        "kind": page["kind"],
        "can_manage": manage,
        "restricted": restricted if manage else None,
        "own_permissions": own_count if manage else None,
        "members": members,
    }


def _managed_page(cur, page_id: str, user_id) -> dict:
    page = page_access(cur, page_id, user_id)  # sin acceso → 404 uniforme
    if page["role"] != "owner":
        raise HTTPException(403, MANAGE_DENIED)
    if page["in_trash"]:
        raise HTTPException(409, permissions.IN_TRASH)
    return page


def _target_member(cur, page: dict, user_id: str) -> dict:
    uid = parse_uuid(user_id)
    cur.execute(
        "SELECT user_id, role FROM workspace_members WHERE workspace_id = %s AND user_id = %s",
        (page["workspace_id"], uid),
    )
    member = cur.fetchone()
    if not member:
        raise HTTPException(404, "Esa persona no es miembro de este espacio de trabajo")
    if member["role"] == "owner":
        raise HTTPException(400, "El propietario del espacio siempre tiene acceso completo; no se puede restringir")
    return member


def _assert_not_row(page: dict) -> None:
    if page["kind"] == "row":
        raise HTTPException(400, "Las filas heredan los permisos de su base de datos; cámbialos en la base de datos")


def _after_change(cur, page: dict) -> list[str]:
    return access_sync.subtree_ids(cur, page["id"])


@router.get("/pages/{page_id}/permissions")
def list_permissions(page_id: str, user: CurrentUser):
    with transaction() as cur:
        page = page_access(cur, page_id, user["id"])
        return _summary(cur, page, user["id"], page["can_manage"])


@router.put("/pages/{page_id}/permissions/{user_id}")
def set_permission(page_id: str, user_id: str, body: PermissionIn, user: CurrentUser):
    with transaction() as cur:
        page = _managed_page(cur, page_id, user["id"])
        _assert_not_row(page)
        member = _target_member(cur, page, user_id)
        cur.execute(
            """
            INSERT INTO page_permissions (page_id, user_id, level, granted_by)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (page_id, user_id) DO UPDATE
                SET level = EXCLUDED.level, granted_by = EXCLUDED.granted_by, updated_at = now()
            """,
            (page["id"], member["user_id"], body.level, user["id"]),
        )
        affected = _after_change(cur, page)
        result = _summary(cur, page, user["id"], True)
    access_sync.recheck(page["workspace_id"], affected, [member["user_id"]])
    return result


@router.delete("/pages/{page_id}/permissions/{user_id}")
def clear_permission(page_id: str, user_id: str, user: CurrentUser):
    with transaction() as cur:
        page = _managed_page(cur, page_id, user["id"])
        _assert_not_row(page)
        member = _target_member(cur, page, user_id)
        cur.execute("DELETE FROM page_permissions WHERE page_id = %s AND user_id = %s", (page["id"], member["user_id"]))
        affected = _after_change(cur, page)
        result = _summary(cur, page, user["id"], True)
    access_sync.recheck(page["workspace_id"], affected, [member["user_id"]])
    return result


@router.post("/pages/{page_id}/permissions/reset")
def reset_permissions(page_id: str, user: CurrentUser):
    with transaction() as cur:
        page = _managed_page(cur, page_id, user["id"])
        _assert_not_row(page)
        cur.execute("DELETE FROM page_permissions WHERE page_id = %s RETURNING user_id", (page["id"],))
        users = [row["user_id"] for row in cur.fetchall()]
        affected = _after_change(cur, page)
        result = _summary(cur, page, user["id"], True)
    if users:
        access_sync.recheck(page["workspace_id"], affected, users)
    return result
