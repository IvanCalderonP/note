"""Colaboración en tiempo real: presencia, difusión de cambios y bloqueo exclusivo por bloque.

Todo el estado vive en memoria de este proceso, así que la aplicación debe ejecutarse con un
único worker de uvicorn. Con varios workers cada uno tendría sus propias salas y bloqueos.
"""

import asyncio
import logging
import re
import threading
import time
import uuid
from dataclasses import dataclass, field

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder

LOCK_TTL = 30.0  # segundos sin actividad tras los que un bloqueo caduca
SWEEP_INTERVAL = 5.0
MAX_LOCKS_PER_CONNECTION = 5
SEND_QUEUE_SIZE = 256
COLORS = [
    "#e03e3e", "#d9730d", "#c29300", "#0f7b6c", "#0b6e99",
    "#6940a5", "#ad1a72", "#2f9e44", "#1c7ed6", "#e8590c",
]
CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
# Clave reservada para bloquear el título de la página con el mismo mecanismo que los bloques.
# Los bloques se identifican por UUID, así que nunca colisiona con un bloque real.
TITLE_LOCK = "title"


def user_color(user_id) -> str:
    return COLORS[uuid.UUID(str(user_id)).int % len(COLORS)]


def pick_color(preferred: str, taken: set[str]) -> str:
    """Color de la conexión: el del usuario si está libre en la sala; si no, el siguiente libre."""
    if preferred not in taken:
        return preferred
    start = COLORS.index(preferred) if preferred in COLORS else 0
    for offset in range(1, len(COLORS)):
        candidate = COLORS[(start + offset) % len(COLORS)]
        if candidate not in taken:
            return candidate
    return preferred


def clean_client_id(value: str | None) -> str | None:
    return value if value and CLIENT_ID_RE.fullmatch(value) else None


@dataclass(frozen=True)
class CloseSignal:
    """Mensaje interno de la cola: el emisor cierra el socket con este código (p. ej. 4404)."""
    code: int
    reason: str = ""


@dataclass(eq=False)
class Connection:
    page_id: str
    user_id: str
    name: str
    color: str
    can_write: bool
    client_id: str | None
    level: str = "view"
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=SEND_QUEUE_SIZE))
    overflow: bool = False

    def public(self) -> dict:
        return {"conn_id": self.id, "user_id": self.user_id, "name": self.name, "color": self.color}


def lock_key(page_id: str, block_id: str) -> str:
    """Clave interna del bloqueo: los UUID de bloque son globales; el título es uno por página."""
    return f"{TITLE_LOCK}:{page_id}" if block_id == TITLE_LOCK else block_id


@dataclass
class BlockLock:
    block_id: str  # UUID del bloque o TITLE_LOCK
    page_id: str
    conn: Connection
    expires: float

    @property
    def key(self) -> str:
        return lock_key(self.page_id, self.block_id)

    def public(self) -> dict:
        return {"block_id": self.block_id, **self.conn.public()}


class Hub:
    def __init__(self):
        self.rooms: dict[str, dict[str, Connection]] = {}
        self.locks: dict[str, BlockLock] = {}
        # Los endpoints REST síncronos corren en hilos; el mutex protege salas y bloqueos.
        self.mutex = threading.Lock()
        self.loop: asyncio.AbstractEventLoop | None = None
        self._sweeper: asyncio.Task | None = None
        # Redacción por receptor (app/access_sync.py): fn(page_id, user_ids, message) que devuelve
        # None si el mensaje no necesita redacción o {user_id: mensaje, None: mensaje sin acceso}.
        self.redactor = None

    # --- Ciclo de vida --------------------------------------------------------
    def start(self) -> None:
        self.loop = asyncio.get_running_loop()
        self._sweeper = self.loop.create_task(self._sweep_forever())

    async def stop(self) -> None:
        if self._sweeper:
            self._sweeper.cancel()
        for room in list(self.rooms.values()):
            for conn in list(room.values()):
                self._put(conn, None)

    async def _sweep_forever(self) -> None:
        while True:
            await asyncio.sleep(SWEEP_INTERVAL)
            self.sweep()

    # --- Salas ----------------------------------------------------------------
    def join(self, conn: Connection) -> None:
        """Registra la conexión (cada pestaña es una conexión con su propio color) y le da la bienvenida."""
        stale = []
        with self.mutex:
            room = self.rooms.setdefault(conn.page_id, {})
            # Una reconexión de la misma pestaña sustituye al socket anterior y hereda sus bloqueos.
            if conn.client_id:
                stale = [c for c in room.values() if c.client_id == conn.client_id and c.user_id == conn.user_id]
            for old in stale:
                room.pop(old.id, None)
            taken = {c.color for c in room.values()}
            conn.color = pick_color(conn.color, taken)
            if stale:
                conn.color = stale[0].color if stale[0].color not in taken else conn.color
            room[conn.id] = conn
            for lock in self.locks.values():
                if lock.conn in stale:
                    lock.conn = conn
        for old in stale:
            self._put(old, None)
        self._put(conn, {"type": "welcome", **conn.public(), "can_write": conn.can_write, "level": conn.level, "lock_ttl": LOCK_TTL})
        self._put(conn, {"type": "locks", "locks": self.page_locks(conn.page_id)})
        self.broadcast_presence(conn.page_id)

    def leave(self, conn: Connection) -> None:
        with self.mutex:
            room = self.rooms.get(conn.page_id, {})
            room.pop(conn.id, None)
            if not room:
                self.rooms.pop(conn.page_id, None)
            released = self._drop_locks(lambda lock: lock.conn is conn)
        if released:
            self.broadcast_locks(conn.page_id)
        self.broadcast_presence(conn.page_id)

    def presence(self, page_id: str) -> list[dict]:
        with self.mutex:
            return [c.public() for c in self.rooms.get(page_id, {}).values()]

    # --- Bloqueos ---------------------------------------------------------------
    def _drop_locks(self, predicate) -> list[BlockLock]:
        dropped = [lock for lock in self.locks.values() if predicate(lock)]
        for lock in dropped:
            self.locks.pop(lock.key, None)
        return dropped

    def page_locks(self, page_id: str) -> list[dict]:
        now = time.monotonic()
        with self.mutex:
            return [
                lock.public() for lock in self.locks.values()
                if lock.page_id == page_id and lock.expires > now
            ]

    def acquire(self, conn: Connection, block_id: str) -> tuple[bool, dict | None]:
        """Concede el bloqueo si está libre, caducado o ya es de esta misma conexión (pestaña)."""
        now = time.monotonic()
        key = lock_key(conn.page_id, block_id)
        with self.mutex:
            current = self.locks.get(key)
            if current and current.expires > now and current.conn is not conn:
                return False, self.holder_public(current.conn, conn.user_id)
            changed = not current or current.conn is not conn or current.expires <= now
            self.locks[key] = BlockLock(block_id, conn.page_id, conn, now + LOCK_TTL)
            mine = sorted(
                (lock for lock in self.locks.values() if lock.conn is conn), key=lambda lock: lock.expires
            )
            for lock in mine[:-MAX_LOCKS_PER_CONNECTION]:
                self.locks.pop(lock.key, None)
                changed = True
        if changed:
            self.broadcast_locks(conn.page_id)
        return True, None

    def refresh(self, conn: Connection, block_id: str) -> bool:
        now = time.monotonic()
        with self.mutex:
            lock = self.locks.get(lock_key(conn.page_id, block_id))
            if lock and lock.conn is conn and lock.expires > now:
                lock.expires = now + LOCK_TTL
                return True
        return False

    def release(self, conn: Connection, block_id: str | None = None) -> None:
        with self.mutex:
            released = self._drop_locks(
                lambda lock: lock.conn is conn and (block_id is None or lock.block_id == block_id)
            )
        if released:
            self.broadcast_locks(conn.page_id)

    def sweep(self) -> None:
        now = time.monotonic()
        with self.mutex:
            expired = self._drop_locks(lambda lock: lock.expires <= now)
        for page_id in {lock.page_id for lock in expired}:
            self.broadcast_locks(page_id)

    @staticmethod
    def holder_public(holder: Connection, viewer_user_id) -> dict:
        """Datos del titular; si es otra pestaña del propio usuario se nombra así."""
        data = holder.public()
        if str(holder.user_id) == str(viewer_user_id):
            data["name"] = "Tu otra pestaña"
        return data

    def _check_holder(self, lock: BlockLock | None, uid: str, client_id: str | None, what: str) -> None:
        """Lanza 409 si el bloqueo vigente pertenece a otra persona u otra pestaña (requiere el mutex).

        El titular es la pestaña que envía ``client_id`` (cabecera X-Client-Id) y debe además ser
        el mismo usuario. Sin ``client_id`` (clientes que no son la web) solo se distingue por usuario.
        """
        if not lock or lock.expires <= time.monotonic():
            return
        holder = lock.conn
        if client_id:
            is_holder = holder.client_id == client_id and holder.user_id == uid
        else:
            is_holder = holder.user_id == uid
        if not is_holder:
            who = self.holder_public(holder, uid)["name"]
            raise HTTPException(409, f"{who} está editando {what}. Espera a que termine para modificarlo.")

    def assert_unlocked(self, block_ids, user_id, client_id: str | None = None) -> None:
        """Usado por la API REST: rechaza cambios sobre bloques que edita otra persona u otra pestaña."""
        uid = str(user_id)
        with self.mutex:
            if not self.locks:
                return
            for block_id in block_ids:
                bid = str(block_id)
                if bid == TITLE_LOCK:
                    continue
                self._check_holder(self.locks.get(bid), uid, client_id, "este bloque")

    def assert_title_unlocked(self, page_id, user_id, client_id: str | None = None) -> None:
        """Usado por la API REST: rechaza cambiar el título si lo edita otra persona u otra pestaña."""
        with self.mutex:
            if not self.locks:
                return
            lock = self.locks.get(lock_key(str(page_id), TITLE_LOCK))
            self._check_holder(lock, str(user_id), client_id, "el título")

    def has_locks(self, page_id) -> bool:
        pid = str(page_id)
        with self.mutex:
            return any(lock.page_id == pid for lock in self.locks.values())

    # --- Permisos ---------------------------------------------------------------
    def snapshot(self, page_ids=None) -> list[Connection]:
        """Conexiones abiertas (de las páginas dadas, o de todas). Seguro desde hilos."""
        with self.mutex:
            if page_ids is None:
                return [c for room in self.rooms.values() for c in room.values()]
            wanted = {str(pid) for pid in page_ids}
            return [c for pid, room in self.rooms.items() if pid in wanted for c in room.values()]

    def apply_access(self, updates: list[tuple[Connection, dict]]) -> None:
        """Aplica niveles recalculados (desde hilos): cierra con 4404 a quien perdió el acceso,
        suelta bloqueos si ya no puede editar y avisa al cliente con ``permissions_changed``."""
        if self.loop is None or self.loop.is_closed() or not updates:
            return
        self.loop.call_soon_threadsafe(self._apply_access, updates)

    def _apply_access(self, updates: list[tuple[Connection, dict]]) -> None:
        for conn, info in updates:
            message = {"type": "permissions_changed", **info}
            if info.get("page_affected"):
                level = info.get("level", "none")
                if level == "none":
                    conn.can_write = False
                    self._put(conn, message)
                    self.release(conn)
                    self._put(conn, CloseSignal(4404, "Ya no tienes acceso a esta página"))
                    continue
                can_write = bool(info.get("can_write"))
                lost_write = conn.can_write and not can_write
                conn.can_write = can_write
                conn.level = level
                self._put(conn, message)
                if lost_write:
                    self.release(conn)  # el resto de la sala ve que el bloque queda libre
                continue
            self._put(conn, message)

    # --- Envío ---------------------------------------------------------------
    def _put(self, conn: Connection, message) -> None:
        """Encola un mensaje (debe llamarse desde el bucle de eventos)."""
        if conn.overflow:
            return
        try:
            conn.queue.put_nowait(message)
        except asyncio.QueueFull:
            # Cliente demasiado lento: se le desconecta y recargará el estado al reconectar.
            conn.overflow = True
            while not conn.queue.empty():
                conn.queue.get_nowait()
            conn.queue.put_nowait(None)

    def _fanout(self, page_id: str, message: dict, exclude_client: str | None = None) -> None:
        with self.mutex:
            targets = list(self.rooms.get(page_id, {}).values())
        for conn in targets:
            if exclude_client and conn.client_id == exclude_client:
                continue
            self._put(conn, message)

    def broadcast_presence(self, page_id: str) -> None:
        self._fanout(page_id, {"type": "presence", "users": self.presence(page_id)})

    def broadcast_locks(self, page_id: str) -> None:
        self._fanout(page_id, {"type": "locks", "locks": self.page_locks(page_id)})

    def publish(self, page_id, message: dict, exclude_client: str | None = None) -> None:
        """Difunde un cambio a los sockets de la página. Seguro desde hilos de la API REST.

        Si el mensaje puede contener títulos o ids de otras páginas (subpáginas, menciones, padre,
        páginas archivadas), se redacta POR RECEPTOR según su acceso. Si la redacción falla, no se
        envía (los clientes se resincronizan al reconectar).
        """
        if self.loop is None or self.loop.is_closed():
            return
        pid = str(page_id)
        with self.mutex:
            room = self.rooms.get(pid)
            if not room:
                return
            user_ids = {c.user_id for c in room.values()}
        variants = None
        if self.redactor is not None:
            try:
                variants = self.redactor(pid, user_ids, message)
            except Exception:
                logging.getLogger("notion.realtime").exception("No se pudo redactar la difusión; se descarta")
                return
        if variants is None:
            payload = jsonable_encoder(message)
            self.loop.call_soon_threadsafe(self._fanout, pid, payload, exclude_client)
            return
        encoded = {uid: jsonable_encoder(msg) for uid, msg in variants.items()}
        self.loop.call_soon_threadsafe(self._fanout_variants, pid, encoded, exclude_client)

    def _fanout_variants(self, page_id: str, encoded: dict, exclude_client: str | None = None) -> None:
        """Cada conexión recibe la variante de su usuario; quien entró después, la variante sin acceso."""
        with self.mutex:
            targets = list(self.rooms.get(page_id, {}).values())
        for conn in targets:
            if exclude_client and conn.client_id == exclude_client:
                continue
            payload = encoded.get(conn.user_id, encoded.get(None))
            if payload is not None:
                self._put(conn, payload)

hub = Hub()
