import { api, uploadFile } from "./api.js";
import { el, toast, contextMenu, promptDialog, escapeHtml } from "./ui.js";
import { openInNewTab, pagePath } from "./router.js";

export const BLOCK_OPTIONS = [
  { type: "paragraph", label: "Texto", icon: "¶", keywords: "texto parrafo paragraph p" },
  { type: "heading_1", label: "Título 1", icon: "H1", keywords: "titulo encabezado heading h1" },
  { type: "heading_2", label: "Título 2", icon: "H2", keywords: "titulo encabezado heading h2" },
  { type: "heading_3", label: "Título 3", icon: "H3", keywords: "titulo encabezado heading h3" },
  { type: "bulleted_list", label: "Lista con viñetas", icon: "•", keywords: "lista bullet vinetas" },
  { type: "numbered_list", label: "Lista numerada", icon: "1.", keywords: "lista numerada numbered" },
  { type: "to_do", label: "Lista de tareas", icon: "☑", keywords: "tarea todo checkbox pendiente" },
  { type: "toggle", label: "Alternar", icon: "▸", keywords: "toggle desplegable colapsable" },
  { type: "quote", label: "Cita", icon: "❝", keywords: "cita quote" },
  { type: "callout", label: "Aviso", icon: "💡", keywords: "callout aviso nota destacado" },
  { type: "code", label: "Código", icon: "</>", keywords: "codigo code snippet" },
  { type: "divider", label: "Divisor", icon: "—", keywords: "linea divisor separador divider" },
  { type: "image", label: "Imagen", icon: "🖼️", keywords: "imagen foto image" },
  { type: "file", label: "Archivo", icon: "📎", keywords: "archivo adjunto file" },
  { type: "bookmark", label: "Marcador web", icon: "🔗", keywords: "enlace web bookmark url" },
  { type: "child_page", label: "Subpágina", icon: "📄", keywords: "pagina subpagina page" },
  { type: "child_database", label: "Base de datos", icon: "🗃️", keywords: "tabla database base datos" },
];

const TURN_INTO = BLOCK_OPTIONS.filter((o) => !o.type.startsWith("child_"));
const TEXT_TYPES = new Set([
  "paragraph", "heading_1", "heading_2", "heading_3", "bulleted_list", "numbered_list",
  "to_do", "toggle", "quote", "callout",
]);
const CONTINUE_TYPES = new Set(["bulleted_list", "numbered_list", "to_do"]);
const PLACEHOLDERS = {
  paragraph: "Escribe algo o pulsa / para ver los comandos",
  heading_1: "Título 1",
  heading_2: "Título 2",
  heading_3: "Título 3",
  bulleted_list: "Elemento de lista",
  numbered_list: "Elemento numerado",
  to_do: "Pendiente",
  toggle: "Alternar",
  quote: "Cita",
  callout: "Escribe algo en el aviso",
};
const DEFAULT_PROPS = {
  to_do: { checked: false },
  toggle: { open: true },
  callout: { icon: "💡" },
  code: { language: "plaintext" },
  image: { url: "", caption: "" },
  file: { url: "", name: "" },
  bookmark: { url: "" },
};
const SHORTCUTS = [
  { prefix: "# ", type: "heading_1" },
  { prefix: "## ", type: "heading_2" },
  { prefix: "### ", type: "heading_3" },
  { prefix: "- ", type: "bulleted_list" },
  { prefix: "* ", type: "bulleted_list" },
  { prefix: "1. ", type: "numbered_list" },
  { prefix: "[] ", type: "to_do" },
  { prefix: "> ", type: "quote" },
  { prefix: "```", type: "code" },
  { prefix: "---", type: "divider" },
];
const CODE_LANGUAGES = [
  "plaintext", "python", "javascript", "typescript", "html", "css", "sql", "bash",
  "json", "java", "c", "cpp", "csharp", "go", "rust", "php", "markdown",
];

const byPosition = (a, b) => a.position - b.position;
const BLOCK_FIELDS = ["id", "parent_block_id", "type", "content", "props", "position"];
const LOCK_COLOR = /^#[0-9a-f]{6}$/i;

// --- Colores (texto c-*, fondo bg-*) y menciones de página ---------------------------------
// Misma lista blanca que app/sanitizer.py y app/services.py (props.color / props.bg).
export const COLORS = [
  { name: "gray", label: "Gris" },
  { name: "brown", label: "Marrón" },
  { name: "orange", label: "Naranja" },
  { name: "yellow", label: "Amarillo" },
  { name: "green", label: "Verde" },
  { name: "blue", label: "Azul" },
  { name: "purple", label: "Morado" },
  { name: "pink", label: "Rosa" },
  { name: "red", label: "Rojo" },
];
const COLOR_NAMES = new Set(COLORS.map((c) => c.name));
const COLOR_KINDS = { c: "Color de texto", bg: "Color de fondo" };
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const MENTION_LIMIT = 8;
const MENTION_MISSING = "Página no disponible";

function elementOf(node) {
  return node?.nodeType === Node.ELEMENT_NODE ? node : node?.parentElement || null;
}

function mentionLabel(page) {
  return `${page.icon || "📄"} ${page.title || "Sin título"}`;
}

function foldText(text) {
  return String(text || "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
}

function colorClassOf(node, kind) {
  return [...(node.classList || [])].find((cls) => cls.startsWith(`${kind}-`) && COLOR_NAMES.has(cls.slice(kind.length + 1))) || null;
}

function hasColorClass(node) {
  return node.nodeName === "SPAN" && !!(colorClassOf(node, "c") || colorClassOf(node, "bg"));
}

// Posición de texto (como Range.toString) desde el inicio del campo hasta (node, offset).
function textOffset(field, node, offset) {
  const range = document.createRange();
  range.selectNodeContents(field);
  range.setEnd(node, offset);
  return range.toString().length;
}

// Punto DOM para una posición de texto. No cae dentro de una mención (es atómica).
function textPoint(field, target) {
  let remaining = Math.max(0, target);
  const walker = document.createTreeWalker(field, NodeFilter.SHOW_TEXT);
  let lastMention = null;
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const mention = node.parentElement?.closest("a.mention");
    const length = node.data.length;
    if (mention && field.contains(mention)) {
      lastMention = mention;
      const parent = mention.parentNode;
      const index = [...parent.childNodes].indexOf(mention);
      if (remaining === 0) return [parent, index];
      if (remaining <= length) return [parent, index + 1]; // dentro: se lleva tras la mención
      remaining -= length;
      continue;
    }
    if (remaining <= length) return [node, remaining];
    remaining -= length;
  }
  if (lastMention) {
    const parent = lastMention.parentNode;
    return [parent, [...parent.childNodes].indexOf(lastMention) + 1];
  }
  return [field, field.childNodes.length];
}

function setTextSelection(field, start, end = start) {
  const range = document.createRange();
  const [startNode, startOffset] = textPoint(field, start);
  const [endNode, endOffset] = textPoint(field, end);
  range.setStart(startNode, startOffset);
  range.setEnd(endNode, endOffset);
  const sel = window.getSelection();
  sel.removeAllRanges();
  sel.addRange(range);
}

// Copia el contenido de un rango conservando los elementos que lo envuelven hasta `root`.
function cloneWithin(range, root) {
  let fragment = range.cloneContents();
  for (let node = range.commonAncestorContainer; node && node !== root; node = node.parentNode) {
    if (node.nodeType !== Node.ELEMENT_NODE) continue;
    const shell = node.cloneNode(false);
    shell.append(fragment);
    fragment = document.createDocumentFragment();
    fragment.append(shell);
  }
  return fragment;
}

// &nbsp; entre dos caracteres visibles vuelve a ser un espacio normal (no cambia longitudes).
function relaxNbsp(field) {
  const nodes = [];
  const walker = document.createTreeWalker(field, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) nodes.push(node);
  const charAt = (index, pos) => {
    while (index >= 0 && index < nodes.length) {
      const data = nodes[index].data;
      if (pos < 0) {
        index -= 1;
        pos = index >= 0 ? nodes[index].data.length - 1 : 0;
      } else if (pos >= data.length) {
        index += 1;
        pos = 0;
      } else {
        return data[pos];
      }
    }
    return null;
  };
  nodes.forEach((node, index) => {
    if (!node.data.includes("\u00a0") || node.parentElement?.closest("a.mention")) return;
    const chars = [...node.data];
    let changed = false;
    // Índices por unidades UTF-16 para casar con charAt.
    let pos = 0;
    for (let i = 0; i < chars.length; i += 1) {
      if (chars[i] === "\u00a0") {
        const prev = charAt(index, pos - 1);
        const next = charAt(index, pos + 1);
        if (prev && next && !/\s/.test(prev) && !/\s/.test(next)) {
          chars[i] = " ";
          changed = true;
        }
      }
      pos += chars[i].length;
    }
    if (changed) node.data = chars.join("");
  });
}

// Limpia el HTML generado al colorear: sin estilos inline, sin <span> vacíos o sin clase y
// fusionando <span> hermanos con las mismas clases (así reaplicar no anida sin fin).
function tidyInline(root) {
  for (const node of root.querySelectorAll("[style]")) node.removeAttribute("style");
  // Orden canónico (igual que el sanitizador): color de texto y luego fondo.
  for (const span of root.querySelectorAll("span[class]")) {
    const classes = [colorClassOf(span, "c"), colorClassOf(span, "bg")].filter(Boolean).join(" ");
    if (classes && span.className !== classes) span.className = classes;
  }
  for (const node of [...root.querySelectorAll("span, b, i, u, s, code, mark, a")]) {
    if (!node.textContent && !node.querySelector("br")) node.remove();
  }
  for (const span of [...root.querySelectorAll("span")]) {
    if (!span.getAttribute("class")?.trim() && !span.classList.contains("mention")) span.replaceWith(...span.childNodes);
  }
  const merge = (parent) => {
    let child = parent.firstChild;
    while (child) {
      const next = child.nextSibling;
      if (
        child.nodeName === "SPAN" && next?.nodeName === "SPAN" &&
        child.className === next.className && child.className
      ) {
        child.append(...next.childNodes);
        next.remove();
        continue;
      }
      if (child.nodeType === Node.ELEMENT_NODE) merge(child);
      child = next;
    }
  };
  merge(root);
  root.normalize();
}

function pickBlock(raw) {
  return Object.fromEntries(BLOCK_FIELDS.map((key) => [key, raw[key] ?? (key === "props" ? {} : null)]));
}

// Clases del nodo .block: tipo, tarea hecha y color de bloque (solo tipos de texto).
function blockClass(block) {
  const parts = ["block", `block-${block.type}`];
  if (block.props?.checked) parts.push("is-done");
  if (TEXT_TYPES.has(block.type)) {
    if (COLOR_NAMES.has(block.props?.color)) parts.push(`blk-c-${block.props.color}`);
    if (COLOR_NAMES.has(block.props?.bg)) parts.push(`blk-bg-${block.props.bg}`);
  }
  return parts.join(" ");
}

function sameBlock(a, b) {
  return BLOCK_FIELDS.every((key) =>
    key === "props" ? JSON.stringify(a.props || {}) === JSON.stringify(b.props || {}) : (a[key] ?? null) === (b[key] ?? null),
  );
}

function fieldText(field) {
  return (field.textContent || "").replace(/\u00a0/g, " ");
}

function htmlToText(html) {
  const holder = document.createElement("div");
  holder.innerHTML = html;
  holder.querySelectorAll("br").forEach((br) => br.replaceWith("\n"));
  return holder.textContent;
}

function normalizeUrl(value) {
  const url = value.trim();
  if (!url) return "";
  if (/^(https?:\/\/|mailto:|\/)/i.test(url)) return url;
  return `https://${url}`;
}

function caretOffset(field) {
  const sel = window.getSelection();
  if (!sel.rangeCount) return 0;
  const range = sel.getRangeAt(0);
  const pre = document.createRange();
  pre.selectNodeContents(field);
  pre.setEnd(range.endContainer, range.endOffset);
  return pre.toString().length;
}

function isCaretAtStart(field) {
  return window.getSelection().isCollapsed && caretOffset(field) === 0;
}

function isCaretAtEnd(field) {
  return window.getSelection().isCollapsed && caretOffset(field) >= fieldText(field).length;
}

function setCaret(field, where) {
  const range = document.createRange();
  if (where === "start" || where === "end") {
    range.selectNodeContents(field);
    range.collapse(where === "start");
  } else {
    let remaining = Math.max(0, Number(where) || 0);
    const walker = document.createTreeWalker(field, NodeFilter.SHOW_TEXT);
    let placed = false;
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      if (remaining <= node.textContent.length) {
        range.setStart(node, remaining);
        range.collapse(true);
        placed = true;
        break;
      }
      remaining -= node.textContent.length;
    }
    if (!placed) {
      range.selectNodeContents(field);
      range.collapse(false);
    }
  }
  const sel = window.getSelection();
  sel.removeAllRanges();
  sel.addRange(range);
}

// --- Resaltado de código (highlight.js local, colores de VS Code en app.css) ---
// El DOM del bloque solo contiene nodos de texto y <span class="hljs-*">; siempre termina con
// un "\n" centinela para que el último salto de línea sea visible (readContent lo descarta).
const HLJS_LANGUAGES = { html: "xml" };
const CONTROL_KEYWORDS = new Set([
  "if", "else", "elseif", "elif", "for", "foreach", "while", "do", "switch", "case", "default",
  "break", "continue", "return", "try", "catch", "finally", "throw", "yield", "await", "match",
  "goto", "import", "from", "export", "fi", "then", "done", "esac", "in", "with", "raise",
  "except", "pass", "begin", "end",
]);
const CODE_HISTORY_LIMIT = 200;
const CODE_HIGHLIGHT_DELAY = 50;
let plaintextOnlySupport = null;

function supportsPlaintextOnly() {
  if (plaintextOnlySupport === null) {
    const probe = document.createElement("div");
    probe.contentEditable = "plaintext-only";
    plaintextOnlySupport = probe.contentEditable === "plaintext-only";
  }
  return plaintextOnlySupport;
}

function highlightCodeHtml(text, language) {
  const hljs = window.hljs;
  const name = HLJS_LANGUAGES[language] || language;
  if (!hljs || language === "plaintext" || !hljs.getLanguage(name)) return null;
  try {
    return hljs
      .highlight(text, { language: name, ignoreIllegals: true })
      .value.replace(/<span class="hljs-keyword">([a-z_]+)<\/span>/g, (match, word) =>
        CONTROL_KEYWORDS.has(word) ? `<span class="hljs-keyword hljs-control">${word}</span>` : match,
      );
  } catch {
    return null;
  }
}

// El HTML viene de highlight.js, que escapa el texto; el contenido guardado sigue siendo texto plano.
function paintCode(field, text, language) {
  field.dataset.lang = language;
  const html = highlightCodeHtml(text, language);
  if (html === null) field.textContent = `${text}\n`;
  else field.innerHTML = `${html}\n`;
}

// Texto del bloque tal como lo ve el usuario: texto + <br> (y divs si el navegador los crea).
function codeText(root) {
  let out = "";
  const walk = (node) => {
    for (const child of node.childNodes) {
      if (child.nodeType === Node.TEXT_NODE) out += child.data;
      else if (child.nodeName === "BR") out += "\n";
      else {
        if (child.nodeName === "DIV" && out && !out.endsWith("\n")) out += "\n";
        walk(child);
      }
    }
  };
  walk(root);
  return out;
}

// Copia al portapapeles. Sin contexto seguro (http://IP) no hay navigator.clipboard: se usa un
// textarea fuera de pantalla + execCommand, devolviendo después el foco y la selección al editor.
function legacyCopy(text) {
  const active = document.activeElement;
  const sel = window.getSelection();
  const ranges = [];
  for (let i = 0; i < sel.rangeCount; i += 1) ranges.push(sel.getRangeAt(i).cloneRange());
  const area = el("textarea", { readonly: true, "aria-hidden": "true", tabindex: "-1", class: "clipboard-proxy" });
  area.value = text;
  document.body.append(area);
  let ok = false;
  try {
    area.focus({ preventScroll: true });
    area.select();
    ok = document.execCommand("copy");
  } catch {
    ok = false;
  }
  area.remove();
  if (active && active !== document.body && document.contains(active)) active.focus({ preventScroll: true });
  sel.removeAllRanges();
  for (const range of ranges) sel.addRange(range);
  return ok;
}

async function copyToClipboard(text) {
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // Permiso denegado o contexto no seguro: se prueba el método clásico.
    }
  }
  return legacyCopy(text);
}

function codeOffset(field, container, offset) {
  const range = document.createRange();
  range.selectNodeContents(field);
  range.setEnd(container, offset);
  const holder = document.createElement("div");
  holder.append(range.cloneContents());
  return codeText(holder).length;
}

function codeSelection(field) {
  const sel = window.getSelection();
  if (!sel.rangeCount) return null;
  const range = sel.getRangeAt(0);
  if (!field.contains(range.startContainer) || !field.contains(range.endContainer)) return null;
  return {
    start: codeOffset(field, range.startContainer, range.startOffset),
    end: codeOffset(field, range.endContainer, range.endOffset),
  };
}

function codePoint(field, target) {
  let remaining = target;
  const walker = document.createTreeWalker(field, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    if (node.nodeType === Node.TEXT_NODE) {
      if (remaining <= node.data.length) return [node, remaining];
      remaining -= node.data.length;
    } else if (node.nodeName === "BR") {
      if (remaining === 0) return [node.parentNode, [...node.parentNode.childNodes].indexOf(node)];
      remaining -= 1;
    }
  }
  return [field, field.childNodes.length];
}

function setCodeSelection(field, start, end) {
  const range = document.createRange();
  const [startNode, startOffset] = codePoint(field, start);
  const [endNode, endOffset] = codePoint(field, end);
  range.setStart(startNode, startOffset);
  range.setEnd(endNode, endOffset);
  const sel = window.getSelection();
  sel.removeAllRanges();
  sel.addRange(range);
}

export class BlockEditor {
  constructor(container, { pageId, workspaceId, editable, commentOnly = false, allowChildPages = true, getPages, onNavigate, onPagesChanged }) {
    this.container = container;
    this.pageId = pageId;
    this.workspaceId = workspaceId;
    // Permisos por página: sin «Editar» el editor es de solo lectura; con «Comentar» además se
    // marca commentOnly (los comentarios siguen abiertos; los bloques no se pueden tocar).
    this.editable = !!editable;
    this.commentOnly = !this.editable && !!commentOnly;
    container.classList.toggle("is-readonly", !this.editable);
    container.classList.toggle("is-comment-only", this.commentOnly);
    this.allowChildPages = allowChildPages;
    this.getPages = getPages;
    this.onNavigate = onNavigate;
    this.onPagesChanged = onPagesChanged;
    this.blocks = [];
    this.saveTimers = new Map();
    this.highlightTimers = new Map();
    this.codeHistory = new Map();
    this.composing = false;
    this.focusRequest = null;
    this.dragId = null;
    this.dropState = null;
    this.slash = null;
    this.toolbar = null;
    // Colaboración en tiempo real (opcional): bloqueo del bloque enfocado y cambios remotos.
    this.collab = null;
    this.activeId = null;
    this.remoteLocks = new Map();
    this.pendingRemote = new Map();
    this.mutationSeq = 0;
    // Menciones: menú «@»/«[[», texto guardado por página (para las no disponibles) y nodos ya
    // decorados (su texto visible ya no es el guardado).
    this.mention = null;
    this.mentionDismissed = null;
    this.mentionTexts = new Map();
    this.decoratedMentions = new WeakSet();
    this.palette = null;
    container.classList.add("block-editor");
    // Clic en una mención: navega dentro de la SPA (también en solo lectura).
    container.addEventListener("click", (e) => this.onMentionClick(e));
    if (editable) {
      container.addEventListener("focusout", () => setTimeout(() => {
        if (this.mention && document.activeElement !== this.mention.field) this.closeMention();
      }, 0));
      container.addEventListener("focusin", () => this.syncActive());
      container.addEventListener("focusout", () => setTimeout(() => this.syncActive(), 0));
      container.addEventListener("keydown", (e) => this.onKeydown(e));
      container.addEventListener("input", (e) => this.onInput(e));
      container.addEventListener("paste", (e) => this.onPaste(e));
      container.addEventListener("beforeinput", (e) => this.onBeforeInput(e));
      container.addEventListener("compositionstart", () => { this.composing = true; });
      container.addEventListener("compositionend", (e) => {
        this.composing = false;
        this.onInput(e);
      });
      container.addEventListener("mouseup", () => {
        this.updateToolbar();
        this.syncMentionCaret();
      });
      container.addEventListener("keyup", (e) => {
        this.updateToolbar();
        if (!["ArrowUp", "ArrowDown", "Enter", "Tab", "Escape"].includes(e.key)) this.syncMentionCaret();
      });
    }
  }

  load(blocks) {
    this.blocks = [...blocks].sort(byPosition);
    this.render();
  }

  flush() {
    for (const id of [...this.saveTimers.keys()]) this.saveNow(id);
  }

  find(id) {
    return this.blocks.find((b) => b.id === id);
  }

  siblings(parentId) {
    return this.blocks.filter((b) => (b.parent_block_id ?? null) === (parentId ?? null));
  }

  sortBlocks() {
    this.blocks.sort(byPosition);
  }

  subtreeIds(id, out = new Set()) {
    out.add(id);
    for (const child of this.siblings(id)) this.subtreeIds(child.id, out);
    return out;
  }

  isInSubtree(rootId, id) {
    let current = this.find(id);
    while (current) {
      if (current.id === rootId) return true;
      current = current.parent_block_id ? this.find(current.parent_block_id) : null;
    }
    return false;
  }

  flatOrder(parentId = null, out = []) {
    for (const block of this.siblings(parentId)) {
      out.push(block);
      this.flatOrder(block.id, out);
    }
    return out;
  }

  // Oculto = algún ancestro es un alternar cerrado (sus hijos no se dibujan).
  isHidden(block) {
    let parent = block.parent_block_id ? this.find(block.parent_block_id) : null;
    while (parent) {
      if (parent.type === "toggle" && parent.props?.open !== true) return true;
      parent = parent.parent_block_id ? this.find(parent.parent_block_id) : null;
    }
    return false;
  }

  fieldFor(id) {
    return this.container.querySelector(`[data-editable="${id}"]`);
  }

  adjacentField(id, step) {
    const order = this.flatOrder();
    let index = order.findIndex((b) => b.id === id) + step;
    while (index >= 0 && index < order.length) {
      if (this.fieldFor(order[index].id)) return order[index];
      index += step;
    }
    return null;
  }

  caretFor(id) {
    const field = this.fieldFor(id);
    return field && document.activeElement === field ? caretOffset(field) : "end";
  }

  focusBlock(id, caret = "end") {
    const field = this.fieldFor(id);
    if (!field) return;
    field.focus();
    setCaret(field, caret);
  }

  render() {
    const request = this.focusRequest;
    this.focusRequest = null;
    const children = [this.renderList(null)];
    if (this.editable) {
      children.push(el("div", { class: "add-block-zone", onclick: () => this.appendParagraph() }, "+ Haz clic aquí para añadir un bloque"));
    }
    this.container.replaceChildren(...children);
    if (request) this.focusBlock(request.id, request.caret);
    this.applyLockState();
    if (this.editable) this.syncActive();
  }

  // --- Colaboración en tiempo real ---------------------------------------------------------
  // El bloque enfocado se bloquea en el servidor; al salir se guarda primero y luego se libera.
  syncActive() {
    const field = document.activeElement?.closest?.("[data-editable]");
    const id = field && this.container.contains(field) ? field.dataset.editable : null;
    if (id === this.activeId) return;
    const previous = this.activeId;
    this.activeId = id;
    if (previous) this.releaseBlock(previous);
    if (id) this.collab?.lock(id);
    this.applyLockState();
  }

  async releaseBlock(id) {
    if (this.saveTimers.has(id)) await this.saveNow(id);
    if (this.activeId === id) return;
    this.collab?.unlock(id);
    this.applyPending(id);
  }

  // Bloqueo por pestaña: solo es "propio" el bloqueo de esta conexión; el de otra pestaña del
  // mismo usuario también cuenta como ajeno.
  setLocks(locks, myConnId, myUserId) {
    this.myUserId = myUserId;
    this.remoteLocks = new Map(locks.filter((lock) => lock.conn_id !== myConnId).map((lock) => [lock.block_id, lock]));
    const holder = this.activeId && this.remoteLocks.get(this.activeId);
    if (holder) this.handleLockDenied({ block_id: this.activeId, message: `${this.holderName(holder)} está editando este bloque` });
    this.applyLockState();
  }

  holderName(holder) {
    return holder.user_id === this.myUserId ? "Tu otra pestaña" : holder.name;
  }

  handleLockDenied({ block_id: id, block, message }) {
    clearTimeout(this.saveTimers.get(id));
    this.saveTimers.delete(id);
    if (this.activeId === id) {
      this.activeId = null;
      this.fieldFor(id)?.blur();
    }
    this.pendingRemote.delete(id);
    if (block) this.applyRemoteBlock(block, { force: true });
    if (message) toast(message, "error");
    this.applyLockState();
  }

  // Estilo "Google Sheets": el bloque que edita otra pestaña queda dentro de un cuadro del color
  // de su titular con una bandera con su nombre y no se puede enfocar ni seleccionar. El bloque
  // propio en edición se marca con un cuadro suave de su color.
  applyLockState() {
    const mine = this.collab && this.activeId && !this.remoteLocks.has(this.activeId) ? this.activeId : null;
    const myColor = LOCK_COLOR.test(this.collab?.color || "") ? this.collab.color : null;
    for (const node of this.container.querySelectorAll(".block[data-block]")) {
      const holder = this.remoteLocks.get(node.dataset.block);
      const row = node.querySelector(":scope > .block-row");
      const field = row?.querySelector("[data-editable]");
      if (holder) {
        const color = LOCK_COLOR.test(holder.color || "") ? holder.color : "#e03e3e";
        node.classList.remove("is-mine");
        node.classList.add("is-locked");
        node.style.setProperty("--lock-color", color);
        if (!row) continue;
        for (const part of row.querySelectorAll(":scope > .block-handle, :scope > .block-content")) {
          if (part.classList.contains("code-wrap")) {
            // En código solo el botón «Copiar» sigue activo: copiar no modifica nada.
            part.inert = false;
            for (const inner of part.querySelectorAll(":scope > .code-text, :scope .code-lang")) inner.inert = true;
          } else {
            part.inert = true;
          }
        }
        field?.setAttribute("contenteditable", "false");
        let label = row.querySelector(":scope > .lock-label");
        if (!label) {
          label = el("span", { class: "lock-label" });
          row.append(label);
        }
        label.textContent = this.holderName(holder);
        let shield = row.querySelector(":scope > .lock-shield");
        if (!shield) {
          shield = el("span", { class: "lock-shield" });
          shield.addEventListener("mousedown", (e) => e.preventDefault());
          shield.addEventListener("click", (e) => {
            e.preventDefault();
            const current = this.remoteLocks.get(node.dataset.block);
            if (!current || Date.now() - (this.lastLockToast || 0) < 1500) return;
            this.lastLockToast = Date.now();
            toast(`${this.holderName(current)} está editando esta sección`, "error");
          });
          row.append(shield);
        }
      } else {
        const wasLocked = node.classList.contains("is-locked");
        if (wasLocked) {
          node.classList.remove("is-locked");
          row?.querySelector(":scope > .lock-label")?.remove();
          row?.querySelector(":scope > .lock-shield")?.remove();
          for (const part of row?.querySelectorAll(":scope > .block-handle, :scope > .block-content") || []) part.inert = false;
          for (const inner of row?.querySelectorAll(".code-text, .code-lang") || []) inner.inert = false;
          if (field && this.editable) {
            const code = field.tagName === "PRE";
            field.setAttribute("contenteditable", code ? (supportsPlaintextOnly() ? "plaintext-only" : "true") : "true");
          }
        }
        if (node.dataset.block === mine && myColor) {
          node.classList.add("is-mine");
          node.style.setProperty("--lock-color", myColor);
        } else {
          node.classList.remove("is-mine");
          if (wasLocked || node.style.getPropertyValue("--lock-color")) node.style.removeProperty("--lock-color");
        }
      }
    }
  }

  // No se tocan bloques que el usuario local está editando o tiene sin guardar.
  isBusy(id) {
    if (id === this.activeId || this.saveTimers.has(id)) return true;
    const row = this.container.querySelector(`[data-block="${id}"] > .block-row`);
    return !!row && row.contains(document.activeElement);
  }

  applyRemoteBlock(raw, { force = false } = {}) {
    if (!raw?.id) return;
    const block = pickBlock(raw);
    if (!force && this.isBusy(block.id)) {
      this.pendingRemote.set(block.id, block);
      return;
    }
    const existing = this.find(block.id);
    if (existing && sameBlock(existing, block)) return;
    if (existing) Object.assign(existing, block);
    else this.blocks.push(block);
    this.sortBlocks();
    this.reconcile(new Set([block.id]));
    const pageId = block.type === "child_page" ? block.props?.page_id : null;
    if (pageId && !this.getPages()[pageId]) {
      Promise.resolve(this.onPagesChanged?.()).then(() => this.reconcile(new Set([block.id])));
    }
  }

  applyRemoteDelete(id, archivedPages = []) {
    if (archivedPages?.length) Promise.resolve(this.onPagesChanged?.()).catch(() => {});
    if (!this.find(id)) return;
    const ids = this.subtreeIds(id);
    for (const blockId of ids) {
      clearTimeout(this.saveTimers.get(blockId));
      this.saveTimers.delete(blockId);
      clearTimeout(this.highlightTimers.get(blockId));
      this.highlightTimers.delete(blockId);
      this.codeHistory.delete(blockId);
      this.pendingRemote.delete(blockId);
    }
    if (ids.has(this.activeId)) this.activeId = null;
    this.blocks = this.blocks.filter((b) => !ids.has(b.id));
    this.reconcile();
  }

  applyPending(id) {
    const block = this.pendingRemote.get(id);
    if (!block) return;
    this.pendingRemote.delete(id);
    this.applyRemoteBlock(block);
  }

  // Resincroniza con el estado del servidor (tras reconectar el WebSocket).
  syncFrom(blocks) {
    const incoming = new Map(blocks.map((raw) => [raw.id, pickBlock(raw)]));
    const dirty = new Set();
    this.blocks = this.blocks.filter((block) => incoming.has(block.id) || this.isBusy(block.id));
    for (const block of incoming.values()) {
      if (this.isBusy(block.id)) {
        if (!sameBlock(this.find(block.id) || {}, block)) this.pendingRemote.set(block.id, block);
        continue;
      }
      const existing = this.find(block.id);
      if (!existing) {
        this.blocks.push(block);
        dirty.add(block.id);
      } else if (!sameBlock(existing, block)) {
        Object.assign(existing, block);
        dirty.add(block.id);
      }
    }
    this.sortBlocks();
    this.reconcile(dirty);
  }

  // Actualiza el DOM sin reconstruirlo entero: reutiliza los nodos existentes por id para no
  // mover ni destruir el campo enfocado (y así conservar el texto y el caret del usuario).
  reconcile(dirty = new Set()) {
    const root = this.container.querySelector(":scope > .block-list");
    if (!root) {
      this.render();
      return;
    }
    this.syncList(root, null, dirty);
    this.applyLockState();
  }

  syncList(list, parentId, dirty) {
    const blocks = this.siblings(parentId);
    let number = 0;
    blocks.forEach((block, index) => {
      number = block.type === "numbered_list" ? number + 1 : 0;
      let node = this.container.querySelector(`[data-block="${block.id}"]`);
      if (!node) {
        node = this.renderBlock(block, number);
      } else {
        if (dirty.has(block.id) && !this.isBusy(block.id)) this.refreshRow(node, block, number);
        else {
          const marker = node.querySelector(":scope > .block-row .marker.num");
          if (marker) marker.textContent = `${number}.`;
        }
        this.syncChildren(node, block, dirty);
      }
      const current = list.children[index];
      if (current !== node) list.insertBefore(node, current || null);
    });
    while (list.children.length > blocks.length) list.lastElementChild.remove();
  }

  syncChildren(node, block, dirty) {
    const showChildren = block.type !== "toggle" || block.props?.open === true;
    let childList = node.querySelector(":scope > .block-children");
    const hasChildren = this.siblings(block.id).length > 0;
    if (showChildren && hasChildren) {
      if (!childList) {
        childList = el("div", { class: "block-children" });
        node.append(childList);
      }
      this.syncList(childList, block.id, dirty);
    } else {
      childList?.remove();
    }
    // Alternar abierto y sin hijos: placeholder clicable «Vacío…» (fuera de .block-children).
    const empty = node.querySelector(":scope > .toggle-empty");
    if (block.type === "toggle" && showChildren && !hasChildren) {
      if (!empty) node.append(this.renderToggleEmpty(block));
    } else {
      empty?.remove();
    }
  }

  renderToggleEmpty(block) {
    if (!this.editable) return el("div", { class: "toggle-empty readonly" }, "Vacío");
    const node = el(
      "div",
      {
        class: "toggle-empty",
        role: "button",
        tabindex: "0",
        title: "Añadir un bloque dentro",
        onclick: () => this.addToggleChild(block),
        onkeydown: (event) => {
          if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            this.addToggleChild(block);
          }
        },
      },
      "Vacío. Haz clic para añadir un bloque dentro",
    );
    return node;
  }

  // Crea un párrafo hijo (primero por defecto) dentro de un alternar y le da el foco.
  async addToggleChild(block, { content = "", afterId = null } = {}) {
    await this.run(async () => {
      if (block.props?.open !== true) await this.setToggleOpen(block, true);
      const created = await this.createBlock({ content, parentId: block.id, afterId });
      this.focusRequest = { id: created.id, caret: "start" };
      this.render();
    });
  }

  // Guarda open en props sin re-renderizar (quien llama se encarga de renderizar).
  async setToggleOpen(block, open) {
    const updated = await api(`/blocks/${block.id}`, { method: "PATCH", body: { props: { ...(block.props || {}), open } } });
    block.props = updated.props;
  }

  refreshRow(node, block, number) {
    const row = el("div", { class: "block-row" });
    if (this.editable) row.append(this.renderHandle(block, node));
    row.append(this.renderContent(block, number));
    node.querySelector(":scope > .block-row")?.replaceWith(row);
    // applyLockState vuelve a marcarlo si sigue bloqueado (la bandera y el escudo viven en la fila).
    node.style.removeProperty("--lock-color");
    node.className = blockClass(block);
  }

  renderList(parentId) {
    const list = el("div", { class: parentId ? "block-children" : "block-list" });
    let number = 0;
    for (const block of this.siblings(parentId)) {
      number = block.type === "numbered_list" ? number + 1 : 0;
      list.append(this.renderBlock(block, number));
    }
    return list;
  }

  renderBlock(block, number) {
    const node = el("div", { class: blockClass(block), "data-block": block.id });
    const row = el("div", { class: "block-row" });
    if (this.editable) row.append(this.renderHandle(block, node));
    row.append(this.renderContent(block, number));
    node.append(row);
    if (this.editable) this.bindDropTarget(node, block);
    const showChildren = block.type !== "toggle" || block.props?.open === true;
    if (showChildren && this.siblings(block.id).length) node.append(this.renderList(block.id));
    else if (block.type === "toggle" && showChildren) node.append(this.renderToggleEmpty(block));
    return node;
  }

  renderHandle(block, node) {
    const handle = el("button", { class: "block-handle", title: "Arrastra para mover · clic para opciones", draggable: "true" }, "⋮⋮");
    handle.addEventListener("click", (event) => this.openBlockMenu(event, block));
    handle.addEventListener("dragstart", (event) => {
      this.dragId = block.id;
      event.dataTransfer.effectAllowed = "move";
      event.dataTransfer.setData("text/plain", block.id);
      event.dataTransfer.setDragImage(node, 20, 12);
      node.classList.add("dragging");
    });
    handle.addEventListener("dragend", () => {
      this.dragId = null;
      node.classList.remove("dragging");
      this.clearDropMarks();
    });
    return handle;
  }

  bindDropTarget(node, block) {
    node.addEventListener("dragover", (event) => {
      if (!this.dragId || this.isInSubtree(this.dragId, block.id)) return;
      event.preventDefault();
      event.stopPropagation();
      this.clearDropMarks();
      const rect = node.getBoundingClientRect();
      if (block.type === "toggle") {
        // Alternar: sobre su fila (mitad inferior, o hacia la derecha si está cerrado) o sobre el
        // placeholder «Vacío» se suelta DENTRO; la zona se resalta con .drop-inside.
        const row = node.querySelector(":scope > .block-row");
        const rowRect = row.getBoundingClientRect();
        const overEmpty = !!event.target.closest?.(".toggle-empty");
        const overRow = event.clientY >= rowRect.top && event.clientY <= rowRect.bottom;
        const open = block.props?.open === true;
        const lower = event.clientY >= rowRect.top + rowRect.height / 2;
        if (overEmpty || (overRow && lower && (open || event.clientX > rowRect.left + 60))) {
          node.classList.add("drop-inside");
          this.dropState = { target: block, inside: true };
          return;
        }
      }
      const before = event.clientY < rect.top + rect.height / 2;
      node.classList.add(before ? "drop-before" : "drop-after");
      this.dropState = { target: block, before };
    });
    node.addEventListener("drop", (event) => {
      event.preventDefault();
      event.stopPropagation();
      const state = this.dropState;
      const id = this.dragId;
      this.clearDropMarks();
      this.dropState = null;
      if (!id || !state) return;
      if (state.inside) this.moveInto(id, state.target);
      else this.moveBlock(id, state.target, state.before);
    });
  }

  clearDropMarks() {
    this.container.querySelectorAll(".drop-before, .drop-after, .drop-inside").forEach((node) => {
      node.classList.remove("drop-before", "drop-after", "drop-inside");
    });
  }

  // Suelta un bloque dentro de un alternar: primero si está abierto, último si está cerrado.
  async moveInto(id, parent) {
    if (id === parent.id || this.isInSubtree(id, parent.id)) return;
    const children = this.siblings(parent.id).filter((b) => b.id !== id);
    const first = parent.props?.open === true || !children.length;
    await this.applyMove(id, parent.id, first ? null : children[children.length - 1].id, "end");
  }

  renderContent(block, number) {
    switch (block.type) {
      case "divider":
        return el("div", { class: "block-content" }, el("hr", { class: "divider" }));
      case "image":
        return this.renderImage(block);
      case "file":
        return this.renderFile(block);
      case "bookmark":
        return this.renderBookmark(block);
      case "child_page":
        return this.renderChildPage(block);
      case "code":
        return this.renderCode(block);
      case "toggle":
        return this.renderToggle(block);
      case "callout":
        return this.renderCallout(block);
      default:
        return this.renderText(block, number);
    }
  }

  renderText(block, number) {
    const field = this.editableField(block, `text-${block.type.replace(/_/g, "-")}`, PLACEHOLDERS[block.type]);
    let marker = null;
    if (block.type === "bulleted_list") {
      marker = el("span", { class: "marker" }, "•");
    } else if (block.type === "numbered_list") {
      marker = el("span", { class: "marker num" }, `${number}.`);
    } else if (block.type === "to_do") {
      marker = el("input", {
        class: "todo-check",
        type: "checkbox",
        checked: !!block.props?.checked,
        disabled: this.editable ? null : true,
        onchange: (event) => this.patchProps(block, { checked: event.target.checked }),
      });
    }
    return el("div", { class: "block-content with-marker" }, marker, field);
  }

  renderToggle(block) {
    const open = block.props?.open === true;
    const arrow = el(
      "button",
      {
        class: `toggle-arrow${open ? " open" : ""}`,
        title: open ? "Contraer" : "Expandir",
        onclick: () => this.editable && this.patchProps(block, { open: !open }),
      },
      "▸",
    );
    const field = this.editableField(block, "text-toggle", PLACEHOLDERS.toggle);
    return el("div", { class: "block-content with-marker" }, arrow, field);
  }

  renderCallout(block) {
    const icon = el(
      "button",
      {
        class: "callout-icon",
        title: "Cambiar icono",
        disabled: this.editable ? null : true,
        onclick: () => this.pickCalloutIcon(block),
      },
      block.props?.icon || "💡",
    );
    const field = this.editableField(block, "text-callout", PLACEHOLDERS.callout);
    return el("div", { class: "block-content callout" }, icon, field);
  }

  async pickCalloutIcon(block) {
    const icon = await promptDialog("Icono del aviso (un emoji)", block.props?.icon || "💡");
    if (icon) await this.patchProps(block, { icon: [...icon].slice(0, 2).join("") });
  }

  renderCode(block) {
    const language = block.props?.language || "plaintext";
    const select = el(
      "select",
      {
        class: "code-lang",
        disabled: this.editable ? null : true,
        onchange: async (event) => {
          const language = event.target.value;
          if (this.saveTimers.has(block.id)) await this.saveNow(block.id);
          this.patchProps(block, { language });
        },
      },
      ...CODE_LANGUAGES.map((lang) => el("option", { value: lang, selected: lang === language }, lang)),
    );
    const pre = el(
      "pre",
      {
        class: "code-text",
        contenteditable: this.editable ? (supportsPlaintextOnly() ? "plaintext-only" : "true") : "false",
        "data-editable": block.id,
        spellcheck: "false",
      },
    );
    const text = block.content || "";
    paintCode(pre, text, language);
    const history = this.codeHistory.get(block.id);
    if (!history || history.stack[history.index].text !== text) {
      this.codeHistory.set(block.id, { stack: [{ text, start: text.length, end: text.length }], index: 0 });
    }
    const label = el("span", { class: "code-copy-label" }, "Copiar");
    const icon = el("span", { class: "code-copy-icon", "aria-hidden": "true" }, "📋");
    let resetTimer = null;
    const copy = el(
      "button",
      {
        type: "button",
        class: "code-copy",
        title: "Copiar código",
        "aria-label": "Copiar código",
        // Sin enfocar el botón ni mover la selección/foco del editor ni pedir el bloqueo.
        onmousedown: (event) => event.preventDefault(),
        onclick: async (event) => {
          event.preventDefault();
          event.stopPropagation();
          const ok = await copyToClipboard(codeText(pre).replace(/\n$/, ""));
          clearTimeout(resetTimer);
          if (!ok) {
            toast("No se pudo copiar el código", "error");
            return;
          }
          copy.classList.add("copied");
          icon.textContent = "✓";
          label.textContent = "Copiado";
          resetTimer = setTimeout(() => {
            copy.classList.remove("copied");
            icon.textContent = "📋";
            label.textContent = "Copiar";
          }, 1500);
        },
      },
      icon,
      label,
    );
    const tools = el("div", { class: "code-tools" }, copy, select);
    return el("div", { class: "block-content code-wrap" }, tools, pre);
  }

  scheduleHighlight(block, field) {
    clearTimeout(this.highlightTimers.get(block.id));
    this.highlightTimers.set(block.id, setTimeout(() => this.highlightNow(block.id, field), CODE_HIGHLIGHT_DELAY));
  }

  highlightNow(id, field, { record = true } = {}) {
    clearTimeout(this.highlightTimers.get(id));
    this.highlightTimers.delete(id);
    const block = this.find(id);
    if (!block || block.type !== "code" || !field.isConnected) return;
    if (this.composing) {
      this.scheduleHighlight(block, field);
      return;
    }
    const text = this.readContent(field, block);
    const selection = document.activeElement === field ? codeSelection(field) : null;
    const { scrollTop, scrollLeft } = field;
    paintCode(field, text, block.props?.language || "plaintext");
    if (selection) setCodeSelection(field, selection.start, selection.end);
    field.scrollTop = scrollTop;
    field.scrollLeft = scrollLeft;
    if (record) this.recordCode(id, text, selection);
  }

  recordCode(id, text, selection) {
    const history = this.codeHistory.get(id);
    if (!history || history.stack[history.index].text === text) return;
    history.stack.splice(history.index + 1);
    history.stack.push({ text, start: selection?.start ?? text.length, end: selection?.end ?? text.length });
    if (history.stack.length > CODE_HISTORY_LIMIT) history.stack.shift();
    history.index = history.stack.length - 1;
  }

  // Deshacer/rehacer propios: reescribir el DOM del resaltado invalida la pila nativa del navegador.
  stepCodeHistory(block, field, direction) {
    if (this.highlightTimers.has(block.id)) this.highlightNow(block.id, field);
    const history = this.codeHistory.get(block.id);
    if (!history) return;
    const index = history.index + direction;
    if (index < 0 || index >= history.stack.length) return;
    history.index = index;
    const { text, start, end } = history.stack[index];
    paintCode(field, text, block.props?.language || "plaintext");
    setCodeSelection(field, start, end);
    block.content = text;
    this.scheduleSave(block.id);
  }

  renderImage(block) {
    const url = block.props?.url;
    if (!url) {
      return this.mediaPlaceholder(block, { icon: "🖼️", label: "Imagen", accept: "image/*", uploadLabel: "Subir imagen", extra: { caption: "" } });
    }
    return el(
      "div",
      { class: "block-content media" },
      el("img", { class: "media-img", src: url, alt: block.props?.caption || "", loading: "lazy" }),
      el("input", {
        class: "caption",
        placeholder: "Escribe un pie de foto",
        value: block.props?.caption || "",
        disabled: this.editable ? null : true,
        onchange: (event) => this.patchProps(block, { caption: event.target.value }),
      }),
    );
  }

  renderFile(block) {
    const url = block.props?.url;
    if (!url) {
      return this.mediaPlaceholder(block, { icon: "📎", label: "Archivo", accept: "*/*", uploadLabel: "Subir archivo" });
    }
    return el(
      "div",
      { class: "block-content" },
      el("a", { class: "file-card", href: url, target: "_blank", rel: "noopener noreferrer" }, "📎 ", el("span", {}, block.props?.name || url)),
    );
  }

  renderBookmark(block) {
    const url = block.props?.url;
    if (!url) return this.mediaPlaceholder(block, { icon: "🔗", label: "Marcador web" });
    return el(
      "div",
      { class: "block-content" },
      el(
        "a",
        { class: "bookmark-card", href: url, target: "_blank", rel: "noopener noreferrer" },
        el("span", { class: "bookmark-icon" }, "🔗"),
        el("span", { class: "bookmark-url" }, url),
      ),
    );
  }

  renderChildPage(block) {
    const id = block.props?.page_id;
    const page = id ? this.getPages()[id] : null;
    if (!page) {
      // Botón enfocable sin navegación para poder quitar el bloque con Supr/Retroceso.
      return el(
        "div",
        { class: "block-content" },
        el("button", { class: "child-page missing", title: this.editable ? "Supr o Retroceso para quitar el bloque" : null }, el("span", { class: "muted" }, "📄 Página no disponible")),
      );
    }
    const isDatabase = page.kind === "database";
    return el(
      "div",
      { class: "block-content" },
      el(
        "button",
        {
          class: "child-page",
          title: this.editable ? "Abrir · Supr o Retroceso para enviarla a la papelera" : "Abrir",
          onclick: () => this.onNavigate(id),
        },
        el("span", { class: "child-icon" }, page.icon || (isDatabase ? "🗃️" : "📄")),
        el("span", { class: "child-title" }, page.title || "Sin título"),
        isDatabase ? el("span", { class: "child-kind" }, "Base de datos") : null,
      ),
    );
  }

  mediaPlaceholder(block, { icon, label, accept, uploadLabel, extra = {} }) {
    if (!this.editable) {
      return el("div", { class: "block-content media-placeholder" }, `${icon} ${label} vacío`);
    }
    const children = [el("div", { class: "media-title" }, `${icon} ${label}`)];
    if (accept) {
      children.push(
        el("button", { class: "btn small", onclick: () => this.pickFile(accept, (file) => this.attachFile(block, file, extra)) }, uploadLabel),
      );
    }
    const input = el("input", { class: "input link-input", placeholder: "…o pega un enlace y pulsa Enter" });
    input.addEventListener("keydown", (event) => {
      if (event.key !== "Enter") return;
      const url = normalizeUrl(input.value);
      if (url) this.patchProps(block, { ...extra, url });
    });
    children.push(input);
    return el("div", { class: "block-content media-placeholder" }, ...children);
  }

  editableField(block, className, placeholder = "") {
    const field = el("div", {
      class: `editable ${className}`,
      contenteditable: this.editable ? "true" : "false",
      "data-editable": block.id,
      "data-placeholder": placeholder,
      spellcheck: "true",
    });
    field.innerHTML = block.content || "";
    this.decorateMentions(field);
    return field;
  }

  // Al pintar, cada mención muestra el título/icono actuales de su página (state.pagesById) sin
  // reescribir el HTML guardado; si no existe, está archivada o no es accesible: «no disponible».
  decorateMentions(root) {
    const pages = this.getPages?.() || {};
    for (const anchor of root.querySelectorAll("a.mention")) {
      const id = (anchor.getAttribute("data-page-id") || "").toLowerCase();
      const valid = UUID_RE.test(id);
      if (!this.decoratedMentions.has(anchor)) {
        if (valid && !anchor.classList.contains("is-missing")) this.mentionTexts.set(id, anchor.textContent);
        this.decoratedMentions.add(anchor);
      }
      if (anchor.getAttribute("contenteditable") !== "false") anchor.setAttribute("contenteditable", "false");
      anchor.removeAttribute("target");
      anchor.removeAttribute("rel");
      const page = valid ? pages[id] : null;
      const label = page ? mentionLabel(page) : MENTION_MISSING;
      if (anchor.textContent !== label) anchor.textContent = label;
      anchor.classList.toggle("is-missing", !page);
      anchor.title = page ? `Ir a «${page.title || "Sin título"}»` : "La página no existe, está en la papelera o no tienes acceso";
    }
  }

  // Tras renombrar páginas o recargar la lista: actualiza las menciones ya pintadas.
  refreshMentions() {
    for (const field of this.container.querySelectorAll("[data-editable]")) {
      if (field.querySelector("a.mention")) this.decorateMentions(field);
    }
  }

  // HTML a guardar: menciones normalizadas (sin atributos de presentación) y con el texto
  // «icono título» actual; las no disponibles conservan el texto que tenían guardado.
  serializeField(field) {
    if (!field.querySelector("a.mention")) return field.innerHTML;
    const pages = this.getPages?.() || {};
    const clone = field.cloneNode(true);
    for (const anchor of clone.querySelectorAll("a.mention")) {
      const id = (anchor.getAttribute("data-page-id") || "").toLowerCase();
      if (!UUID_RE.test(id)) {
        anchor.replaceWith(document.createTextNode(anchor.textContent));
        continue;
      }
      const page = pages[id];
      const missing = anchor.classList.contains("is-missing");
      const text = page ? mentionLabel(page) : missing ? this.mentionTexts.get(id) || "📄 Página" : anchor.textContent;
      const clean = document.createElement("a");
      clean.className = "mention";
      clean.setAttribute("data-page-id", id);
      clean.setAttribute("href", `#/p/${id}`);
      clean.textContent = text;
      anchor.replaceWith(clean);
    }
    return clone.innerHTML;
  }

  onMentionClick(event) {
    const anchor = event.target.closest?.("a.mention");
    if (!anchor || !this.container.contains(anchor)) return;
    event.preventDefault();
    const id = (anchor.getAttribute("data-page-id") || "").toLowerCase();
    if (!UUID_RE.test(id) || !this.getPages()[id]) {
      toast(MENTION_MISSING, "error");
      return;
    }
    if (event.ctrlKey || event.metaKey) {
      // Ruta limpia (el href guardado sigue siendo «#/p/<uuid>», que el sanitizador exige).
      openInNewTab(pagePath(this.getPages()[id]));
      return;
    }
    this.onNavigate(id);
  }

  pickFile(accept, onFile) {
    const input = el("input", { type: "file", accept });
    input.addEventListener("change", () => {
      const file = input.files?.[0];
      if (file) onFile(file);
    });
    input.click();
  }

  async attachFile(block, file, extra = {}) {
    await this.run(async () => {
      const uploaded = await uploadFile(file);
      await this.patchProps(block, { ...extra, url: uploaded.url, name: uploaded.name });
    });
  }

  readContent(field, block) {
    if (block.type === "code") return codeText(field).replace(/\n$/, "");
    const html = this.serializeField(field);
    return html === "<br>" ? "" : html;
  }

  scheduleSave(id) {
    clearTimeout(this.saveTimers.get(id));
    this.saveTimers.set(id, setTimeout(() => this.saveNow(id), 450));
  }

  async saveNow(id) {
    clearTimeout(this.saveTimers.get(id));
    this.saveTimers.delete(id);
    const block = this.find(id);
    if (!block) return;
    this.mutationSeq += 1;
    try {
      await api(`/blocks/${id}`, { method: "PATCH", body: { content: block.content } });
    } catch (err) {
      if (err.status !== 404) toast(err.message, "error");
    }
  }

  async run(task) {
    this.mutationSeq += 1;
    try {
      return await task();
    } catch (err) {
      toast(err.message || "Ocurrió un error", "error");
      return undefined;
    }
  }

  async createBlock({ type = "paragraph", content = "", props = {}, parentId = null, afterId = null }) {
    const block = await api(`/pages/${this.pageId}/blocks`, {
      method: "POST",
      body: { type, content, props, parent_block_id: parentId, after_id: afterId },
    });
    this.blocks.push(block);
    this.sortBlocks();
    return block;
  }

  async appendParagraph() {
    const top = this.siblings(null);
    const last = top[top.length - 1];
    const lastField = last && this.fieldFor(last.id);
    if (last && last.type === "paragraph" && lastField && !fieldText(lastField)) {
      this.focusBlock(last.id, "start");
      return;
    }
    await this.run(async () => {
      const created = await this.createBlock({ afterId: last?.id ?? null });
      this.focusRequest = { id: created.id, caret: "start" };
      this.render();
    });
  }

  async patchProps(block, changes) {
    await this.run(async () => {
      const props = { ...(block.props || {}), ...changes };
      const updated = await api(`/blocks/${block.id}`, { method: "PATCH", body: { props } });
      block.props = updated.props;
      this.render();
    });
  }

  async convertBlock(block, type, caret = "end", content) {
    let next = content ?? block.content ?? "";
    if (content === undefined) {
      if (type === "code" && block.type !== "code") next = htmlToText(next);
      else if (block.type === "code" && type !== "code") next = escapeHtml(next).replace(/\n/g, "<br>");
    }
    if (!TEXT_TYPES.has(type) && type !== "code") next = "";
    const props = { ...(DEFAULT_PROPS[type] || {}) };
    // El color de bloque se conserva al convertir entre tipos de texto.
    if (TEXT_TYPES.has(type)) {
      for (const key of ["color", "bg"]) if (COLOR_NAMES.has(block.props?.[key])) props[key] = block.props[key];
    }
    await this.run(async () => {
      const updated = await api(`/blocks/${block.id}`, { method: "PATCH", body: { type, content: next, props } });
      block.type = updated.type;
      block.props = updated.props;
      block.content = next;
      this.focusRequest = { id: block.id, caret };
      this.render();
    });
  }

  async applyType(block, type, content) {
    if (type === "divider") {
      await this.convertBlock(block, "divider", "end", "");
      await this.run(async () => {
        const created = await this.createBlock({ parentId: block.parent_block_id ?? null, afterId: block.id });
        this.focusRequest = { id: created.id, caret: "start" };
        this.render();
      });
      return;
    }
    return this.convertBlock(block, type, "end", content);
  }

  async insertChildPage(block, kind) {
    await this.run(async () => {
      const page = await api(`/workspaces/${this.workspaceId}/pages`, {
        method: "POST",
        body: { kind, parent_id: this.pageId, title: "" },
      });
      // Título vacío: «Sin título» es solo el placeholder, no texto real que haya que borrar.
      const props = { page_id: page.id, title: page.title || "", icon: page.icon, kind };
      const updated = await api(`/blocks/${block.id}`, { method: "PATCH", body: { type: "child_page", content: "", props } });
      block.type = updated.type;
      block.props = updated.props;
      block.content = "";
      await this.onPagesChanged();
      this.render();
    });
  }

  async applyMove(id, parentId, afterId, caret = "end") {
    await this.run(async () => {
      // Al meter un bloque en un alternar cerrado se abre, para que no «desaparezca».
      const parent = parentId ? this.find(parentId) : null;
      if (parent?.type === "toggle" && parent.props?.open !== true) {
        try {
          await this.setToggleOpen(parent, true);
        } catch {
          // Alternar bloqueado por otra persona: el movimiento sigue y queda cerrado.
        }
      }
      const moved = await api(`/blocks/${id}/move`, {
        method: "POST",
        body: { parent_block_id: parentId, after_id: afterId },
      });
      const block = this.find(id);
      if (block) Object.assign(block, { parent_block_id: moved.parent_block_id, position: moved.position });
      this.sortBlocks();
      this.focusRequest = { id, caret };
      this.render();
    });
  }

  async moveBlock(id, target, before) {
    if (id === target.id || this.isInSubtree(id, target.id)) return;
    const parentId = target.parent_block_id ?? null;
    const siblings = this.siblings(parentId).filter((b) => b.id !== id);
    const index = siblings.findIndex((b) => b.id === target.id);
    if (index < 0) return;
    const afterId = before ? (index > 0 ? siblings[index - 1].id : null) : siblings[index].id;
    await this.applyMove(id, parentId, afterId, "end");
  }

  async move(block, step) {
    const parentId = block.parent_block_id ?? null;
    const siblings = this.siblings(parentId);
    const index = siblings.findIndex((b) => b.id === block.id);
    if (step < 0) {
      if (index <= 0) return;
      const afterId = index >= 2 ? siblings[index - 2].id : null;
      return this.applyMove(block.id, parentId, afterId);
    }
    if (index >= siblings.length - 1) return;
    return this.applyMove(block.id, parentId, siblings[index + 1].id);
  }

  async indent(block) {
    const siblings = this.siblings(block.parent_block_id ?? null);
    const index = siblings.findIndex((b) => b.id === block.id);
    if (index <= 0) return;
    const parent = siblings[index - 1];
    const children = this.siblings(parent.id);
    const afterId = children.length ? children[children.length - 1].id : null;
    await this.applyMove(block.id, parent.id, afterId, this.caretFor(block.id));
  }

  async outdent(block) {
    if (!block.parent_block_id) return;
    const parent = this.find(block.parent_block_id);
    if (!parent) return;
    await this.applyMove(block.id, parent.parent_block_id ?? null, parent.id, this.caretFor(block.id));
  }

  async duplicate(block) {
    await this.run(async () => {
      const created = await this.createBlock({
        type: block.type,
        content: block.content,
        props: block.props,
        parentId: block.parent_block_id ?? null,
        afterId: block.id,
      });
      this.focusRequest = { id: created.id, caret: "end" };
      this.render();
    });
  }

  async deleteBlock(block) {
    await this.run(async () => {
      const previous = this.adjacentField(block.id, -1);
      const ids = this.subtreeIds(block.id);
      const result = await api(`/blocks/${block.id}`, { method: "DELETE" });
      for (const id of ids) {
        clearTimeout(this.saveTimers.get(id));
        this.saveTimers.delete(id);
        clearTimeout(this.highlightTimers.get(id));
        this.highlightTimers.delete(id);
        this.codeHistory.delete(id);
      }
      this.blocks = this.blocks.filter((b) => !ids.has(b.id));
      this.focusRequest = previous ? { id: previous.id, caret: "end" } : null;
      this.render();
      // La subpágina/base de datos del bloque va a la papelera: se refresca la barra lateral.
      if (result?.archived_pages?.length) {
        toast("Se envió a la papelera (puedes restaurarla desde «Papelera»)");
        await this.onPagesChanged?.();
      }
    });
  }

  async splitBlock(block, field) {
    const sel = window.getSelection();
    if (!sel.rangeCount) return;
    if (!fieldText(field).trim() && block.type !== "paragraph") {
      return this.convertBlock(block, "paragraph", "start");
    }
    // Enter en el último hijo vacío de un alternar lo saca del alternar (como en Notion).
    if (!fieldText(field).trim() && block.parent_block_id && this.find(block.parent_block_id)?.type === "toggle") {
      const kids = this.siblings(block.parent_block_id);
      if (kids[kids.length - 1]?.id === block.id) return this.outdent(block);
    }
    const range = sel.getRangeAt(0);
    const tail = document.createRange();
    tail.selectNodeContents(field);
    tail.setStart(range.endContainer, range.endOffset);
    const holder = document.createElement("div");
    holder.append(tail.extractContents());
    const tailHtml = this.serializeField(holder);
    const rest = tailHtml === "<br>" ? "" : tailHtml;
    block.content = this.readContent(field, block);
    const type = CONTINUE_TYPES.has(block.type) ? block.type : "paragraph";
    const props = type === "to_do" ? { checked: false } : {};
    // Alternar abierto: Enter crea el primer hijo (el resto del texto pasa a él), no un hermano.
    const intoToggle = block.type === "toggle" && block.props?.open === true;
    await this.run(async () => {
      await this.saveNow(block.id);
      const created = await this.createBlock({
        type,
        content: rest,
        props,
        parentId: intoToggle ? block.id : block.parent_block_id ?? null,
        afterId: intoToggle ? null : block.id,
      });
      this.focusRequest = { id: created.id, caret: "start" };
      this.render();
    });
  }

  // Bloque de subpágina/base de datos seleccionado (botón enfocado): Supr/Retroceso lo elimina
  // (y su página va a la papelera); flechas arriba/abajo salen al bloque de texto vecino.
  onChildPageKey(event) {
    const button = event.target.closest?.(".child-page");
    const node = button?.closest(".block[data-block]");
    const block = node && this.find(node.dataset.block);
    if (!block || event.ctrlKey || event.metaKey || event.altKey) return false;
    if (event.key === "Backspace" || event.key === "Delete") {
      event.preventDefault();
      if (!this.remoteLocks.has(block.id)) this.deleteBlock(block);
      return true;
    }
    if (event.key === "ArrowUp" || event.key === "ArrowDown") {
      const target = this.adjacentField(block.id, event.key === "ArrowUp" ? -1 : 1);
      if (target) {
        event.preventDefault();
        this.focusBlock(target.id, event.key === "ArrowUp" ? "end" : "start");
      }
      return true;
    }
    return false;
  }

  childPageButton(id) {
    return this.container.querySelector(`[data-block="${id}"] > .block-row .child-page`);
  }

  async mergeWithPrevious(block, field) {
    const order = this.flatOrder();
    const index = order.findIndex((b) => b.id === block.id);
    // Se ignoran los bloques ocultos dentro de un alternar cerrado.
    let at = index - 1;
    while (at >= 0 && this.isHidden(order[at])) at -= 1;
    const prev = order[at];
    if (prev?.type === "child_page") {
      // Como en Notion: Retroceso al inicio selecciona el bloque de página anterior; otro lo borra.
      this.childPageButton(prev.id)?.focus();
      return;
    }
    const prevField = prev && this.fieldFor(prev.id);
    if (!prev || !prevField || !TEXT_TYPES.has(prev.type) || this.siblings(block.id).length) return;
    const joinAt = fieldText(prevField).length;
    block.content = this.readContent(field, block);
    prev.content = this.readContent(prevField, prev);
    await this.run(async () => {
      const merged = prev.content + block.content;
      await api(`/blocks/${prev.id}`, { method: "PATCH", body: { content: merged } });
      await api(`/blocks/${block.id}`, { method: "DELETE" });
      clearTimeout(this.saveTimers.get(block.id));
      this.saveTimers.delete(block.id);
      prev.content = merged;
      this.blocks = this.blocks.filter((b) => b.id !== block.id);
      this.focusRequest = { id: prev.id, caret: joinAt };
      this.render();
    });
  }

  onKeydown(event) {
    if (this.onChildPageKey(event)) return;
    const field = event.target.closest?.("[data-editable]");
    if (!field) return;
    if (this.mention && this.handleMentionKey(event)) return;
    if (this.slash && this.handleSlashKey(event)) return;
    const block = this.find(field.dataset.editable);
    if (!block) return;
    const key = event.key;
    const mod = event.ctrlKey || event.metaKey;

    // Una mención es atómica: Retroceso justo detrás (o Supr justo delante) la borra entera.
    if ((key === "Backspace" || key === "Delete") && !mod && !event.altKey && TEXT_TYPES.has(block.type)) {
      const mention = this.adjacentMention(field, key === "Backspace");
      if (mention) {
        event.preventDefault();
        this.removeMention(field, block, mention);
        return;
      }
    }

    if (mod && !event.shiftKey && key.toLowerCase() === "e") {
      event.preventDefault();
      this.inlineCode();
      return;
    }
    if (mod && event.shiftKey && key.toLowerCase() === "s") {
      event.preventDefault();
      document.execCommand("strikeThrough");
      this.afterFormat();
      return;
    }
    if (block.type === "code") {
      if (key === "Tab") {
        event.preventDefault();
        document.execCommand("insertText", false, "    ");
      } else if (mod && !event.altKey && (key.toLowerCase() === "z" || key.toLowerCase() === "y")) {
        event.preventDefault();
        const redo = key.toLowerCase() === "y" || event.shiftKey;
        this.stepCodeHistory(block, field, redo ? 1 : -1);
      } else if (key === "Delete" && !mod) {
        // No permitir borrar el "\n" centinela del final.
        const sel = codeSelection(field);
        if (sel && sel.start === sel.end && sel.end >= codeText(field).length - 1) event.preventDefault();
      } else if (key === "Backspace" && !mod && !this.readContent(field, block)) {
        event.preventDefault();
        this.convertBlock(block, "paragraph", "start");
      } else if ((key === "ArrowUp" || key === "ArrowDown") && !mod && !event.shiftKey && !event.altKey) {
        const sel = codeSelection(field);
        const text = this.readContent(field, block);
        const up = key === "ArrowUp";
        const edge = up ? !text.slice(0, sel?.start).includes("\n") : !text.slice(sel?.end).includes("\n");
        const target = sel && sel.start === sel.end && edge ? this.adjacentField(block.id, up ? -1 : 1) : null;
        if (target) {
          event.preventDefault();
          this.focusBlock(target.id, up ? "end" : "start");
        }
      }
      return;
    }
    if (key === "Enter" && mod && block.type === "toggle") {
      // Ctrl/Cmd+Enter abre o cierra el alternar sin perder el foco.
      event.preventDefault();
      this.focusRequest = { id: block.id, caret: this.caretFor(block.id) };
      this.patchProps(block, { open: block.props?.open !== true });
      return;
    }
    if (key === "Enter") {
      event.preventDefault();
      if (event.shiftKey) document.execCommand("insertLineBreak");
      else this.splitBlock(block, field);
      return;
    }
    if (key === "Backspace") {
      if (!fieldText(field).length) {
        event.preventDefault();
        if (block.type !== "paragraph") this.convertBlock(block, "paragraph", "start");
        else this.deleteBlock(block);
        return;
      }
      if (isCaretAtStart(field)) {
        event.preventDefault();
        this.mergeWithPrevious(block, field);
      }
      return;
    }
    if (key === "Tab") {
      event.preventDefault();
      if (event.shiftKey) this.outdent(block);
      else this.indent(block);
      return;
    }
    if (key === "ArrowUp" && isCaretAtStart(field)) {
      const prev = this.adjacentField(block.id, -1);
      if (prev) {
        event.preventDefault();
        this.focusBlock(prev.id, "end");
      }
      return;
    }
    if (key === "ArrowDown" && isCaretAtEnd(field)) {
      const next = this.adjacentField(block.id, 1);
      if (next) {
        event.preventDefault();
        this.focusBlock(next.id, "start");
      }
    }
  }

  onInput(event) {
    const field = event.target.closest?.("[data-editable]");
    if (!field) return;
    const block = this.find(field.dataset.editable);
    if (!block) return;
    block.content = this.readContent(field, block);
    this.scheduleSave(block.id);
    // La edición local manda sobre cualquier cambio remoto pendiente de este bloque.
    this.pendingRemote.delete(block.id);
    if (this.activeId !== block.id) this.syncActive();
    this.collab?.touch(block.id);
    if (block.type === "code") {
      this.scheduleHighlight(block, field);
      return;
    }

    const text = fieldText(field);
    if (block.type === "paragraph") {
      const shortcut = SHORTCUTS.find((s) => text === s.prefix);
      if (shortcut) {
        this.applyType(block, shortcut.type, "");
        return;
      }
    }
    if (TEXT_TYPES.has(block.type) && text.startsWith("/")) {
      this.openSlash(block, field, text.slice(1));
    } else {
      this.closeSlash();
    }
    if (TEXT_TYPES.has(block.type) && !this.composing) this.updateMention(block, field, true);
    else this.closeMention();
  }

  // --- Menciones de página -----------------------------------------------------------------
  // Disparador activo justo antes del caret: «@consulta» al inicio de palabra o «[[consulta».
  mentionTrigger(field) {
    const sel = window.getSelection();
    if (!sel.rangeCount || !sel.isCollapsed || !field.contains(sel.anchorNode)) return null;
    if (elementOf(sel.anchorNode)?.closest("a.mention")) return null;
    const offset = caretOffset(field);
    const before = fieldText(field).slice(0, offset);
    let match = before.match(/(?:^|\s)@([^@\n]{0,40})$/);
    if (match) return { start: offset - match[1].length - 1, end: offset, query: match[1] };
    match = before.match(/\[\[([^[\]\n]{0,40})$/);
    if (match) return { start: offset - match[1].length - 2, end: offset, query: match[1] };
    return null;
  }

  updateMention(block, field, typed = false) {
    const trigger = this.mentionTrigger(field);
    const dismissed = this.mentionDismissed;
    if (!trigger || /^\s/.test(trigger.query) || /\s{2}$/.test(trigger.query)) {
      if (!trigger) this.mentionDismissed = null;
      this.closeMention();
      return;
    }
    if (dismissed && dismissed.blockId === block.id && dismissed.start === trigger.start) return;
    if (!this.mention) {
      if (!typed) return;
      this.mention = { blockId: block.id, field, index: 0, items: [], menu: el("div", { class: "slash-menu mention-menu" }) };
      document.body.append(this.mention.menu);
    }
    Object.assign(this.mention, { blockId: block.id, field, start: trigger.start, query: trigger.query });
    this.renderMention();
    // Sin resultados y tras un espacio: se entiende que no era una mención.
    if (!this.mention.items.length && /\s$/.test(trigger.query)) this.closeMention();
  }

  // Solo páginas del espacio actual ya cargadas (la lista de la barra lateral excluye las
  // archivadas, las filas de bases de datos y cualquier página de otro espacio).
  mentionCandidates(query) {
    const q = foldText(query.trim());
    const pages = Object.values(this.getPages?.() || {}).filter((p) => p && UUID_RE.test(p.id) && p.kind !== "row");
    const scored = [];
    for (const page of pages) {
      const title = foldText(page.title || "Sin título");
      if (q && !title.includes(q)) continue;
      scored.push({ page, rank: !q ? 0 : title.startsWith(q) ? 0 : 1 });
    }
    scored.sort((a, b) =>
      a.rank - b.rank ||
      (q ? (a.page.title || "").localeCompare(b.page.title || "") : String(b.page.updated_at || "").localeCompare(String(a.page.updated_at || ""))),
    );
    return scored.slice(0, MENTION_LIMIT).map((s) => s.page);
  }

  renderMention() {
    const m = this.mention;
    m.items = this.mentionCandidates(m.query);
    m.index = Math.min(m.index, Math.max(0, m.items.length - 1));
    const sel = window.getSelection();
    let rect = sel.rangeCount ? sel.getRangeAt(0).getBoundingClientRect() : null;
    if (!rect || (!rect.width && !rect.height && !rect.left)) rect = m.field.getBoundingClientRect();
    Object.assign(m.menu.style, { left: `${Math.max(8, Math.min(rect.left, innerWidth - 280))}px`, top: `${rect.bottom + 6}px` });
    m.menu.replaceChildren(
      el("div", { class: "menu-heading" }, "Mencionar una página"),
      ...(m.items.length
        ? m.items.map((page, i) =>
            el(
              "button",
              {
                class: `slash-item${i === m.index ? " active" : ""}`,
                "data-page-id": page.id,
                onmousedown: (event) => {
                  event.preventDefault();
                  this.pickMention(i);
                },
              },
              el("span", { class: "slash-icon" }, page.icon || (page.kind === "database" ? "🗃️" : "📄")),
              el("span", { class: "mention-item-title" }, page.title || "Sin título"),
            ),
          )
        : [el("div", { class: "slash-empty" }, "Sin páginas que coincidan")]),
    );
    m.menu.querySelector(".active")?.scrollIntoView({ block: "nearest" });
  }

  handleMentionKey(event) {
    const m = this.mention;
    const count = m.items.length;
    switch (event.key) {
      case "ArrowDown":
      case "ArrowUp":
        event.preventDefault();
        if (count) m.index = (m.index + (event.key === "ArrowDown" ? 1 : -1) + count) % count;
        this.renderMention();
        return true;
      case "Enter":
      case "Tab":
        if (!count) {
          this.closeMention();
          return false;
        }
        event.preventDefault();
        this.pickMention(m.index);
        return true;
      case "Escape":
        event.preventDefault();
        this.mentionDismissed = { blockId: m.blockId, start: m.start };
        this.closeMention();
        return true;
      default:
        return false;
    }
  }

  closeMention() {
    if (!this.mention) return;
    this.mention.menu.remove();
    this.mention = null;
  }

  pickMention(index) {
    const m = this.mention;
    if (!m) return;
    const page = m.items[index];
    const field = m.field;
    const block = this.find(m.blockId);
    this.closeMention();
    if (!page || !block || !field.isConnected || !UUID_RE.test(page.id)) return;
    const trigger = this.mentionTrigger(field) || { start: m.start, end: caretOffset(field) };
    const id = page.id.toLowerCase();
    field.focus();
    setTextSelection(field, trigger.start, trigger.end);
    // insertHTML: queda en la pila de deshacer nativa y el caret termina tras la mención.
    document.execCommand(
      "insertHTML",
      false,
      `<a class="mention" contenteditable="false" data-page-id="${id}" href="#/p/${id}">${escapeHtml(mentionLabel(page))}</a>&nbsp;`,
    );
    this.decorateMentions(field);
    block.content = this.readContent(field, block);
    this.scheduleSave(block.id);
  }

  // Mención inmediatamente antes (backward) o después del caret, o null.
  adjacentMention(field, backward) {
    const sel = window.getSelection();
    if (!sel.rangeCount || !sel.isCollapsed) return null;
    const node = sel.anchorNode;
    const offset = sel.anchorOffset;
    const inside = elementOf(node)?.closest("a.mention");
    if (inside && field.contains(inside)) return inside;
    const step = (n) => (backward ? n.previousSibling : n.nextSibling);
    let candidate = null;
    if (node.nodeType === Node.TEXT_NODE) {
      if (backward ? offset > 0 : offset < node.data.length) return null;
    } else {
      candidate = (backward ? node.childNodes[offset - 1] : node.childNodes[offset]) || null;
    }
    for (let from = node; !candidate && from && from !== field; from = from.parentNode) candidate = step(from);
    while (candidate) {
      if (candidate.nodeType === Node.TEXT_NODE && candidate.data === "") {
        candidate = step(candidate);
        continue;
      }
      if (candidate.nodeType === Node.ELEMENT_NODE && candidate.matches("a.mention")) return candidate;
      if (candidate.nodeType === Node.ELEMENT_NODE && candidate.nodeName !== "BR" && candidate.firstChild) {
        candidate = backward ? candidate.lastChild : candidate.firstChild;
        continue;
      }
      return null;
    }
    return null;
  }

  removeMention(field, block, mention) {
    const range = document.createRange();
    range.selectNode(mention);
    const sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
    document.execCommand("delete");
    if (mention.isConnected && field.contains(mention)) {
      const parent = mention.parentNode;
      const index = [...parent.childNodes].indexOf(mention);
      mention.remove();
      const caret = document.createRange();
      caret.setStart(parent, index);
      caret.collapse(true);
      sel.removeAllRanges();
      sel.addRange(caret);
    }
    block.content = this.readContent(field, block);
    this.scheduleSave(block.id);
    this.collab?.touch(block.id);
  }

  onBeforeInput(event) {
    const field = event.target.closest?.("[data-editable]");
    const block = field && this.find(field.dataset.editable);
    if (!block || block.type !== "code") return;
    if (event.inputType !== "historyUndo" && event.inputType !== "historyRedo") {
      // Nunca editar después (ni borrar) el "\n" centinela del final.
      const last = codeText(field).length - 1;
      const sel = codeSelection(field);
      if (last >= 0 && sel && sel.end > last) setCodeSelection(field, Math.min(sel.start, last), last);
      return;
    }
    event.preventDefault();
    this.stepCodeHistory(block, field, event.inputType === "historyUndo" ? -1 : 1);
  }

  onPaste(event) {
    const field = event.target.closest?.("[data-editable]");
    if (!field) return;
    event.preventDefault();
    document.execCommand("insertText", false, event.clipboardData.getData("text/plain"));
  }

  openSlash(block, field, query) {
    if (!this.slash || this.slash.blockId !== block.id) {
      this.closeSlash();
      this.slash = { blockId: block.id, field, query, index: 0, items: [], menu: el("div", { class: "slash-menu" }) };
      document.body.append(this.slash.menu);
    }
    this.slash.query = query;
    this.renderSlash();
  }

  renderSlash() {
    const s = this.slash;
    const q = s.query.trim().toLowerCase();
    s.items = BLOCK_OPTIONS.filter((o) => {
      if (!this.allowChildPages && o.type.startsWith("child_")) return false;
      return !q || `${o.label} ${o.keywords}`.toLowerCase().includes(q);
    });
    s.index = Math.min(s.index, Math.max(0, s.items.length - 1));
    const rect = s.field.getBoundingClientRect();
    Object.assign(s.menu.style, { left: `${rect.left}px`, top: `${rect.bottom + 6}px` });
    s.menu.replaceChildren(
      ...(s.items.length
        ? s.items.map((item, i) =>
            el(
              "button",
              {
                class: `slash-item${i === s.index ? " active" : ""}`,
                onmousedown: (event) => {
                  event.preventDefault();
                  this.pickSlash(i);
                },
              },
              el("span", { class: "slash-icon" }, item.icon),
              el("span", {}, item.label),
            ),
          )
        : [el("div", { class: "slash-empty" }, "Sin resultados")]),
    );
    s.menu.querySelector(".active")?.scrollIntoView({ block: "nearest" });
  }

  handleSlashKey(event) {
    const s = this.slash;
    const count = s.items.length;
    switch (event.key) {
      case "ArrowDown":
        event.preventDefault();
        s.index = count ? (s.index + 1) % count : 0;
        this.renderSlash();
        return true;
      case "ArrowUp":
        event.preventDefault();
        s.index = count ? (s.index - 1 + count) % count : 0;
        this.renderSlash();
        return true;
      case "Enter":
        event.preventDefault();
        this.pickSlash(s.index);
        return true;
      case "Escape":
        event.preventDefault();
        this.closeSlash();
        return true;
      default:
        return false;
    }
  }

  closeSlash() {
    if (!this.slash) return;
    this.slash.menu.remove();
    this.slash = null;
  }

  async pickSlash(index) {
    const s = this.slash;
    if (!s) return;
    const item = s.items[index];
    const block = this.find(s.blockId);
    this.closeSlash();
    if (!item || !block) return;
    if (item.type === "child_page" || item.type === "child_database") {
      return this.insertChildPage(block, item.type === "child_database" ? "database" : "page");
    }
    return this.applyType(block, item.type, "");
  }

  openBlockMenu(event, block) {
    event.stopPropagation();
    const rect = event.currentTarget.getBoundingClientRect();
    const siblings = this.siblings(block.parent_block_id ?? null);
    const index = siblings.findIndex((b) => b.id === block.id);
    contextMenu(rect.left, rect.bottom + 4, [
      { label: "Subir", icon: "↑", disabled: index <= 0, onClick: () => this.move(block, -1) },
      { label: "Bajar", icon: "↓", disabled: index >= siblings.length - 1, onClick: () => this.move(block, 1) },
      { label: "Duplicar", icon: "⧉", onClick: () => this.duplicate(block) },
      ...(TEXT_TYPES.has(block.type)
        ? [{ label: "Color", icon: "🎨", onClick: () => this.openBlockColorMenu(rect.left, rect.bottom + 4, block) }]
        : []),
      // Un bloque de subpágina/base de datos no se convierte en texto (dejaría la página huérfana).
      ...(block.type === "child_page"
        ? []
        : [
            { separator: true },
            { heading: "Convertir en" },
            ...TURN_INTO.map((option) => ({
              label: option.label,
              icon: option.icon,
              active: option.type === block.type,
              onClick: () => this.applyType(block, option.type),
            })),
          ]),
      { separator: true },
      { label: "Eliminar", icon: "🗑", danger: true, onClick: () => this.deleteBlock(block) },
    ]);
  }

  updateToolbar() {
    if (!this.editable) return;
    const sel = window.getSelection();
    const anchor = sel.anchorNode;
    const element = anchor?.nodeType === 1 ? anchor : anchor?.parentElement;
    const field = element?.closest?.("[data-editable]");
    const block = field && this.find(field.dataset.editable);
    if (!field || !block || sel.isCollapsed || block.type === "code" || !sel.rangeCount) {
      this.hideToolbar();
      return;
    }
    if (!this.toolbar) this.buildToolbar();
    const rect = sel.getRangeAt(0).getBoundingClientRect();
    Object.assign(this.toolbar.style, {
      display: "flex",
      left: `${rect.left + rect.width / 2}px`,
      top: `${rect.top - 10}px`,
    });
  }

  buildToolbar() {
    const button = (label, title, action, cls = "") =>
      el(
        "button",
        {
          class: `tb-btn ${cls}`,
          title,
          onmousedown: (event) => {
            event.preventDefault();
            action();
          },
        },
        label,
      );
    this.toolbar = el(
      "div",
      { class: "sel-toolbar" },
      button("B", "Negrita (Ctrl+B)", () => this.format("bold"), "tb-b"),
      button("I", "Cursiva (Ctrl+I)", () => this.format("italic"), "tb-i"),
      button("U", "Subrayado (Ctrl+U)", () => this.format("underline"), "tb-u"),
      button("S", "Tachado (Ctrl+Shift+S)", () => this.format("strikeThrough"), "tb-s"),
      button("</>", "Código (Ctrl+E)", () => this.inlineCode()),
      button("🔗", "Enlace", () => this.addLink()),
      button(el("span", { class: "tb-color-a" }, "A"), "Color de texto y de fondo", () => this.togglePalette(), "tb-color"),
    );
    document.body.append(this.toolbar);
  }

  hideToolbar() {
    if (this.toolbar) this.toolbar.style.display = "none";
    this.closePalette();
  }

  syncMentionCaret() {
    const m = this.mention;
    if (!m) return;
    const block = this.find(m.blockId);
    if (!block || !m.field.isConnected) this.closeMention();
    else this.updateMention(block, m.field, false);
  }

  // --- Colores de texto/fondo sobre la selección --------------------------------------------
  selectionColors() {
    const sel = window.getSelection();
    const current = { c: null, bg: null };
    if (!sel.rangeCount) return current;
    for (let node = elementOf(sel.getRangeAt(0).startContainer); node && !node.matches("[data-editable]"); node = node.parentElement) {
      for (const kind of ["c", "bg"]) {
        const cls = !current[kind] && colorClassOf(node, kind);
        if (cls) current[kind] = cls.slice(kind.length + 1);
      }
    }
    return current;
  }

  togglePalette() {
    if (this.palette) {
      this.closePalette();
      return;
    }
    const current = this.selectionColors();
    const option = (kind, name, label) =>
      el(
        "button",
        {
          class: `palette-item${(current[kind] || null) === name ? " active" : ""}`,
          "data-kind": kind,
          "data-color": name || "default",
          onmousedown: (event) => {
            event.preventDefault();
            this.closePalette();
            this.applyInlineColor({ [kind]: name });
          },
        },
        el("span", { class: `palette-swatch ${name ? `${kind}-${name}` : ""}${kind === "bg" ? " is-bg" : ""}` }, "A"),
        el("span", { class: "palette-label" }, label),
        (current[kind] || null) === name ? el("span", { class: "palette-check" }, "✓") : null,
      );
    const section = (kind) => [
      el("div", { class: "palette-heading" }, COLOR_KINDS[kind]),
      option(kind, null, "Por defecto"),
      ...COLORS.map((c) => option(kind, c.name, c.label)),
    ];
    this.palette = el(
      "div",
      { class: "color-palette", onmousedown: (event) => event.preventDefault() },
      ...section("c"),
      el("div", { class: "palette-sep" }),
      ...section("bg"),
      el("div", { class: "palette-sep" }),
      el(
        "button",
        {
          class: "palette-item palette-reset",
          onmousedown: (event) => {
            event.preventDefault();
            this.closePalette();
            this.applyInlineColor({ c: null, bg: null });
          },
        },
        el("span", { class: "palette-swatch" }, "↺"),
        el("span", { class: "palette-label" }, "Restablecer"),
      ),
    );
    this.toolbar.append(this.palette);
    // Se abre hacia donde haya más sitio (abajo por defecto) sin salirse de la ventana.
    const bar = this.toolbar.getBoundingClientRect();
    const below = innerHeight - bar.bottom - 14;
    const above = bar.top - 14;
    const up = below < 320 && above > below;
    this.palette.classList.toggle("is-above", up);
    this.palette.style.maxHeight = `${Math.max(160, Math.min(520, up ? above : below))}px`;
  }

  closePalette() {
    this.palette?.remove();
    this.palette = null;
  }

  // Aplica colores (changes = { c?: nombre|null, bg?: nombre|null }) a la selección con
  // <span class="c-*|bg-*">. Se reemplaza el color previo del mismo tipo (no se anida sin fin),
  // se combina texto+fondo y se usa insertHTML para conservar la pila de deshacer nativa.
  applyInlineColor(changes) {
    const sel = window.getSelection();
    if (!sel.rangeCount || sel.isCollapsed) return;
    const range = sel.getRangeAt(0).cloneRange();
    const field = elementOf(range.commonAncestorContainer)?.closest("[data-editable]");
    const block = field && this.container.contains(field) ? this.find(field.dataset.editable) : null;
    if (!block || !TEXT_TYPES.has(block.type)) return;
    const startMention = elementOf(range.startContainer)?.closest("a.mention");
    if (startMention && field.contains(startMention)) range.setStartBefore(startMention);
    const endMention = elementOf(range.endContainer)?.closest("a.mention");
    if (endMention && field.contains(endMention)) range.setEndAfter(endMention);
    const start = textOffset(field, range.startContainer, range.startOffset);
    const end = textOffset(field, range.endContainer, range.endOffset);
    // Se reemplaza el contenido completo del campo en un solo paso de insertHTML: insertar en
    // un límite entre nodos hace que Chrome meta el HTML dentro del <span> vecino (anidando).
    const target = document.createRange();
    target.selectNodeContents(field);
    const before = document.createRange();
    before.setStart(field, 0);
    before.setEnd(range.startContainer, range.startOffset);
    const after = document.createRange();
    after.setStart(range.endContainer, range.endOffset);
    after.setEnd(field, field.childNodes.length);

    const middle = document.createElement("div");
    middle.append(cloneWithin(range, field));
    const kinds = Object.keys(changes);
    for (const span of [...middle.querySelectorAll("span")]) {
      for (const kind of kinds) {
        for (const cls of [...span.classList]) if (cls.startsWith(`${kind}-`)) span.classList.remove(cls);
      }
      if (!span.classList.length) span.replaceWith(...span.childNodes);
    }
    tidyInline(middle);
    const classes = kinds.filter((kind) => COLOR_NAMES.has(changes[kind])).map((kind) => `${kind}-${changes[kind]}`);
    let painted = middle.innerHTML;
    if (classes.length) {
      const only = middle.childNodes.length === 1 ? middle.firstChild : null;
      if (only?.nodeName === "SPAN" && !only.classList.contains("mention")) {
        only.classList.add(...classes);
        painted = middle.innerHTML;
      } else {
        painted = `<span class="${classes.join(" ")}">${middle.innerHTML}</span>`;
      }
    }
    const holder = document.createElement("div");
    holder.append(cloneWithin(before, field));
    holder.insertAdjacentHTML("beforeend", painted);
    holder.append(cloneWithin(after, field));
    tidyInline(holder);
    if (!holder.innerHTML) return;

    field.focus();
    sel.removeAllRanges();
    sel.addRange(target);
    document.execCommand("insertHTML", false, holder.innerHTML);
    // Chrome puede añadir estilos inline y convertir espacios en &nbsp; en los bordes de lo
    // insertado: el contenido solo usa clases y los espacios normales se recuperan.
    for (const node of field.querySelectorAll("[style]")) node.removeAttribute("style");
    relaxNbsp(field);
    this.decorateMentions(field);
    setTextSelection(field, start, end);
    this.afterFormat();
  }

  // --- Color de bloque completo (props.color / props.bg) -------------------------------------
  openBlockColorMenu(x, y, block) {
    const items = [];
    const swatches = [];
    for (const [kind, prop] of [["c", "color"], ["bg", "bg"]]) {
      if (items.length) items.push({ separator: true });
      items.push({ heading: COLOR_KINDS[kind] });
      for (const option of [{ name: null, label: "Por defecto" }, ...COLORS]) {
        const current = COLOR_NAMES.has(block.props?.[prop]) ? block.props[prop] : null;
        items.push({
          label: option.label,
          icon: "A",
          active: current === option.name,
          onClick: () => this.setBlockColor(block, { [prop]: option.name }),
        });
        swatches.push(`palette-swatch${option.name ? ` ${kind}-${option.name}` : ""}${kind === "bg" ? " is-bg" : ""}`);
      }
    }
    const menu = contextMenu(x, y, items);
    menu.classList.add("block-color-menu");
    menu.querySelectorAll(".menu-item .menu-icon").forEach((icon, i) => {
      icon.className = `menu-icon ${swatches[i] || ""}`;
    });
  }

  async setBlockColor(block, changes) {
    const live = this.find(block.id) || block;
    if (this.saveTimers.has(live.id)) await this.saveNow(live.id);
    await this.patchProps(live, changes);
  }

  format(command) {
    document.execCommand(command);
    this.afterFormat();
  }

  inlineCode() {
    const sel = window.getSelection();
    if (!sel.rangeCount || sel.isCollapsed) return;
    document.execCommand("insertHTML", false, `<code>${escapeHtml(sel.toString())}</code>`);
    this.afterFormat();
  }

  async addLink() {
    const sel = window.getSelection();
    if (!sel.rangeCount || sel.isCollapsed) return;
    const range = sel.getRangeAt(0).cloneRange();
    const anchor = range.startContainer;
    const field = (anchor.nodeType === 1 ? anchor : anchor.parentElement)?.closest?.("[data-editable]");
    const url = normalizeUrl(await promptDialog("URL del enlace", "https://") || "");
    if (!url) return;
    field?.focus();
    sel.removeAllRanges();
    sel.addRange(range);
    document.execCommand("createLink", false, url);
    this.afterFormat();
  }

  afterFormat() {
    const sel = window.getSelection();
    const anchor = sel.anchorNode;
    const element = anchor?.nodeType === 1 ? anchor : anchor?.parentElement;
    const field = element?.closest?.("[data-editable]");
    const block = field && this.find(field.dataset.editable);
    if (block) {
      block.content = this.readContent(field, block);
      this.scheduleSave(block.id);
    }
  }
}
