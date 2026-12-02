import asyncio
import json
import time
import uuid
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, WebSocket
from fastapi.encoders import jsonable_encoder
from starlette.concurrency import run_in_threadpool
from starlette.websockets import WebSocketState

from .. import permissions
from ..db import transaction
from ..deps import SESSION_COOKIE, page_access
from ..realtime import TITLE_LOCK, CloseSignal, Connection, clean_client_id, hub, user_color

router = APIRouter(tags=["realtime"])

MAX_MESSAGE_CHARS = 4096
IDLE_TIMEOUT = 60  # el cliente envía "ping" cada 15 s
RATE_WINDOW = 10.0
RATE_LIMIT = 150

# Códigos de cierre propios (el cliente no reintenta con 4401/4403/4404).
CLOSE_UNAUTHORIZED = 4401
CLOSE_FORBIDDEN = 4403
CLOSE_NOT_FOUND = 4404


class AccessLost(Exception):
    def __init__(self, code: int, reason: str):
        self.code = code
        self.reason = reason


def _authorize(token: str | None, page_id: str) -> dict:
    """Valida la sesión y el nivel efectivo en la página. Se ejecuta en un hilo (psycopg es síncrono).

    Se llama al conectar y en cada ping (15 s): si el usuario perdió el acceso → AccessLost(4404).
    """
    if not token:
        raise AccessLost(CLOSE_UNAUTHORIZED, "No autenticado")
    with transaction() as cur:
        cur.execute(
            """
            SELECT u.id, u.name FROM sessions s JOIN users u ON u.id = s.user_id
            WHERE s.token = %s AND s.expires_at > now()
            """,
            (token,),
        )
        user = cur.fetchone()
        if not user:
            raise AccessLost(CLOSE_UNAUTHORIZED, "La sesión expiró")
        try:
            page = page_access(cur, page_id, user["id"])
        except HTTPException:
            raise AccessLost(CLOSE_NOT_FOUND, "Página no encontrada")
    return {
        "user_id": str(user["id"]),
        "name": user["name"],
        "level": page["level"],
        "can_write": page["level"] == "edit" and not page["in_trash"],
    }


def _writable_page(cur, conn: Connection) -> dict | None:
    """Página del socket si el usuario sigue teniendo acceso; lanza AccessLost si lo perdió."""
    try:
        page = page_access(cur, conn.page_id, conn.user_id)
    except HTTPException:
        raise AccessLost(CLOSE_NOT_FOUND, "Página no encontrada")
    page["writable"] = page["level"] == "edit" and not page["in_trash"]
    return page


def _lockable_block(conn: Connection, block_id: str) -> dict | None:
    """Comprueba en BD que el bloque es de la página y que el usuario sigue pudiendo editarla."""
    with transaction() as cur:
        page = _writable_page(cur, conn)
        cur.execute(
            """
            SELECT id, parent_block_id, type, content, props, position
            FROM blocks WHERE id = %s AND page_id = %s
            """,
            (block_id, conn.page_id),
        )
        row = cur.fetchone()
        if not row:
            return None
        refs = permissions.referenced_pages(row)
        if refs and page["role"] != "owner":
            # El estado del bloque va en lock_result: sin títulos de páginas que este usuario no ve.
            visible = permissions.visible_for_users(cur, str(page["workspace_id"]), refs, [conn.user_id])
            row = permissions.redact_block(row, visible[conn.user_id])
        return {**row, "writable": page["writable"], "level": page["level"]}


def _lockable_title(conn: Connection) -> dict | None:
    """Comprueba en BD que el usuario sigue pudiendo editar la página para bloquear su título."""
    with transaction() as cur:
        page = _writable_page(cur, conn)
        return {"title": page["title"], "writable": page["writable"], "level": page["level"]}


def _same_origin(websocket: WebSocket) -> bool:
    origin = websocket.headers.get("origin")
    if not origin:
        return True  # clientes que no son navegador (no envían cookies de terceros)
    hosts = {websocket.headers.get("host", "")}
    hosts.update(h.strip() for h in websocket.headers.get("x-forwarded-host", "").split(",") if h.strip())
    return urlsplit(origin).netloc in hosts


def _block_payload(row: dict) -> dict:
    return jsonable_encoder({k: row[k] for k in ("id", "parent_block_id", "type", "content", "props", "position")})


async def _safe_close(websocket: WebSocket, code: int, reason: str = "") -> None:
    if websocket.client_state == WebSocketState.CONNECTED:
        try:
            await websocket.close(code, reason)
        except Exception:
            pass


async def _sender(websocket: WebSocket, conn: Connection) -> None:
    while True:
        message = await conn.queue.get()
        if message is None:
            await _safe_close(websocket, 1013, "Reconecta para sincronizar")
            return
        if isinstance(message, CloseSignal):
            await _safe_close(websocket, message.code, message.reason)
            return
        await websocket.send_text(json.dumps(message, ensure_ascii=False))


async def _handle(conn: Connection, websocket: WebSocket, message: dict) -> None:
    kind = message.get("type")
    if kind == "ping":
        auth = await run_in_threadpool(_authorize, websocket.cookies.get(SESSION_COOKIE), conn.page_id)
        if conn.can_write and not auth["can_write"]:
            hub.release(conn)
        conn.can_write = auth["can_write"]
        conn.level = auth["level"]
        hub._put(conn, {"type": "pong", "can_write": conn.can_write, "level": conn.level})
        return
    if kind not in ("lock", "unlock", "touch"):
        hub._put(conn, {"type": "error", "message": "Mensaje no reconocido"})
        return
    raw_id = message.get("block_id")
    if raw_id == TITLE_LOCK:
        block_id = TITLE_LOCK  # clave reservada: el título de esta página
    else:
        try:
            block_id = str(uuid.UUID(str(raw_id)))
        except ValueError:
            hub._put(conn, {"type": "error", "message": "Identificador de bloque no válido"})
            return
    if kind == "unlock":
        hub.release(conn, block_id)
        return
    if kind == "touch" and hub.refresh(conn, block_id):
        return
    if not conn.can_write:
        hub._put(conn, {"type": "lock_result", "block_id": block_id, "ok": False,
                        "message": "No tienes permiso de edición en esta página"})
        return
    is_title = block_id == TITLE_LOCK
    if is_title:
        row = await run_in_threadpool(_lockable_title, conn)
    else:
        row = await run_in_threadpool(_lockable_block, conn, block_id)
    if not row or not row["writable"]:
        if row and not row["writable"]:
            if conn.can_write:
                hub.release(conn)
            conn.can_write = False
            conn.level = row["level"]
        hub._put(conn, {"type": "lock_result", "block_id": block_id, "ok": False,
                        "message": "No puedes editar " + ("el título" if is_title else "este bloque")})
        return
    ok, holder = hub.acquire(conn, block_id)
    result = {"type": "lock_result", "block_id": block_id, "ok": ok}
    if not ok:
        result["holder"] = holder
        if is_title:
            result["message"] = f"{holder['name']} está editando el título"
            result["title"] = row["title"]
        else:
            result["message"] = f"{holder['name']} está editando este bloque"
            result["block"] = _block_payload(row)
    hub._put(conn, result)


@router.websocket("/ws/pages/{page_id}")
async def page_socket(websocket: WebSocket, page_id: str):
    if not _same_origin(websocket):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    try:
        pid = str(uuid.UUID(page_id))
        auth = await run_in_threadpool(_authorize, websocket.cookies.get(SESSION_COOKIE), pid)
    except ValueError:
        await websocket.close(CLOSE_NOT_FOUND, "Página no encontrada")
        return
    except AccessLost as exc:
        await websocket.close(exc.code, exc.reason)
        return

    conn = Connection(
        page_id=pid,
        user_id=auth["user_id"],
        name=auth["name"],
        color=user_color(auth["user_id"]),
        can_write=auth["can_write"],
        client_id=clean_client_id(websocket.query_params.get("client")),
        level=auth["level"],
    )
    hub.join(conn)  # asigna el color de la pestaña y envía welcome + bloqueos actuales
    sender = asyncio.create_task(_sender(websocket, conn))
    window_start, count = time.monotonic(), 0
    try:
        while True:
            receive = asyncio.ensure_future(websocket.receive())
            done, _ = await asyncio.wait({receive, sender}, timeout=IDLE_TIMEOUT, return_when=asyncio.FIRST_COMPLETED)
            if receive not in done:
                receive.cancel()
                if sender not in done:
                    await _safe_close(websocket, 1001, "Sin actividad")
                break
            event = receive.result()
            if event["type"] == "websocket.disconnect":
                break
            text = event.get("text")
            if text is None:
                await _safe_close(websocket, 1003, "Solo se aceptan mensajes de texto")
                break
            if len(text) > MAX_MESSAGE_CHARS:
                await _safe_close(websocket, 1009, "Mensaje demasiado grande")
                break
            now = time.monotonic()
            if now - window_start > RATE_WINDOW:
                window_start, count = now, 0
            count += 1
            if count > RATE_LIMIT:
                continue  # se descartan los excesos; los bloqueos caducan solos
            try:
                message = json.loads(text)
            except ValueError:
                message = None
            if not isinstance(message, dict):
                hub._put(conn, {"type": "error", "message": "Mensaje no válido"})
                continue
            await _handle(conn, websocket, message)
    except AccessLost as exc:
        await _safe_close(websocket, exc.code, exc.reason)
    except Exception:
        # Desconexiones abruptas (RuntimeError/WebSocketDisconnect al enviar o recibir).
        pass
    finally:
        hub.leave(conn)
        sender.cancel()
