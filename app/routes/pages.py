from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Response

from .. import access_sync, permissions
from ..db import transaction
from ..deps import ClientId, CurrentUser, page_access, parse_uuid, workspace_role
from ..realtime import hub
from ..schemas import CommentIn, FavoriteIn, PageCreate, PageUpdate
from ..services import (
    clone_page,
    insert_page,
    next_page_position,
    page_markdown,
)

router = APIRouter(prefix="/api", tags=["pages"])

SUBTREE = """
WITH RECURSIVE sub AS (
    SELECT id FROM pages WHERE id = %(id)s
    UNION ALL
    SELECT p.id FROM pages p JOIN sub s ON p.parent_id = s.id
)
"""


ROOT_WRITE_DENIED = "Solo el propietario y los editores del espacio pueden crear páginas en el nivel superior"


def _assert_root_writer(cur, workspace_id, user_id) -> str:
    """El nivel superior del espacio no es una página: se rige por el rol del espacio."""
    role = workspace_role(cur, workspace_id, user_id)
    if role == "viewer":
        raise HTTPException(403, ROOT_WRITE_DENIED)
    return role


def _destination(cur, page: dict, parent_id, user_id) -> dict | None:
    """Página destino (con nivel edit) o None para el nivel superior."""
    if parent_id is None:
        _assert_root_writer(cur, page["workspace_id"], user_id)
        return None
    target = page_access(cur, parent_id, user_id, write=True)
    if str(target["workspace_id"]) != str(page["workspace_id"]) or target["kind"] != "page":
        raise HTTPException(400, "La página destino no es válida")
    return target


def _assert_no_widening(cur, page: dict, target: dict | None) -> None:
    """Mover no puede ampliar el acceso de nadie (salvo que lo haga el propietario).

    Basta comparar la propia página: sus descendientes o tienen permisos propios dentro del
    subárbol (que viajan con ella) o heredan exactamente el nivel que pase a tener la página.
    """
    if page["role"] == "owner":
        return
    before = permissions.member_levels(cur, page["id"], page["workspace_id"])
    parent_levels = (
        permissions.levels_by_user(cur, target["id"], page["workspace_id"]) if target is not None else None
    )
    for member in before:
        if member["role"] == "owner":
            continue
        if member["source"] == "own":
            continue  # su permiso propio se conserva al mover
        if parent_levels is None:
            after = member["workspace_level"]
        else:
            after = parent_levels.get(member["user_id"], "none")
        if permissions.RANK[after] > permissions.RANK[member["level"]]:
            raise HTTPException(
                403,
                "Mover la página ahí ampliaría el acceso de otros miembros; solo el propietario del espacio puede hacerlo",
            )


def _move_changes(cur, page: dict, parent_id, user_id) -> dict:
    if page["kind"] == "row":
        raise HTTPException(400, "Las filas de una base de datos no se pueden mover")
    target = _destination(cur, page, parent_id, user_id)
    if target is not None:
        cur.execute(SUBTREE + "SELECT 1 FROM sub WHERE id = %(target)s", {"id": page["id"], "target": target["id"]})
        if cur.fetchone():
            raise HTTPException(400, "No puedes mover una página dentro de sí misma")
    _assert_no_widening(cur, page, target)
    target_id = target["id"] if target is not None else None
    return {
        "parent_id": target_id,
        "position": next_page_position(cur, page["workspace_id"], target_id),
    }


def _assert_subtree_editable(cur, page: dict, user_id) -> list:
    """Archivar, restaurar o eliminar afecta a todo el subárbol: exige edición en todo él."""
    cur.execute(SUBTREE + "SELECT id FROM sub", {"id": page["id"]})
    ids = [row["id"] for row in cur.fetchall()]
    if page["role"] == "owner":
        return ids
    access = permissions.accessible_page_levels(cur, str(page["workspace_id"]), user_id, page["role"])
    if not all(access.can(pid, "edit") for pid in ids):
        raise HTTPException(403, "No tienes permiso de edición sobre todas las subpáginas de esta página")
    return ids


def _publish_reload(page_ids) -> None:
    """Las páginas archivadas, restauradas o eliminadas se recargan en los clientes conectados."""
    for page_id in page_ids:
        hub.publish(page_id, {"type": "page_reload"})


@router.post("/workspaces/{workspace_id}/pages", status_code=201)
def create_page(workspace_id: str, body: PageCreate, user: CurrentUser):
    wid = parse_uuid(workspace_id)
    with transaction() as cur:
        # En el nivel superior manda el rol del espacio; dentro de una página, el nivel efectivo
        # (un lector con «Editar» en una página puede crear subpáginas en ella).
        parent_id = None
        if body.parent_id:
            workspace_role(cur, wid, user["id"])
            parent = page_access(cur, body.parent_id, user["id"], write=True)
            if str(parent["workspace_id"]) != wid or parent["kind"] != "page":
                raise HTTPException(400, "La página padre no es válida")
            parent_id = parent["id"]
        else:
            _assert_root_writer(cur, wid, user["id"])
        return insert_page(cur, wid, parent_id, body.kind, body.title.strip(), body.icon, user["id"])


@router.get("/pages/{page_id}")
def get_page(page_id: str, user: CurrentUser):
    with transaction() as cur:
        page = page_access(cur, page_id, user["id"])
        cur.execute(
            """
            SELECT id, parent_block_id, type, content, props, position
            FROM blocks WHERE page_id = %s ORDER BY position
            """,
            (page["id"],),
        )
        blocks = cur.fetchall()
        database = None
        if page["kind"] == "database":
            cur.execute("SELECT props_def, views FROM databases WHERE page_id = %s", (page["id"],))
            database = cur.fetchone()
        elif page["kind"] == "row":
            cur.execute("SELECT props_def, views FROM databases WHERE page_id = %s", (page["parent_id"],))
            database = cur.fetchone()
        crumbs, parent_visible = permissions.visible_breadcrumbs(cur, page["id"], page["role"], user["id"])
        if not parent_visible:
            page["parent_id"] = None  # no se expone el id de un padre sin acceso
        if any(b["type"] == "child_page" or 'class="mention"' in (b["content"] or "") for b in blocks):
            access = permissions.accessible_page_levels(cur, str(page["workspace_id"]), user["id"], page["role"])
            blocks = [permissions.redact_block(b, access) for b in blocks]
        cur.execute("SELECT EXISTS (SELECT 1 FROM page_permissions WHERE page_id = %s) AS custom", (page["id"],))
        page["custom_permissions"] = cur.fetchone()["custom"]
    return {
        "page": page,
        "blocks": blocks,
        "database": database,
        "breadcrumbs": crumbs,
        "level": page["level"],
        "can_write": page["can_write"],
        "can_comment": page["can_comment"],
        "can_manage": page["can_manage"],
        "can_restore": page["can_restore"],
    }


@router.patch("/pages/{page_id}")
def update_page(page_id: str, body: PageUpdate, user: CurrentUser, client_id: ClientId):
    fields = body.model_fields_set
    with transaction() as cur:
        page = page_access(cur, page_id, user["id"], write=True)
        changes: dict = {}
        if "title" in fields and body.title is not None:
            # Mismo criterio que los bloques: el título que edita otra persona/pestaña no se pisa.
            hub.assert_title_unlocked(page["id"], user["id"], client_id)
            changes["title"] = body.title.strip()
        if "icon" in fields:
            changes["icon"] = body.icon or None
        if "cover" in fields:
            changes["cover"] = body.cover or None
        if "parent_id" in fields:
            changes.update(_move_changes(cur, page, body.parent_id, user["id"]))
        if not changes:
            return page
        assignments = ", ".join(f"{column} = %s" for column in changes)
        cur.execute(
            f"UPDATE pages SET {assignments}, updated_at = now() WHERE id = %s RETURNING *",
            (*changes.values(), page["id"]),
        )
        updated = cur.fetchone()
        moved_ids = access_sync.subtree_ids(cur, page["id"]) if "parent_id" in changes else None
        response = dict(updated)
        if response["parent_id"] and permissions.effective_level(cur, response["parent_id"], user["id"]) == "none":
            response["parent_id"] = None  # no se expone el id de un padre sin acceso
    summary = {k: updated[k] for k in ("id", "parent_id", "title", "icon", "cover")}
    hub.publish(updated["id"], {"type": "page_update", "page": summary, "fields": sorted(changes)}, exclude_client=client_id)
    if moved_ids:
        # Al mover, la página hereda del nuevo padre (salvo permisos propios): se reevalúan los sockets.
        access_sync.recheck(page["workspace_id"], moved_ids)
    return response


@router.delete("/pages/{page_id}")
def delete_page(page_id: str, user: CurrentUser):
    with transaction() as cur:
        page = page_access(cur, page_id, user["id"], write=True, allow_archived=True)
        if page["archived_at"] is None:
            raise HTTPException(400, "Envía la página a la papelera antes de eliminarla")
        removed = _assert_subtree_editable(cur, page, user["id"])
        cur.execute("DELETE FROM pages WHERE id = %s", (page["id"],))
    _publish_reload(removed)
    return {"ok": True}


@router.post("/pages/{page_id}/archive")
def archive_page(page_id: str, user: CurrentUser):
    with transaction() as cur:
        page = page_access(cur, page_id, user["id"], write=True)
        _assert_subtree_editable(cur, page, user["id"])
        cur.execute(
            SUBTREE + "UPDATE pages SET archived_at = now() WHERE id IN (SELECT id FROM sub) AND archived_at IS NULL RETURNING id",
            {"id": page["id"]},
        )
        changed = [row["id"] for row in cur.fetchall()]
    _publish_reload(changed)
    return {"ok": True}


@router.post("/pages/{page_id}/restore")
def restore_page(page_id: str, user: CurrentUser):
    with transaction() as cur:
        page = page_access(cur, page_id, user["id"], write=True, allow_archived=True)
        if page["archived_at"] is None:
            raise HTTPException(400, "La página no está en la papelera")
        if page["parent_id"]:
            cur.execute("SELECT archived_at FROM pages WHERE id = %s", (page["parent_id"],))
            parent = cur.fetchone()
            if parent and parent["archived_at"]:
                raise HTTPException(400, "Restaura primero la página padre")
        _assert_subtree_editable(cur, page, user["id"])
        cur.execute(
            SUBTREE + "UPDATE pages SET archived_at = NULL WHERE id IN (SELECT id FROM sub) AND archived_at = %(at)s RETURNING id",
            {"id": page["id"], "at": page["archived_at"]},
        )
        changed = [row["id"] for row in cur.fetchall()]
    _publish_reload(changed)
    return {"ok": True}


@router.post("/pages/{page_id}/duplicate", status_code=201)
def duplicate_page(page_id: str, user: CurrentUser):
    """Duplica junto a la original. Exige ver el origen y editar el destino (su padre).

    La copia hereda del padre destino y NO copia permisos que amplían acceso; las restricciones del
    original sí se conservan para quien heredaría más, así una copia nunca es más visible que el original.
    """
    with transaction() as cur:
        page = page_access(cur, page_id, user["id"])
        if page["in_trash"]:
            raise HTTPException(409, permissions.IN_TRASH)
        if page["kind"] == "row":
            page_access(cur, page["parent_id"], user["id"], write=True)  # editar la base de datos
        elif page["parent_id"]:
            try:
                page_access(cur, page["parent_id"], user["id"], write=True)
            except HTTPException as exc:
                if exc.status_code == 404:  # padre oculto: no se revela
                    raise HTTPException(403, "No tienes permiso de edición donde está esta página")
                raise
        else:
            _assert_root_writer(cur, page["workspace_id"], user["id"])
        before = permissions.member_levels(cur, page["id"], page["workspace_id"])
        position = None
        if page["kind"] != "row":
            position = next_page_position(cur, page["workspace_id"], page["parent_id"])
        new_id = clone_page(cur, page["id"], page["parent_id"], user["id"], " (copia)", position)
        after = permissions.levels_by_user(cur, str(new_id), page["workspace_id"])
        for member in before:
            if member["role"] == "owner" or member["user_id"] == str(user["id"]):
                continue
            if permissions.RANK[after.get(member["user_id"], "none")] > permissions.RANK[member["level"]]:
                cur.execute(
                    "INSERT INTO page_permissions (page_id, user_id, level, granted_by) VALUES (%s, %s, %s, %s)",
                    (new_id, member["user_id"], member["level"], user["id"]),
                )
        cur.execute("SELECT * FROM pages WHERE id = %s", (new_id,))
        return cur.fetchone()


@router.post("/pages/{page_id}/favorite")
def set_favorite(page_id: str, body: FavoriteIn, user: CurrentUser):
    with transaction() as cur:
        page = page_access(cur, page_id, user["id"])
        if body.value:
            cur.execute(
                "INSERT INTO favorites (user_id, page_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                (user["id"], page["id"]),
            )
        else:
            cur.execute("DELETE FROM favorites WHERE user_id = %s AND page_id = %s", (user["id"], page["id"]))
    return {"is_favorite": body.value}


@router.get("/pages/{page_id}/export")
def export_page(page_id: str, user: CurrentUser):
    with transaction() as cur:
        page = page_access(cur, page_id, user["id"])
        access = permissions.accessible_page_levels(cur, str(page["workspace_id"]), user["id"], page["role"])
        markdown = page_markdown(cur, page, access)
    filename = quote(f"{page['title'] or 'pagina'}.md")
    return Response(
        content=markdown,
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
    )


@router.get("/pages/{page_id}/comments")
def list_comments(page_id: str, user: CurrentUser):
    with transaction() as cur:
        page = page_access(cur, page_id, user["id"])
        cur.execute(
            """
            SELECT c.id, c.body, c.created_at, c.user_id, u.name AS user_name
            FROM comments c LEFT JOIN users u ON u.id = c.user_id
            WHERE c.page_id = %s ORDER BY c.created_at
            """,
            (page["id"],),
        )
        return cur.fetchall()


@router.post("/pages/{page_id}/comments", status_code=201)
def add_comment(page_id: str, body: CommentIn, user: CurrentUser):
    with transaction() as cur:
        page = page_access(cur, page_id, user["id"], need="comment")
        cur.execute(
            """
            INSERT INTO comments (page_id, user_id, body) VALUES (%s, %s, %s)
            RETURNING id, body, created_at, user_id
            """,
            (page["id"], user["id"], body.body.strip()),
        )
        comment = cur.fetchone()
    return {**comment, "user_name": user["name"]}


@router.delete("/comments/{comment_id}")
def delete_comment(comment_id: str, user: CurrentUser):
    cid = parse_uuid(comment_id)
    with transaction() as cur:
        cur.execute("SELECT page_id FROM comments WHERE id = %s AND user_id = %s", (cid, user["id"]))
        comment = cur.fetchone()
        if not comment:
            raise HTTPException(404, "Comentario no encontrado")
        # Hay que seguir pudiendo comentar en la página (sin acceso → 404 uniforme).
        try:
            page_access(cur, comment["page_id"], user["id"], need="comment")
        except HTTPException as exc:
            if exc.status_code == 404:
                raise HTTPException(404, "Comentario no encontrado")
            raise
        cur.execute("DELETE FROM comments WHERE id = %s AND user_id = %s", (cid, user["id"]))
    return {"ok": True}
