// Rutas limpias de la SPA (History API).
//
//   /                          inicio (redirige a la página de inicio del espacio)
//   /papelera                  papelera
//   /p/<slug>-<uuid32>         página; <uuid32> = UUID completo sin guiones (32 hex)
//   /p/<slug>-<uuid32>?b=<id>  página + salto al bloque (resultado de búsqueda abierto aparte)
//   /join/<token>              invitación (la captura app.js)
//
// El slug es solo decorativo: la página se identifica por los 32 hex finales, así que una URL con
// un título viejo sigue abriendo la misma página y luego se reemplaza por la canónica. No hay
// resolución de ids cortos en el servidor (ni colisiones ni enumeración): el UUID completo se pide
// a /api/pages/<uuid> con la misma comprobación de acceso y 404 uniforme de siempre.
//
// Compatibilidad: los enlaces antiguos «#/p/<uuid>», «#/p/<uuid>?b=<bloque>» y «#/trash» se
// convierten en la ruta limpia equivalente (las menciones guardadas siguen con href="#/p/<uuid>").
//
// Este módulo no toca window/document al importarse: las funciones puras se prueban con Node.

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const HEX32 = /^[0-9a-f]{32}$/i;
// Último segmento de /p/…: slug opcional seguido del id (32 hex o UUID con guiones).
const PAGE_PATH = /^\/p\/(?:[^/]*?-)?([0-9a-f]{32}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\/?$/i;
const LEGACY_PAGE = /^#\/p\/([0-9a-f-]{36})(?:\?b=([0-9a-f-]{36}))?$/i;
const SLUG_MAX = 60;
export const TRASH_PATH = "/papelera";
export const HOME_PATH = "/";

function toUuid(value) {
  const hex = String(value || "").replace(/-/g, "").toLowerCase();
  if (!HEX32.test(hex)) return null;
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

function blockId(value) {
  return UUID.test(value || "") ? value.toLowerCase() : null;
}

// «Mi plan de trabajo ñandú 🚀» → «mi-plan-de-trabajo-nandu». Solo [a-z0-9-], máx. 60.
export function slugify(title) {
  const slug = String(title || "")
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .replace(/ß/g, "ss")
    .replace(/æ/g, "ae")
    .replace(/œ/g, "oe")
    .replace(/ø/g, "o")
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, SLUG_MAX)
    .replace(/-+$/g, "");
  return slug || "sin-titulo";
}

// Ruta canónica de una página ({id, title}). Con blockId añade ?b=<bloque>.
export function pagePath(page, block = null) {
  const uuid = toUuid(page?.id);
  if (!uuid) return HOME_PATH;
  const path = `/p/${slugify(page.title)}-${uuid.replace(/-/g, "")}`;
  const b = blockId(block);
  return b ? `${path}?b=${b}` : path;
}

// Hash antiguo («#/p/<uuid>», «#/p/<uuid>?b=…», «#/trash», «#/») → ruta limpia, o null.
export function legacyHashPath(hash) {
  const value = String(hash || "");
  if (!value.startsWith("#/")) return null;
  if (value === "#/trash") return TRASH_PATH;
  const match = value.match(LEGACY_PAGE);
  if (match) {
    const uuid = toUuid(match[1]);
    if (!uuid) return HOME_PATH;
    return pagePath({ id: uuid }, match[2]);
  }
  return HOME_PATH;
}

// {pathname, search} → {name: "page", pageId, blockId} | {name: "invalid"} | {name: "trash"} | {name: "home"}.
export function parsePath(loc) {
  let pathname = String(loc?.pathname || "/");
  try {
    pathname = decodeURIComponent(pathname);
  } catch {
    // Secuencia % inválida: se usa tal cual (no coincidirá con una página).
  }
  const page = pathname.match(PAGE_PATH);
  if (page) {
    const params = new URLSearchParams(loc?.search || "");
    return { name: "page", pageId: toUuid(page[1]), blockId: blockId(params.get("b")) };
  }
  if (pathname.startsWith("/p/")) return { name: "invalid" }; // /p/… mal formada o id truncado: «no encontrada»
  if (pathname === TRASH_PATH || pathname === `${TRASH_PATH}/`) return { name: "trash" };
  return { name: "home", known: pathname === "/" };
}

// Ruta interna de la app a la que lleva un enlace del mismo origen, o null si no es de la SPA.
export function internalTarget(url, current) {
  if (url.origin !== current.origin) return null;
  if (url.pathname === current.pathname && url.search === current.search && url.hash.startsWith("#/")) {
    return legacyHashPath(url.hash);
  }
  if (url.hash) return null; // anclas dentro del documento u otros usos del hash
  const route = parsePath(url);
  if (route.name === "home" && !route.known) return null; // /api, /static, /join, /ws…
  return `${url.pathname}${url.search}`;
}

// --- Navegación (solo navegador) ------------------------------------------------------------------
let onRoute = null;

export function currentPath() {
  return `${location.pathname}${location.search}`;
}

// Cambia la URL sin navegar (canonizar el slug, quitar ?b=, convertir un hash antiguo).
export function replacePath(path) {
  if (path !== `${currentPath()}${location.hash}`) history.replaceState(history.state, "", path);
}

export function navigate(path, { replace = false } = {}) {
  if (path === currentPath() && !location.hash) {
    if (replace) replacePath(path);
  } else if (replace) {
    history.replaceState(null, "", path);
  } else {
    history.pushState(null, "", path);
  }
  return onRoute?.();
}

export function openInNewTab(path) {
  window.open(path, "_blank", "noopener");
}

function onDocumentClick(event) {
  if (event.defaultPrevented || event.button !== 0) return;
  if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return; // pestaña/ventana nueva: navegador
  const anchor = event.target.closest?.("a[href]");
  if (!anchor || anchor.hasAttribute("download")) return;
  const target = anchor.getAttribute("target");
  if (target && target !== "_self") return;
  if (anchor.isContentEditable && !anchor.classList.contains("mention")) return;
  let url;
  try {
    url = new URL(anchor.getAttribute("href"), location.href);
  } catch {
    return;
  }
  const path = internalTarget(url, location);
  if (!path) return;
  event.preventDefault();
  navigate(path);
}

// Registra el manejador de rutas, atrás/adelante, hashes antiguos pegados a mano y el interceptor
// de clics en enlaces internos del mismo origen (los externos y /api, /static… no se tocan).
export function startRouter(handler) {
  if (onRoute) {
    onRoute = handler;
    return;
  }
  onRoute = handler;
  window.addEventListener("popstate", () => onRoute?.());
  window.addEventListener("hashchange", () => {
    if (location.hash.startsWith("#/")) onRoute?.();
  });
  document.addEventListener("click", onDocumentClick);
}
