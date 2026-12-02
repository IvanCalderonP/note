"""Reevaluación de los WebSocket abiertos cuando cambian los permisos efectivos.

Se llama desde endpoints REST (hilos) DESPUÉS de confirmar la transacción: al cambiar permisos de
una página, al moverla (cambia la herencia) o al cambiar/quitar a un miembro. Cada socket de las
páginas afectadas recibe ``permissions_changed`` con su nivel nuevo, o se cierra con 4404 si lo
perdió. Los demás sockets del espacio de los usuarios afectados reciben ``permissions_changed``
con ``page_affected: false`` para que recarguen la barra lateral.
"""

import logging

from . import permissions
from .db import transaction
from .realtime import hub

log = logging.getLogger("notion.permissions")

SUBTREE_SQL = """
WITH RECURSIVE sub AS (
    SELECT id, 0 AS depth FROM pages WHERE id = %(id)s
    UNION ALL
    SELECT p.id, s.depth + 1 FROM pages p JOIN sub s ON p.parent_id = s.id WHERE s.depth < 500
)
SELECT id FROM sub
"""


def subtree_ids(cur, page_id) -> list[str]:
    cur.execute(SUBTREE_SQL, {"id": page_id})
    return [str(row["id"]) for row in cur.fetchall()]


def recheck(workspace_id, page_ids=None, user_ids=None) -> None:
    """Recalcula el acceso de los sockets abiertos. ``page_ids`` None = todas las páginas del espacio;
    ``user_ids`` None = todos los usuarios conectados. Nunca lanza: el ping de 15 s es la red de seguridad."""
    try:
        _recheck(str(workspace_id), page_ids, user_ids)
    except Exception:
        log.exception("No se pudieron reevaluar los permisos de los sockets abiertos")


def _recheck(workspace_id: str, page_ids, user_ids) -> None:
    conns = hub.snapshot()
    if user_ids is not None:
        wanted_users = {str(u) for u in user_ids}
        conns = [c for c in conns if c.user_id in wanted_users]
    if not conns:
        return
    affected = None if page_ids is None else {str(p) for p in page_ids}
    open_pages = list({c.page_id for c in conns})
    updates = []
    with transaction() as cur:
        cur.execute(
            "SELECT id, archived_at FROM pages WHERE id = ANY(%s) AND workspace_id = %s",
            (open_pages, workspace_id),
        )
        in_workspace = {str(row["id"]): row["archived_at"] for row in cur.fetchall()}
        levels_cache: dict[str, dict[str, str]] = {}
        for conn in conns:
            if conn.page_id not in in_workspace:
                continue
            if affected is not None and conn.page_id not in affected:
                updates.append((conn, {"page_affected": False}))
                continue
            if conn.page_id not in levels_cache:
                levels_cache[conn.page_id] = permissions.levels_by_user(cur, conn.page_id, workspace_id)
            level = levels_cache[conn.page_id].get(conn.user_id, "none")
            archived = in_workspace[conn.page_id] is not None
            caps = permissions.capabilities("", level)
            updates.append((conn, {
                "page_affected": True,
                "page_id": conn.page_id,
                "level": level,
                "can_write": caps["can_write"] and not archived,
                "can_comment": caps["can_comment"] and not archived,
            }))
    hub.apply_access(updates)


# --- Redacción por receptor de las difusiones en vivo -----------------------------------------
def _message_refs(message: dict) -> set[str]:
    """Páginas (distintas de la sala) cuyo id o título viaja en el mensaje."""
    kind = message.get("type")
    if kind == "block_upsert" and isinstance(message.get("block"), dict):
        return permissions.referenced_pages(message["block"])
    if kind == "block_delete":
        return {str(pid) for pid in message.get("archived_pages") or []}
    if kind == "page_update" and isinstance(message.get("page"), dict) and message["page"].get("parent_id"):
        return {str(message["page"]["parent_id"])}
    return set()


def _redact_message(message: dict, visible) -> dict:
    kind = message.get("type")
    if kind == "block_upsert":
        return {**message, "block": permissions.redact_block(message["block"], visible)}
    if kind == "block_delete":
        return {**message, "archived_pages": [p for p in message.get("archived_pages") or [] if visible.can(p)]}
    if kind == "page_update":
        page = dict(message["page"])
        if page.get("parent_id") and not visible.can(page["parent_id"]):
            page["parent_id"] = None
        return {**message, "page": page}
    return message


def redact_for_users(page_id: str, user_ids, message: dict):
    """Hook de hub.publish: None si no hay nada que redactar; si no, una variante por usuario y la
    variante sin acceso (clave None) para conexiones que entren mientras tanto."""
    refs = _message_refs(message)
    if not refs:
        return None
    variants = {None: _redact_message(message, permissions.DENY_ALL)}
    with transaction() as cur:
        cur.execute("SELECT workspace_id FROM pages WHERE id = %s", (page_id,))
        row = cur.fetchone()
        if not row:
            return variants
        visible = permissions.visible_for_users(cur, str(row["workspace_id"]), refs, user_ids)
    for uid, access in visible.items():
        variants[uid] = _redact_message(message, access)
    return variants


hub.redactor = redact_for_users
