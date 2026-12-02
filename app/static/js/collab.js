import { CLIENT_ID } from "./api.js";

const PING_MS = 15000;
const STALE_MS = 40000;
const TOUCH_MS = 5000;
const MAX_BACKOFF_MS = 30000;
const FATAL_CODES = new Set([4401, 4403, 4404]);

// Conexión WebSocket de una página: presencia, bloqueos por bloque y cambios remotos.
// Si el socket cae, la edición sigue funcionando por REST y se reconecta con backoff exponencial.
export class PageCollab {
  constructor(pageId, handlers = {}) {
    this.pageId = pageId;
    this.handlers = handlers;
    this.ws = null;
    this.connId = null;
    this.userId = null;
    this.color = null;
    this.connected = false;
    this.everConnected = false;
    this.closed = false;
    this.attempt = 0;
    this.retryTimer = null;
    this.pingTimer = null;
    this.lastMessage = 0;
    this.wanted = null; // bloque que este cliente quiere tener bloqueado
    this.lastTouch = 0;
    this.connect();
  }

  connect() {
    if (this.closed) return;
    const scheme = location.protocol === "https:" ? "wss" : "ws";
    const url = `${scheme}://${location.host}/ws/pages/${this.pageId}?client=${encodeURIComponent(CLIENT_ID)}`;
    let ws;
    try {
      ws = new WebSocket(url);
    } catch {
      this.scheduleReconnect();
      return;
    }
    this.ws = ws;
    ws.addEventListener("message", (event) => {
      if (ws !== this.ws) return;
      this.lastMessage = Date.now();
      let message;
      try {
        message = JSON.parse(event.data);
      } catch {
        return;
      }
      this.onMessage(message);
    });
    ws.addEventListener("close", (event) => {
      if (ws !== this.ws) return;
      this.ws = null;
      const wasConnected = this.connected;
      this.connected = false;
      clearInterval(this.pingTimer);
      if (wasConnected) this.handlers.onStatus?.(false);
      if (this.closed) return;
      if (FATAL_CODES.has(event.code)) {
        this.handlers.onFatal?.(event.reason || "Sin acceso a la colaboración en tiempo real", event.code);
        return;
      }
      this.scheduleReconnect();
    });
  }

  scheduleReconnect() {
    if (this.closed) return;
    clearTimeout(this.retryTimer);
    const base = Math.min(MAX_BACKOFF_MS, 1000 * 2 ** this.attempt);
    this.attempt += 1;
    this.retryTimer = setTimeout(() => this.connect(), base / 2 + Math.random() * base / 2);
  }

  onMessage(message) {
    switch (message.type) {
      case "welcome": {
        const resumed = this.everConnected;
        this.connected = true;
        this.everConnected = true;
        this.attempt = 0;
        this.connId = message.conn_id;
        this.userId = message.user_id;
        this.color = message.color;
        clearInterval(this.pingTimer);
        this.pingTimer = setInterval(() => this.heartbeat(), PING_MS);
        this.handlers.onStatus?.(true, { resumed, canWrite: message.can_write, level: message.level });
        // Reintento de presencia/bloqueo: si estaba editando un bloque, lo vuelve a pedir.
        if (this.wanted) this.send({ type: "lock", block_id: this.wanted });
        break;
      }
      case "presence":
        this.handlers.onPresence?.(Array.isArray(message.users) ? message.users : []);
        break;
      case "locks":
        this.handlers.onLocks?.(Array.isArray(message.locks) ? message.locks : []);
        break;
      case "lock_result":
        if (!message.ok && message.block_id === this.wanted) this.wanted = null;
        this.handlers.onLockResult?.(message);
        break;
      case "pong":
        // El servidor reevalúa el nivel efectivo en cada ping (15 s).
        this.handlers.onAccess?.(message);
        break;
      case "permissions_changed":
        this.handlers.onPermissions?.(message);
        break;
      case "block_upsert":
      case "block_delete":
      case "page_update":
      case "page_reload":
        this.handlers.onChange?.(message);
        break;
      default:
        break;
    }
  }

  heartbeat() {
    if (!this.ws) return;
    if (Date.now() - this.lastMessage > STALE_MS) {
      // Conexión zombi: se fuerza el cierre para reconectar.
      try {
        this.ws.close();
      } catch {
        // ignorado
      }
      return;
    }
    this.send({ type: "ping" });
  }

  send(message) {
    if (!this.connected || !this.ws || this.ws.readyState !== WebSocket.OPEN) return false;
    this.ws.send(JSON.stringify(message));
    return true;
  }

  lock(blockId) {
    this.wanted = blockId;
    this.lastTouch = Date.now();
    this.send({ type: "lock", block_id: blockId });
  }

  unlock(blockId) {
    if (this.wanted === blockId) this.wanted = null;
    this.send({ type: "unlock", block_id: blockId });
  }

  touch(blockId) {
    this.wanted = blockId;
    const now = Date.now();
    if (now - this.lastTouch < TOUCH_MS) return;
    this.lastTouch = now;
    this.send({ type: "touch", block_id: blockId });
  }

  close() {
    this.closed = true;
    clearTimeout(this.retryTimer);
    clearInterval(this.pingTimer);
    const ws = this.ws;
    this.ws = null;
    this.connected = false;
    if (ws) {
      try {
        ws.close(1000);
      } catch {
        // ignorado
      }
    }
  }
}
