from fastapi import APIRouter, HTTPException
from psycopg.types.json import Jsonb

from .. import permissions
from ..db import transaction
from ..deps import ClientId, CurrentUser, page_access, parse_uuid
from ..realtime import hub
from ..schemas import BlockCreate, BlockMove, BlockUpdate
from ..services import block_position, clean_block, insert_block

router = APIRouter(prefix="/api", tags=["blocks"])

BLOCK_SUBTREE = """
WITH RECURSIVE sub AS (
    SELECT id FROM blocks WHERE id = %(id)s
    UNION ALL
    SELECT b.id FROM blocks b JOIN sub s ON b.parent_block_id = s.id
)
"""


def _optional_uuid(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return parse_uuid(value)
    except HTTPException:
        raise HTTPException(400, "Identificador de bloque no válido")


def _check_parent(cur, page_id, parent_block_id: str | None) -> str | None:
    parent_id = _optional_uuid(parent_block_id)
    if parent_id is None:
        return None
    cur.execute("SELECT 1 FROM blocks WHERE id = %s AND page_id = %s", (parent_id, page_id))
    if not cur.fetchone():
        raise HTTPException(400, "El bloque padre no pertenece a esta página")
    return parent_id


def _assert_subtree_unlocked(cur, block: dict, user_id, client_id: str | None) -> None:
    if not hub.has_locks(block["page_id"]):
        return
    cur.execute(BLOCK_SUBTREE + "SELECT id FROM sub", {"id": block["id"]})
    hub.assert_unlocked([row["id"] for row in cur.fetchall()], user_id, client_id)


PAGE_SUBTREE = """
WITH RECURSIVE sub AS (
    SELECT id FROM pages WHERE id = ANY(%(ids)s)
    UNION ALL
    SELECT p.id FROM pages p JOIN sub s ON p.parent_id = s.id
)
"""


def _archive_child_pages(cur, block: dict, page: dict, user_id) -> list:
    """Al borrar un bloque de subpágina/base de datos, la página hija va a la papelera (reversible).

    Solo se archivan páginas que cuelgan de esta misma página y a las que no apunta ningún otro
    bloque que sobreviva (p. ej. un bloque duplicado), así nunca se pierde contenido referenciado.
    """
    cur.execute(
        BLOCK_SUBTREE
        + """
        SELECT DISTINCT p.id FROM blocks b
        JOIN sub ON sub.id = b.id
        JOIN pages p ON p.id::text = b.props->>'page_id'
        WHERE b.type = 'child_page' AND p.parent_id = %(page)s AND p.archived_at IS NULL
          AND NOT EXISTS (
              SELECT 1 FROM blocks o
              WHERE o.type = 'child_page' AND o.props->>'page_id' = p.id::text
                AND o.id NOT IN (SELECT id FROM sub)
          )
        """,
        {"id": block["id"], "page": block["page_id"]},
    )
    roots = [row["id"] for row in cur.fetchall()]
    if roots and page["role"] != "owner":
        # Solo se archivan las subpáginas cuyo subárbol entero puede editar quien borra el bloque;
        # las demás se quedan donde están (el bloque se borra igualmente).
        access = permissions.accessible_page_levels(cur, str(page["workspace_id"]), user_id, page["role"])
        allowed = []
        for root in roots:
            cur.execute(PAGE_SUBTREE + "SELECT id FROM sub", {"ids": [root]})
            if all(access.can(row["id"], "edit") for row in cur.fetchall()):
                allowed.append(root)
        roots = allowed
    if not roots:
        return []
    cur.execute(
        PAGE_SUBTREE
        + "UPDATE pages SET archived_at = now() WHERE id IN (SELECT id FROM sub) AND archived_at IS NULL RETURNING id",
        {"ids": roots},
    )
    return [row["id"] for row in cur.fetchall()]


def _for_actor(cur, block: dict, page: dict, user_id) -> dict:
    """Respuesta REST: el bloque sin títulos/ids de páginas que quien escribe no puede ver."""
    refs = permissions.referenced_pages(block)
    if not refs or page["role"] == "owner":
        return block
    visible = permissions.visible_for_users(cur, str(page["workspace_id"]), refs, [str(user_id)])
    return permissions.redact_block(block, visible[str(user_id)])


def _broadcast_block(block: dict, client_id: str | None) -> None:
    payload = {k: block[k] for k in ("id", "parent_block_id", "type", "content", "props", "position")}
    hub.publish(block["page_id"], {"type": "block_upsert", "block": payload}, exclude_client=client_id)


def _load_block(cur, block_id: str, user_id, write: bool = True) -> tuple[dict, dict]:
    cur.execute("SELECT * FROM blocks WHERE id = %s", (block_id,))
    block = cur.fetchone()
    if not block:
        raise HTTPException(404, "Bloque no encontrado")
    try:
        page = page_access(cur, block["page_id"], user_id, write=write)
    except HTTPException as exc:
        if exc.status_code == 404:  # mismo mensaje que un bloque inexistente
            raise HTTPException(404, "Bloque no encontrado")
        raise
    return block, page


@router.post("/pages/{page_id}/blocks", status_code=201)
def create_block(page_id: str, body: BlockCreate, user: CurrentUser, client_id: ClientId):
    pid = parse_uuid(page_id)
    with transaction() as cur:
        page = page_access(cur, pid, user["id"], write=True)
        parent_id = _check_parent(cur, page["id"], body.parent_block_id)
        content, props = clean_block(body.type, body.content, body.props)
        position = block_position(cur, page["id"], parent_id, _optional_uuid(body.after_id))
        block = insert_block(cur, page["id"], parent_id, body.type, content, props, position)
        cur.execute("UPDATE pages SET updated_at = now() WHERE id = %s", (page["id"],))
        response = _for_actor(cur, block, page, user["id"])
    _broadcast_block(block, client_id)
    return response


@router.patch("/blocks/{block_id}")
def update_block(block_id: str, body: BlockUpdate, user: CurrentUser, client_id: ClientId):
    bid = parse_uuid(block_id)
    with transaction() as cur:
        block, page = _load_block(cur, bid, user["id"])
        hub.assert_unlocked([bid], user["id"], client_id)
        block_type = body.type or block["type"]
        content = body.content if body.content is not None else block["content"]
        props = body.props if body.props is not None else block["props"]
        if block["type"] == "child_page" and isinstance(body.props, dict) and body.props.get("restricted"):
            # El cliente recibió las props ocultas (subpágina sin acceso): se conservan las guardadas.
            props = block["props"]
        content, props = clean_block(block_type, content, props)
        cur.execute(
            """
            UPDATE blocks SET type = %s, content = %s, props = %s, updated_at = now()
            WHERE id = %s RETURNING *
            """,
            (block_type, content, Jsonb(props), bid),
        )
        updated = cur.fetchone()
        cur.execute("UPDATE pages SET updated_at = now() WHERE id = %s", (block["page_id"],))
        response = _for_actor(cur, updated, page, user["id"])
    _broadcast_block(updated, client_id)
    return response


@router.delete("/blocks/{block_id}")
def delete_block(block_id: str, user: CurrentUser, client_id: ClientId):
    bid = parse_uuid(block_id)
    with transaction() as cur:
        block, page = _load_block(cur, bid, user["id"])
        _assert_subtree_unlocked(cur, block, user["id"], client_id)
        archived = _archive_child_pages(cur, block, page, user["id"])
        cur.execute("DELETE FROM blocks WHERE id = %s", (bid,))
        cur.execute("UPDATE pages SET updated_at = now() WHERE id = %s", (block["page_id"],))
    for page_id in archived:
        hub.publish(page_id, {"type": "page_reload"})
    hub.publish(
        block["page_id"],
        {"type": "block_delete", "block_id": bid, "archived_pages": archived},
        exclude_client=client_id,
    )
    return {"ok": True, "archived_pages": archived}


@router.post("/blocks/{block_id}/move")
def move_block(block_id: str, body: BlockMove, user: CurrentUser, client_id: ClientId):
    bid = parse_uuid(block_id)
    with transaction() as cur:
        block, page = _load_block(cur, bid, user["id"])
        _assert_subtree_unlocked(cur, block, user["id"], client_id)
        parent_id = _check_parent(cur, block["page_id"], body.parent_block_id)
        if parent_id:
            cur.execute(BLOCK_SUBTREE + "SELECT 1 FROM sub WHERE id = %(target)s", {"id": bid, "target": parent_id})
            if cur.fetchone():
                raise HTTPException(400, "Un bloque no puede moverse dentro de sí mismo")
        position = block_position(cur, block["page_id"], parent_id, _optional_uuid(body.after_id), exclude_id=bid)
        cur.execute(
            """
            UPDATE blocks SET parent_block_id = %s, position = %s, updated_at = now()
            WHERE id = %s RETURNING *
            """,
            (parent_id, position, bid),
        )
        moved = cur.fetchone()
        cur.execute("UPDATE pages SET updated_at = now() WHERE id = %s", (block["page_id"],))
        response = _for_actor(cur, moved, page, user["id"])
    _broadcast_block(moved, client_id)
    return response
