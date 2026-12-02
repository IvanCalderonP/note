import { api, setUnauthorizedHandler } from "./api.js";
import { el, $, toast, openModal, closeModal, closeContextMenu, confirmDialog, contextMenu, debounce, EMOJIS, formatDate, promptDialog } from "./ui.js";
import { BlockEditor } from "./editor.js";
import { DatabaseView, renderPropertyPanel } from "./database.js";
import { PageCollab } from "./collab.js";
import { openImportDialog } from "./importer.js";
import { HOME_PATH, TRASH_PATH, navigate, openInNewTab, pagePath, parsePath, legacyHashPath, replacePath, startRouter } from "./router.js";

const COVERS = [
  ["cover-gray", "Gris"], ["cover-brown", "Marrón"], ["cover-red", "Rojo"], ["cover-orange", "Naranja"],
  ["cover-yellow", "Amarillo"], ["cover-green", "Verde"], ["cover-blue", "Azul"], ["cover-purple", "Morado"],
  ["cover-pink", "Rosa"],
];

const state = {
  user: null,
  workspaces: [],
  workspace: null,
  pages: [],
  pagesById: {},
  current: null,
  crumbs: [],
  canWrite: false,
  level: null,
  canComment: false,
  canManage: false,
  expanded: new Set(),
  editor: null,
  dbView: null,
  authMode: "login",
  collab: null,
  presence: [],
  live: false,
  reveal: null,
};

const INVITE_KEY = "pendingInvite";
const JOIN_PATH = /^\/join\/([A-Za-z0-9_-]{20,128})\/?$/;
const ROLE_RANK = { viewer: 1, editor: 2, owner: 3 };
const SAFE_COLOR = /^#[0-9a-f]{6}$/i;

// /join/<token>: el token se guarda en sessionStorage para sobrevivir al login o al registro.
function captureInvite() {
  if (!location.pathname.startsWith("/join/")) return;
  const match = location.pathname.match(JOIN_PATH);
  if (match) sessionStorage.setItem(INVITE_KEY, match[1]);
  else toast("El enlace de invitación no es válido", "error");
  // Se limpia el token de la URL; un hash antiguo (#/p/…) se conserva y route() lo convierte.
  history.replaceState(null, "", `/${location.hash}`);
}

const root = document.getElementById("root");
let listening = false;

function applyTheme() {
  document.body.classList.toggle("dark", localStorage.getItem("theme") === "dark");
}

function toggleTheme() {
  const dark = !document.body.classList.contains("dark");
  document.body.classList.toggle("dark", dark);
  localStorage.setItem("theme", dark ? "dark" : "light");
}

function loadExpanded() {
  try {
    return new Set(JSON.parse(localStorage.getItem(`expanded:${state.workspace.id}`) || "[]"));
  } catch {
    return new Set();
  }
}

function saveExpanded() {
  localStorage.setItem(`expanded:${state.workspace.id}`, JSON.stringify([...state.expanded]));
}

function toggleExpanded(id) {
  if (state.expanded.has(id)) state.expanded.delete(id);
  else state.expanded.add(id);
  saveExpanded();
  renderSidebar();
}

// Abrir una página del espacio por id (la URL lleva el slug del título conocido; el id manda).
function goPage(id, options) {
  return navigate(pagePath(state.pagesById[id] || { id }), options);
}

function homePage() {
  return state.pages.find((p) => !p.parent_id && !p.shared) || state.pages.find((p) => !p.parent_id) || null;
}

function homePath() {
  const home = homePage();
  return home ? pagePath(home) : HOME_PATH;
}

// Título de la pestaña: «icono título · Note» en una página, «Note» en el resto.
function setDocumentTitle(page = null) {
  document.title = page ? `${iconFor(page)} ${(page.title || "").trim() || "Sin título"} · Note` : "Note";
}

// La URL refleja el título actual (slug) sin recargar; el id no cambia.
function syncPageLocation(page = state.current) {
  if (!page || state.current?.id !== page.id) return;
  setDocumentTitle(page);
  const route = parsePath(location);
  if (route.name === "page" && route.pageId === page.id) replacePath(pagePath(page));
}

function flushEditor() {
  state.editor?.flush();
  state.titleCtl?.flush();
}

// --- Permisos por página -----------------------------------------------------------------------
const LEVEL_LABELS = { none: "Sin acceso", view: "Solo ver", comment: "Comentar", edit: "Editar" };
const LEVEL_RANK = { none: 0, view: 1, comment: 2, edit: 3 };

function levelLabel(level) {
  return LEVEL_LABELS[level] || level;
}

// Nivel efectivo de una página de la barra lateral (el servidor solo envía las visibles).
function pageLevel(page) {
  return page?.level || (canWriteWorkspace() ? "edit" : "comment");
}

function canEditPage(page) {
  return pageLevel(page) === "edit";
}

// Duplicar: hay que poder editar donde queda la copia (su padre, o el nivel superior del espacio).
function canDuplicate(page) {
  if (page.shared) return true; // el padre no es visible: decide el servidor
  const parent = page.parent_id ? state.pagesById[page.parent_id] : null;
  return parent ? canEditPage(parent) : canWriteWorkspace();
}

function roleLabel(role) {
  return { owner: "Propietario", editor: "Editor", viewer: "Lector" }[role] || role;
}

function kindLabel(kind) {
  return { page: "Página", database: "Base de datos", row: "Fila" }[kind] || "Página";
}

function iconFor(item) {
  if (item.icon) return item.icon;
  if (item.kind === "database") return "🗃️";
  if (item.kind === "row") return "🧾";
  return "📄";
}

function emptyState(title, detail = "") {
  return el("div", { class: "empty-state" }, el("h2", {}, title), detail ? el("p", { class: "muted" }, detail) : null);
}

function renderAuth() {
  stopCollab();
  state.user = null;
  state.current = null;
  state.editor = null;
  state.dbView = null;
  const register = state.authMode === "register";
  const form = el(
    "form",
    { class: "auth-form" },
    register ? el("label", {}, "Nombre", el("input", { class: "input", name: "name", required: true, maxlength: 80, autocomplete: "name" })) : null,
    el("label", {}, "Correo", el("input", { class: "input", name: "email", type: "email", required: true, autocomplete: "username" })),
    el("label", {}, "Contraseña", el("input", {
      class: "input",
      name: "password",
      type: "password",
      required: true,
      minlength: 6,
      autocomplete: register ? "new-password" : "current-password",
    })),
    el("button", { class: "btn primary block", type: "submit" }, register ? "Crear cuenta" : "Entrar"),
  );
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const data = Object.fromEntries(new FormData(form));
    try {
      await api(register ? "/auth/register" : "/auth/login", { method: "POST", body: data });
      await boot();
    } catch (err) {
      toast(err.message, "error");
    }
  });
  const inviteNotice = el("div", { class: "join-notice", hidden: true });
  root.replaceChildren(
    el(
      "div",
      { class: "auth" },
      el(
        "div",
        { class: "auth-card" },
        el("img", { class: "auth-logo", src: "/static/img/logo.svg", alt: "Note", width: 56, height: 56 }),
        el("h1", {}, "Note"),
        el("p", { class: "auth-tagline" }, "Tus ideas, en bloques."),
        el("p", { class: "muted" }, register ? "Crea tu cuenta y tu espacio de trabajo" : "Inicia sesión para continuar"),
        inviteNotice,
        form,
        el(
          "button",
          {
            class: "link-btn",
            type: "button",
            onclick: () => {
              state.authMode = register ? "login" : "register";
              renderAuth();
            },
          },
          register ? "¿Ya tienes cuenta? Inicia sesión" : "¿No tienes cuenta? Regístrate",
        ),
      ),
    ),
  );
  showInviteNotice(inviteNotice);
}

async function showInviteNotice(box) {
  const token = sessionStorage.getItem(INVITE_KEY);
  if (!token) return;
  try {
    const info = await api(`/invites/${token}`);
    box.replaceChildren(
      el("strong", {}, `Te invitaron a «${info.workspace_name}»`),
      el("span", {}, ` como ${roleLabel(info.role).toLowerCase()}. Inicia sesión o regístrate para unirte.`),
    );
  } catch (err) {
    sessionStorage.removeItem(INVITE_KEY);
    box.classList.add("error");
    box.replaceChildren(err.message);
  }
  box.hidden = false;
}

async function handlePendingInvite() {
  const token = sessionStorage.getItem(INVITE_KEY);
  if (!token) return;
  let info;
  try {
    info = await api(`/invites/${token}`);
  } catch (err) {
    sessionStorage.removeItem(INVITE_KEY);
    toast(err.message, "error");
    return;
  }
  if (info.current_role && ROLE_RANK[info.current_role] >= ROLE_RANK[info.role]) {
    sessionStorage.removeItem(INVITE_KEY);
    toast(`Ya eres miembro de «${info.workspace_name}»`);
    return;
  }
  let answered = false;
  const accept = async () => {
    answered = true;
    closeModal();
    sessionStorage.removeItem(INVITE_KEY);
    try {
      const result = await api(`/invites/${token}/accept`, { method: "POST" });
      const me = await api("/me");
      state.workspaces = me.workspaces;
      toast(result.already_member ? `Tu rol en «${result.workspace.name}» se actualizó` : `Te uniste a «${result.workspace.name}»`);
      await switchWorkspace(result.workspace.id);
    } catch (err) {
      toast(err.message, "error");
    }
  };
  const decline = () => {
    answered = true;
    sessionStorage.removeItem(INVITE_KEY);
    closeModal();
  };
  openModal({
    title: "Invitación a un espacio de trabajo",
    width: 420,
    onClose: () => !answered && sessionStorage.removeItem(INVITE_KEY),
    content: el(
      "div",
      {},
      el("p", {}, `${info.inviter_name || "El propietario"} te invitó a unirte a «${info.workspace_name}» como ${roleLabel(info.role).toLowerCase()}.`),
      info.current_role ? el("p", { class: "muted small" }, `Ya eres ${roleLabel(info.current_role).toLowerCase()}; tu rol se ampliará.`) : null,
      el(
        "div",
        { class: "modal-actions" },
        el("button", { class: "btn", onclick: decline }, "Ahora no"),
        el("button", { class: "btn primary", onclick: accept }, "Unirme al espacio"),
      ),
    ),
  });
}

function renderShell() {
  root.replaceChildren(
    el(
      "div",
      { class: "app" },
      el("aside", { class: "sidebar", id: "sidebar" }),
      el("main", { class: "main" }, el("header", { class: "topbar", id: "topbar" }), el("div", { class: "content", id: "content" })),
    ),
  );
  renderSidebar();
}

async function boot() {
  applyTheme();
  setUnauthorizedHandler(() => {
    if (state.user) toast("La sesión expiró. Inicia sesión de nuevo.", "error");
    renderAuth();
  });
  try {
    const me = await api("/me");
    state.user = me.user;
    state.workspaces = me.workspaces;
    const saved = localStorage.getItem("workspace");
    state.workspace = me.workspaces.find((w) => w.id === saved) || me.workspaces[0];
    if (!state.workspace) throw new Error("No perteneces a ningún espacio de trabajo");
    state.expanded = loadExpanded();
    renderShell();
    if (!listening) {
      startRouter(route);
      document.addEventListener("keydown", globalKeys);
      listening = true;
    }
    await refreshPages();
    await route();
    await handlePendingInvite();
  } catch (err) {
    if (err.status !== 401) {
      toast(err.message, "error");
      renderAuth();
    }
  }
}

function globalKeys(event) {
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
    event.preventDefault();
    openSearch();
  }
}

async function refreshPages() {
  state.pages = await api(`/workspaces/${state.workspace.id}/pages`);
  state.pagesById = Object.fromEntries(state.pages.map((p) => [p.id, p]));
  renderSidebar();
}

function renderSidebar() {
  // Títulos/iconos de páginas pueden haber cambiado: las menciones ya pintadas se actualizan.
  state.editor?.refreshMentions?.();
  const side = $("#sidebar");
  if (!side || !state.workspace) return;
  const ws = state.workspace;
  const favorites = state.pages.filter((p) => p.is_favorite);
  // Páginas visibles cuyo padre no lo es: se agrupan en «Compartido contigo».
  const shared = state.pages.filter((p) => p.shared);
  const canRoot = canWriteWorkspace();
  side.replaceChildren(
    el(
      "div",
      { class: "brand", title: "Note" },
      el("img", { class: "brand-logo", src: "/static/img/logo.svg", alt: "", width: 20, height: 20 }),
      el("span", { class: "brand-name" }, "Note"),
    ),
    el(
      "button",
      { class: "ws-switch", onclick: (event) => workspaceMenu(event) },
      el("span", { class: "ws-avatar" }, ws.name.trim().charAt(0).toUpperCase() || "N"),
      el("span", { class: "ws-name" }, ws.name),
      el("span", { class: "caret" }, "▾"),
    ),
    el(
      "div",
      { class: "side-group" },
      el("button", { class: "side-item", onclick: () => openSearch() }, el("span", {}, "🔍"), el("span", { class: "grow" }, "Buscar"), el("kbd", {}, "Ctrl K")),
      el("a", { class: "side-item", href: TRASH_PATH }, el("span", {}, "🗑️"), el("span", { class: "grow" }, "Papelera")),
      el("button", { class: "side-item", onclick: () => openMembers() }, el("span", {}, "👥"), el("span", { class: "grow" }, "Miembros")),
    ),
    ...(favorites.length
      ? [el("div", { class: "side-group" }, el("div", { class: "side-title" }, "Favoritos"), ...favorites.map((p) => treeItem(p, 0)))]
      : []),
    el(
      "div",
      { class: "side-group" },
      el(
        "div",
        { class: "side-title" },
        "Páginas",
        el(
          "button",
          {
            class: "icon-btn small",
            title: canRoot ? "Nueva página" : "Solo lectura: no puedes crear páginas en el nivel superior",
            disabled: canRoot ? null : true,
            onclick: () => createPage({}),
          },
          "+",
        ),
      ),
      ...renderTree(null, 0),
    ),
    ...(shared.length
      ? [
          el(
            "div",
            { class: "side-group" },
            el("div", { class: "side-title", title: "Páginas a las que tienes acceso dentro de secciones que no puedes ver" }, "Compartido contigo"),
            ...renderTree(null, 0, true),
          ),
        ]
      : []),
    el(
      "div",
      { class: "side-footer" },
      el(
        "button",
        { class: "side-item", disabled: canRoot ? null : true, onclick: () => createPage({ kind: "database" }) },
        el("span", {}, "🗃️"),
        el("span", {}, "Nueva base de datos"),
      ),
      el(
        "button",
        {
          class: "side-item import-btn",
          disabled: canWriteWorkspace() ? null : true,
          title: canWriteWorkspace() ? "Importar páginas exportadas de Notion" : "Solo lectura: no puedes importar en este espacio",
          onclick: () => openImport(),
        },
        el("span", {}, "📥"),
        el("span", {}, "Importar"),
      ),
      el("button", { class: "side-item", onclick: toggleTheme }, el("span", {}, "🌓"), el("span", {}, "Cambiar tema")),
      el("button", { class: "side-item danger", onclick: logout }, el("span", {}, "⏻"), el("span", {}, "Cerrar sesión")),
    ),
  );
}

function renderTree(parentId, depth, sharedRoots = false) {
  const nodes = [];
  const items = state.pages.filter(
    (p) => (p.parent_id ?? null) === parentId && (parentId !== null || !!p.shared === sharedRoots),
  );
  for (const page of items) {
    nodes.push(treeItem(page, depth));
    if (state.expanded.has(page.id)) nodes.push(...renderTree(page.id, depth + 1));
  }
  return nodes;
}

function treeItem(page, depth) {
  const hasChildren = state.pages.some((p) => p.parent_id === page.id);
  const open = state.expanded.has(page.id);
  const active = state.current?.id === page.id;
  return el(
    "div",
    {
      class: `tree-item${active ? " active" : ""}`,
      style: { paddingLeft: `${6 + depth * 14}px` },
      oncontextmenu: (event) => {
        event.preventDefault();
        sidebarMenu(page, event.clientX, event.clientY);
      },
    },
    hasChildren
      ? el(
          "button",
          {
            class: `tree-toggle${open ? " open" : ""}`,
            title: open ? "Contraer" : "Expandir",
            onclick: (event) => {
              event.stopPropagation();
              toggleExpanded(page.id);
            },
          },
          "▸",
        )
      : el("span", { class: "tree-spacer" }),
    // Enlace real: clic normal = SPA (router), Ctrl/Cmd/medio = pestaña nueva del navegador.
    el(
      "a",
      { class: "tree-main", href: pagePath(page), title: page.title || "Sin título", "aria-current": active ? "page" : null },
      el("span", { class: "tree-icon" }, iconFor(page)),
      el("span", { class: "tree-title" }, page.title || "Sin título"),
      page.custom_permissions
        ? el("span", { class: "tree-lock", title: "Esta página tiene permisos propios", "aria-label": "Permisos propios" }, "🔒")
        : null,
    ),
    page.kind === "page" && canEditPage(page)
      ? el(
          "button",
          {
            class: "tree-add",
            title: "Añadir subpágina",
            onclick: (event) => {
              event.stopPropagation();
              createPage({ parent_id: page.id });
            },
          },
          "+",
        )
      : null,
    el(
      "button",
      {
        class: "tree-more",
        title: "Más acciones",
        "aria-label": `Más acciones para ${page.title || "Sin título"}`,
        "aria-haspopup": "menu",
        onclick: (event) => {
          event.stopPropagation();
          const rect = event.currentTarget.getBoundingClientRect();
          sidebarMenu(page, rect.left, rect.bottom + 4);
        },
      },
      "⋯",
    ),
  );
}

function openImport() {
  if (!canWriteWorkspace()) return;
  openImportDialog({
    workspaceId: state.workspace.id,
    canWrite: true,
    onImported: async (summary) => {
      state.expanded.add(summary.root_id);
      saveExpanded();
      await refreshPages();
      goPage(summary.root_id);
    },
  });
}

// Permisos según el rol en el espacio de la barra lateral (no según la página abierta).
function canWriteWorkspace() {
  return ["owner", "editor"].includes(state.workspace?.role);
}

function sidebarMenu(page, x, y) {
  const canWrite = canEditPage(page);
  contextMenu(x, y, [
    { label: "Abrir", icon: "📄", onClick: () => goPage(page.id) },
    { label: "Abrir en una pestaña nueva", icon: "↗", onClick: () => openInNewTab(pagePath(page)) },
    { label: "Copiar enlace", icon: "🔗", onClick: () => copyLink(page) },
    { label: "Compartir…", icon: "🔒", onClick: () => openShare(page) },
    ...(page.kind === "page"
      ? [{ label: "Añadir subpágina", icon: "＋", disabled: !canWrite, onClick: () => createPage({ parent_id: page.id }) }]
      : []),
    { label: "Duplicar", icon: "⧉", disabled: !canDuplicate(page), onClick: () => duplicatePage(page) },
    { separator: true },
    { label: "Enviar a la papelera", icon: "🗑", danger: true, disabled: !canWrite, onClick: () => trashFromSidebar(page) },
  ]);
}

async function trashFromSidebar(page) {
  const title = page.title || "Sin título";
  try {
    let hasContent = state.pages.some((p) => p.parent_id === page.id);
    if (!hasContent && page.kind === "database") {
      try {
        hasContent = (await api(`/databases/${page.id}/rows`)).rows.length > 0;
      } catch {
        hasContent = true;
      }
    }
    if (hasContent) {
      const ok = await confirmDialog(`«${title}» se enviará a la papelera junto con su contenido. Podrás restaurarla desde la Papelera.`, {
        confirmText: "Enviar a la papelera",
        danger: true,
      });
      if (!ok) return;
    }
    const wasOpen = state.current?.id === page.id || state.crumbs.some((c) => c.id === page.id);
    const parent = page.parent_id && state.pagesById[page.parent_id];
    await api(`/pages/${page.id}/archive`, { method: "POST" });
    await refreshPages();
    if (wasOpen) navigate(parent ? pagePath(parent) : homePath());
    else if (parsePath(location).name === "trash") await openTrash();
    toast(`«${title}» enviada a la papelera`, "info", {
      actionLabel: "Deshacer",
      duration: 8000,
      onAction: async () => {
        try {
          await api(`/pages/${page.id}/restore`, { method: "POST" });
          await refreshPages();
          if (wasOpen) goPage(page.id);
          else if (parsePath(location).name === "trash") await openTrash();
          toast(`«${title}» restaurada`);
        } catch (err) {
          toast(err.message, "error");
        }
      },
    });
  } catch (err) {
    toast(err.message, "error");
  }
}

async function route() {
  // Enlace antiguo (#/p/<uuid>[?b=<bloque>], #/trash): se reemplaza por la ruta limpia equivalente.
  const legacy = legacyHashPath(location.hash);
  if (legacy) history.replaceState(null, "", legacy);
  const target = parsePath(location);
  if (target.name === "page") {
    // /p/<slug>-<id>?b=<bloque> (resultado de búsqueda abierto en otra pestaña): se abre la página,
    // se salta al bloque y la URL queda sin ?b=. El slug canónico lo fija openPage().
    if (target.blockId) {
      state.reveal = { page: target.pageId, block: target.blockId };
      replacePath(pagePath(state.pagesById[target.pageId] || { id: target.pageId }));
    }
    return openPage(target.pageId);
  }
  if (target.name === "trash") return openTrash();
  if (target.name === "invalid") return renderNotFound();
  const home = homePage();
  if (home) {
    history.replaceState(null, "", pagePath(home));
    return openPage(home.id);
  }
  history.replaceState(null, "", HOME_PATH);
  return renderEmpty();
}

// /p/… sin un id válido: la misma pantalla que un 404 de /api/pages (sin consultar nada).
function renderNotFound() {
  openSeq += 1;
  flushEditor();
  stopCollab();
  state.current = null;
  state.editor = null;
  state.dbView = null;
  setDocumentTitle();
  $("#topbar").replaceChildren();
  $("#content").replaceChildren(emptyState("No se pudo abrir la página", "Página no encontrada"));
  renderSidebar();
}

function renderEmpty() {
  openSeq += 1;
  state.current = null;
  setDocumentTitle();
  $("#topbar").replaceChildren();
  $("#content").replaceChildren(
    emptyState("Aún no tienes páginas", "Crea tu primera página para empezar."),
    el("div", { class: "empty-center" }, el("button", { class: "btn primary", onclick: () => createPage({}) }, "Crear página")),
  );
  renderSidebar();
}

// Cada apertura invalida las anteriores aún en curso (atrás/adelante rápidos, clics seguidos).
let openSeq = 0;

async function openPage(id) {
  const seq = ++openSeq;
  flushEditor();
  stopCollab();
  let data;
  try {
    data = await api(`/pages/${id}`);
  } catch (err) {
    if (seq !== openSeq) return;
    if (err.status === 404 && state.lostAccess === id) {
      // Se acaba de perder el acceso a la página abierta: aviso y vuelta al inicio.
      state.lostAccess = null;
      return leaveLostPage();
    }
    state.current = null;
    setDocumentTitle();
    $("#topbar").replaceChildren();
    $("#content").replaceChildren(emptyState("No se pudo abrir la página", err.message));
    renderSidebar();
    return;
  }
  if (seq !== openSeq) return;
  const page = data.page;
  if (page.workspace_id !== state.workspace.id) {
    const ws = state.workspaces.find((w) => w.id === page.workspace_id);
    if (ws) {
      state.workspace = ws;
      localStorage.setItem("workspace", ws.id);
      state.expanded = loadExpanded();
      await refreshPages();
      if (seq !== openSeq) return;
    }
  }
  state.current = page;
  // Título/icono frescos para la barra lateral y las menciones a esta página.
  const entry = state.pagesById[page.id];
  if (entry) Object.assign(entry, { title: page.title, icon: page.icon });
  state.crumbs = data.breadcrumbs;
  let changed = false;
  for (const crumb of data.breadcrumbs) {
    if (crumb.id && !state.expanded.has(crumb.id)) {
      state.expanded.add(crumb.id);
      changed = true;
    }
  }
  if (changed) saveExpanded();
  applyAccess(data);
  renderSidebar();
  renderTopbar();
  renderPage(data);
  syncPageLocation(page);
  const reveal = state.reveal;
  state.reveal = null;
  if (reveal && reveal.page === page.id) revealBlock(reveal.block);
}

// --- Migas (barra superior) ------------------------------------------------------------------------
// «Espacio › … › Padre › Página»: cada antecesor accesible es un enlace real; los que no se pueden ver
// llegan del servidor como {id: null} y se pintan «…» sin título ni enlace. Con 3 antecesores o más se
// colapsan los intermedios en un «…» con menú; en pantallas estrechas solo queda «… › Página».
const CRUMBS_NARROW = "(max-width: 640px)";
const CRUMBS_COLLAPSE_FROM = 3; // antecesores (sin contar el espacio) a partir de los que se colapsa

function crumbTitle(crumb) {
  return (crumb.title || "").trim() || "Sin título";
}

function crumbIcon(crumb) {
  return iconFor({ ...crumb, kind: crumb.kind || state.pagesById[crumb.id]?.kind });
}

function crumbMenuItem(crumb) {
  if (crumb.ws) return { label: crumb.title, icon: "🏠", href: HOME_PATH, title: "Inicio del espacio de trabajo" };
  if (!crumb.id) return { label: "Página sin acceso", icon: "…", disabled: true };
  return { label: crumbTitle(crumb), icon: crumbIcon(crumb), href: pagePath(crumb), title: crumbTitle(crumb) };
}

function openCrumbMenu(button, hidden, ancestors) {
  // En estrecho el «…» sustituye a toda la ruta; en ancho solo a los intermedios colapsados.
  const list = window.matchMedia(CRUMBS_NARROW).matches ? ancestors : hidden;
  const rect = button.getBoundingClientRect();
  const menu = contextMenu(rect.left, rect.bottom + 4, list.map(crumbMenuItem));
  menu.classList.add("crumb-menu");
  menu.setAttribute("role", "menu");
  menu.setAttribute("aria-label", "Ruta oculta");
  button.setAttribute("aria-expanded", "true");
  const focusable = () => [...menu.querySelectorAll("a.menu-item, button.menu-item:not(:disabled)")];
  focusable()[0]?.focus();
  const observer = new MutationObserver(() => {
    if (!menu.isConnected) {
      button.setAttribute("aria-expanded", "false");
      observer.disconnect();
    }
  });
  observer.observe(document.body, { childList: true });
  menu.addEventListener("keydown", (event) => {
    const items = focusable();
    const index = items.indexOf(document.activeElement);
    if (event.key === "Escape") {
      event.preventDefault();
      closeContextMenu();
      button.focus();
    } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      const step = event.key === "ArrowDown" ? 1 : -1;
      items[(index + step + items.length) % items.length]?.focus();
    } else if (event.key === "Tab") {
      closeContextMenu();
    }
  });
}

function crumbNode(crumb) {
  if (crumb.ws) {
    return el(
      "a",
      { class: "crumb crumb-ws", href: HOME_PATH, title: `${crumb.title} (inicio)` },
      el("span", { class: "crumb-ws-avatar", "aria-hidden": "true" }, crumb.title.trim().charAt(0).toUpperCase() || "N"),
      el("span", { class: "crumb-text" }, crumb.title),
    );
  }
  if (!crumb.id) return el("span", { class: "crumb crumb-hidden", title: "Página sin acceso", "aria-label": "Página sin acceso" }, "…");
  return el(
    "a",
    { class: "crumb", href: pagePath(crumb), title: crumbTitle(crumb) },
    el("span", { class: "crumb-icon", "aria-hidden": "true" }, crumbIcon(crumb)),
    el("span", { class: "crumb-text" }, crumbTitle(crumb)),
  );
}

function renderCrumbs(page) {
  const ws = state.workspace;
  const ancestors = [...(ws ? [{ ws: true, title: ws.name || "Espacio" }] : []), ...state.crumbs];
  const pages = state.crumbs;
  // Colapso en ancho: espacio › … › padre › página.
  const collapse = pages.length >= CRUMBS_COLLAPSE_FROM;
  const hidden = collapse ? pages.slice(0, -1) : [];
  const shown = collapse ? [ancestors[0], ...pages.slice(-1)].filter(Boolean) : ancestors;
  const more = el(
    "button",
    {
      class: "crumb crumb-more",
      type: "button",
      title: "Mostrar la ruta completa",
      "aria-label": "Mostrar la ruta completa",
      "aria-haspopup": "menu",
      "aria-expanded": "false",
      onclick: (event) => {
        event.stopPropagation();
        openCrumbMenu(event.currentTarget, hidden, ancestors);
      },
    },
    "…",
  );
  const segments = shown.map((crumb) => el("li", { class: `crumb-seg${crumb.ws ? " crumb-ws-seg" : ""}` }, crumbNode(crumb)));
  const moreSeg = el("li", { class: `crumb-seg crumb-more-seg${collapse ? "" : " narrow-only"}` }, more);
  if (ancestors.length) segments.splice(collapse ? 1 : 0, 0, moreSeg);
  segments.push(
    el(
      "li",
      { class: "crumb-seg crumb-current-seg" },
      el(
        "span",
        { class: "crumb current", "aria-current": "page", title: crumbTitle(page) },
        el("span", { class: "crumb-icon", "aria-hidden": "true" }, iconFor(page)),
        el("span", { class: "crumb-text" }, crumbTitle(page)),
      ),
    ),
  );
  return el("nav", { class: "crumbs", "aria-label": "Ruta" }, el("ol", { class: "crumb-list" }, ...segments));
}

function renderTopbar() {
  const page = state.current;
  if (!page) return;
  const trail = renderCrumbs(page);
  const favorite = el(
    "button",
    {
      class: `icon-btn${page.is_favorite ? " fav-on" : ""}`,
      title: page.is_favorite ? "Quitar de favoritos" : "Añadir a favoritos",
      onclick: () => toggleFavorite(page),
    },
    page.is_favorite ? "★" : "☆",
  );
  const more = el("button", { class: "icon-btn", title: "Más acciones", onclick: (event) => pageMenu(event, page) }, "⋯");
  const share = el(
    "button",
    { class: "btn small", title: "Permisos de esta página, miembros y enlace de invitación", onclick: () => openShare(page) },
    page.custom_permissions ? "🔒 Compartir" : "Compartir",
  );
  const badge =
    state.level && state.level !== "edit" && !page.archived_at
      ? el(
          "span",
          {
            class: `level-badge level-${state.level}`,
            title: state.level === "comment" ? "Puedes leer y comentar, pero no editar" : "Solo puedes leer esta página",
          },
          state.level === "comment" ? "💬 Comentarios" : "👁 Solo lectura",
        )
      : null;
  $("#topbar").replaceChildren(
    trail,
    el("div", { class: "top-actions" }, badge, el("div", { class: "presence", id: "presence" }), share, favorite, more),
  );
  renderPresence();
  syncPageLocation(page);
}

function renderPresence() {
  const box = $("#presence");
  if (!box) return;
  const seen = new Set();
  const others = state.presence.filter((user) => {
    if (user.user_id === state.user?.id || seen.has(user.user_id)) return false;
    seen.add(user.user_id);
    return true;
  });
  box.replaceChildren(
    el("span", {
      class: `live-dot${state.live ? " on" : ""}`,
      title: state.live ? "Colaboración en tiempo real conectada" : "Sin conexión en tiempo real (los cambios se guardan igual)",
    }),
    ...others.map((user) =>
      el(
        "span",
        {
          class: "presence-avatar",
          title: `${user.name} está viendo esta página`,
          style: { background: SAFE_COLOR.test(user.color || "") ? user.color : "#787774" },
        },
        (user.name || "?").trim().charAt(0).toUpperCase() || "?",
      ),
    ),
  );
}

function stopCollab() {
  state.collab?.close();
  state.collab = null;
  if (state.titleCtl) state.titleCtl.collab = null;
  state.presence = [];
  state.live = false;
}

function startCollab(page) {
  const editor = state.editor;
  const collab = new PageCollab(page.id, {
    onStatus: (online, info) => {
      if (state.collab !== collab) return;
      state.live = online;
      if (!online) state.presence = [];
      renderPresence();
      if (online && info?.resumed) resyncPage(page.id, editor);
    },
    onPresence: (users) => {
      if (state.collab !== collab) return;
      state.presence = users;
      renderPresence();
    },
    onLocks: (locks) => {
      if (state.collab !== collab) return;
      editor.setLocks(locks, collab.connId, state.user.id);
      applyTitleLock(locks, collab);
    },
    onLockResult: (message) => {
      if (state.collab !== collab || message.ok) return;
      if (message.block_id === TITLE_LOCK) titleDenied(state.titleCtl, message);
      else editor.handleLockDenied(message);
    },
    onChange: (message) => state.collab === collab && handleRemoteChange(page, editor, message),
    onPermissions: (message) => state.collab === collab && handlePermissionsChanged(page, message),
    onAccess: (message) => {
      // Cada ping devuelve el nivel efectivo: si cambió (p. ej. al mover una página), se recarga.
      if (state.collab === collab && message.level && message.level !== state.level) reloadForPermissions(page.id);
    },
    onFatal: (reason, code) => {
      if (state.collab !== collab) return;
      state.live = false;
      renderPresence();
      if (code === 4404) {
        state.lostAccess = page.id;
        reloadForPermissions(page.id);
      }
    },
  });
  editor.collab = collab;
  state.collab = collab;
  if (state.titleCtl?.page.id === page.id) state.titleCtl.collab = collab;
}

// Cambios de permisos difundidos por el servidor (evento permissions_changed).
function handlePermissionsChanged(page, message) {
  if (!message.page_affected) {
    refreshPages().catch(() => {});
    return;
  }
  if (message.level === "none") state.lostAccess = page.id;
  if (message.level === state.level && message.level !== "none") {
    refreshPages().catch(() => {});
    return;
  }
  reloadForPermissions(page.id);
}

let permissionsReload = null;
function reloadForPermissions(pageId) {
  if (permissionsReload) return;
  permissionsReload = (async () => {
    try {
      await refreshPages().catch(() => {});
      if (state.current?.id !== pageId) return;
      const before = state.level;
      await openPage(pageId);
      if (state.current?.id === pageId && before && state.level !== before) {
        toast(`Tus permisos en esta página cambiaron: ${levelLabel(state.level)}`, "info");
      }
    } finally {
      permissionsReload = null;
    }
  })();
}

async function leaveLostPage() {
  stopCollab();
  state.current = null;
  state.editor = null;
  state.dbView = null;
  toast("Ya no tienes acceso a esta página", "error");
  await refreshPages().catch(() => {});
  const home = homePage();
  if (!home) {
    history.replaceState(null, "", HOME_PATH);
    renderEmpty();
    return;
  }
  navigate(pagePath(home));
}

function handleRemoteChange(page, editor, message) {
  if (message.type === "block_upsert") editor.applyRemoteBlock(message.block);
  else if (message.type === "block_delete") editor.applyRemoteDelete(message.block_id, message.archived_pages);
  else if (message.type === "page_update") applyRemotePage(message.page);
  else if (message.type === "page_reload") {
    refreshPages()
      .catch(() => {})
      .then(() => state.current?.id === page.id && openPage(page.id));
  }
}

// Título, icono y portada cambiados por otra persona. El título no se pisa si el usuario local lo
// tiene enfocado o con cambios sin guardar (en la práctica el bloqueo ya impide la carrera).
function applyRemotePage(remote) {
  const page = state.current;
  if (!page || page.id !== remote.id) return;
  const moved = (remote.parent_id ?? null) !== (page.parent_id ?? null);
  const ctl = state.titleCtl?.page.id === page.id ? state.titleCtl : null;
  const keepTitle = !!ctl?.busy();
  const title = keepTitle ? page.title : remote.title;
  Object.assign(page, { title, icon: remote.icon, cover: remote.cover, parent_id: remote.parent_id });
  const entry = state.pagesById[page.id];
  if (entry) Object.assign(entry, { title, icon: remote.icon });
  if (ctl && !keepTitle) {
    ctl.serverTitle = remote.title || "";
    ctl.input.value = ctl.serverTitle;
  }
  const iconButton = $(".page-icon");
  if (iconButton) iconButton.textContent = remote.icon || (state.canWrite ? "＋" : "");
  let cover = $(".page-cover");
  if (remote.cover) {
    if (!cover) {
      cover = el("div");
      $(".page-body")?.before(cover);
    }
    cover.className = `page-cover ${remote.cover}`;
  } else {
    cover?.remove();
  }
  if (moved) refreshPages().catch(() => {});
  else renderSidebar();
  renderTopbar();
}

async function resyncPage(pageId, editor) {
  if (state.editor !== editor) return;
  const seq = editor.mutationSeq;
  try {
    const data = await api(`/pages/${pageId}`);
    if (state.editor !== editor || editor.mutationSeq !== seq) return;
    editor.syncFrom(data.blocks);
    applyRemotePage(data.page);
  } catch {
    // Sin conexión todavía: el siguiente reintento volverá a sincronizar.
  }
}

// Nivel efectivo de la página abierta (lo usan la barra superior, el editor y los comentarios).
function applyAccess(data) {
  const archived = !!data.page.archived_at;
  state.level = data.level || (data.can_write ? "edit" : "view");
  state.canWrite = !!data.can_write && !archived;
  state.canComment = !!data.can_comment && !archived;
  state.canManage = !!data.can_manage;
}

function renderPage(data) {
  const { page, blocks, database } = data;
  applyAccess(data);
  const editable = state.canWrite;
  const commentOnly = !editable && state.canComment;
  const content = $("#content");

  state.titleCtl = createTitleControl(page, editable);

  const children = [];
  if (page.archived_at) {
    children.push(
      el(
        "div",
        { class: "banner" },
        el("span", {}, "🗑️ Esta página está en la papelera."),
        data.can_restore ? el("button", { class: "btn small", onclick: () => restorePage(page) }, "Restaurar") : null,
      ),
    );
  }
  if (page.cover) children.push(el("div", { class: `page-cover ${page.cover}` }));
  children.push(
    el(
      "div",
      { class: "page-body" },
      el(
        "div",
        { class: "page-head" },
        el(
          "button",
          {
            class: "page-icon",
            title: "Cambiar icono",
            disabled: editable ? null : true,
            onclick: () => pickIcon(page),
          },
          page.icon || (editable ? "＋" : ""),
        ),
        !page.cover && editable ? el("button", { class: "link-btn small", onclick: () => pickCover(page) }, "Añadir portada") : null,
      ),
      state.titleCtl.wrap,
      el("div", { id: "props-root" }),
      el("div", { id: "blocks-root", class: "blocks" }),
      page.kind === "database" ? el("div", { id: "db-root" }) : null,
      el("section", { class: "comments", id: "comments-root" }),
    ),
  );
  content.replaceChildren(...children);

  if (page.kind === "row" && database) {
    renderPropertyPanel($("#props-root"), page, database.props_def, editable);
  }
  state.editor = new BlockEditor($("#blocks-root"), {
    pageId: page.id,
    workspaceId: state.workspace.id,
    editable,
    commentOnly,
    allowChildPages: page.kind === "page",
    getPages: () => state.pagesById,
    onNavigate: (id) => goPage(id),
    onPagesChanged: () => refreshPages(),
  });
  state.editor.load(blocks);
  startCollab(page);
  state.dbView = null;
  if (page.kind === "database") {
    state.dbView = new DatabaseView($("#db-root"), page.id, {
      editable,
      onOpenRow: (id) => goPage(id),
    });
  }
  renderComments(page.id, state.canComment);
}

// --- Título de la página -----------------------------------------------------------------------
// Se bloquea por pestaña con la clave reservada "title" del mismo mecanismo que los bloques:
// al enfocarlo se pide el bloqueo, al escribir se renueva y al salir se guarda y se libera.
const TITLE_LOCK = "title";
const TITLE_SAVE_MS = 350;
const TITLE_LOCK_COLOR = "#e03e3e";

function createTitleControl(page, editable) {
  const input = el("input", {
    class: "page-title",
    placeholder: "Sin título",
    value: page.title || "",
    "aria-label": "Título de la página",
    maxlength: 300,
    disabled: editable ? null : true,
  });
  const ctl = {
    page,
    input,
    wrap: el("div", { class: "page-title-wrap" }, input),
    editable,
    collab: null,
    holder: null,
    focused: false,
    timer: null,
    saving: null,
    serverTitle: page.title || "",
    lastToast: 0,
    busy: () => ctl.focused || ctl.timer !== null || ctl.saving !== null,
    flush: () => (ctl.timer !== null ? saveTitleNow(ctl) : ctl.saving),
  };
  if (!editable) return ctl;
  input.addEventListener("focus", () => {
    if (ctl.holder) {
      input.blur();
      return;
    }
    ctl.focused = true;
    ctl.collab?.lock(TITLE_LOCK);
    renderTitleLock(ctl);
  });
  input.addEventListener("input", () => {
    if (ctl.holder) return;
    if (state.current?.id === page.id) {
      state.current.title = input.value;
      setDocumentTitle(state.current);
    }
    clearTimeout(ctl.timer);
    ctl.timer = setTimeout(() => saveTitleNow(ctl), TITLE_SAVE_MS);
    ctl.collab?.touch(TITLE_LOCK);
  });
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      input.blur();
    }
  });
  input.addEventListener("blur", async () => {
    ctl.focused = false;
    renderTitleLock(ctl);
    // Guarda el título pendiente del debounce antes de soltar el bloqueo.
    await ctl.flush();
    if (!ctl.focused) ctl.collab?.unlock(TITLE_LOCK);
  });
  return ctl;
}

async function saveTitleNow(ctl) {
  clearTimeout(ctl.timer);
  ctl.timer = null;
  const value = ctl.input.value;
  const run = (async () => {
    try {
      const updated = await api(`/pages/${ctl.page.id}`, { method: "PATCH", body: { title: value } });
      ctl.serverTitle = updated.title || "";
      const entry = state.pagesById[ctl.page.id];
      if (entry) entry.title = updated.title;
      if (state.current?.id === ctl.page.id) {
        // Si siguió escribiendo mientras se guardaba, se conserva el texto local más reciente.
        Object.assign(state.current, { ...updated, title: ctl.timer !== null ? state.current.title : updated.title });
        renderTopbar();
      }
      renderSidebar();
    } catch (err) {
      toast(err.message, "error");
      if (err.status === 409 && ctl.timer === null && !ctl.focused) {
        // Otra persona/pestaña tiene el título: se descarta el cambio local.
        ctl.input.value = ctl.serverTitle;
        if (state.current?.id === ctl.page.id) state.current.title = ctl.serverTitle;
      }
    }
  })();
  ctl.saving = run;
  try {
    await run;
  } finally {
    if (ctl.saving === run) ctl.saving = null;
  }
}

function titleHolderName(holder) {
  return holder.user_id === state.user?.id ? "Tu otra pestaña" : holder.name || "Otra persona";
}

function applyTitleLock(locks, collab) {
  const ctl = state.titleCtl;
  if (!ctl || ctl.collab !== collab) return;
  ctl.holder = locks.find((lock) => lock.block_id === TITLE_LOCK && lock.conn_id !== collab.connId) || null;
  if (ctl.holder && ctl.focused) {
    titleDenied(ctl, { message: `${titleHolderName(ctl.holder)} está editando el título` });
    return;
  }
  renderTitleLock(ctl);
}

// Mismo criterio que los bloques: si otro tiene el título, se descarta lo no guardado.
function titleDenied(ctl, message) {
  if (!ctl) return;
  clearTimeout(ctl.timer);
  ctl.timer = null;
  ctl.focused = false;
  if (typeof message.title === "string") ctl.serverTitle = message.title;
  if (message.holder) ctl.holder = { ...message.holder, block_id: TITLE_LOCK };
  ctl.input.value = ctl.serverTitle;
  if (state.current?.id === ctl.page.id) state.current.title = ctl.serverTitle;
  if (document.activeElement === ctl.input) ctl.input.blur();
  if (message.message) toast(message.message, "error");
  renderTitleLock(ctl);
}

// Estilo "Google Sheets", igual que los bloques: cuadro del color del titular, bandera con su
// nombre y el campo inerte (no enfocable ni seleccionable). El título propio en edición se marca
// con un cuadro suave del color de esta pestaña.
function renderTitleLock(ctl) {
  const { wrap, input, holder } = ctl;
  if (holder) {
    wrap.classList.remove("is-mine");
    wrap.classList.add("is-locked");
    wrap.style.setProperty("--lock-color", SAFE_COLOR.test(holder.color || "") ? holder.color : TITLE_LOCK_COLOR);
    input.readOnly = true;
    input.tabIndex = -1;
    input.inert = true;
    let label = wrap.querySelector(":scope > .lock-label");
    if (!label) {
      label = el("span", { class: "lock-label" });
      wrap.append(label);
    }
    label.textContent = titleHolderName(holder);
    if (!wrap.querySelector(":scope > .lock-shield")) {
      const shield = el("span", { class: "lock-shield" });
      shield.addEventListener("mousedown", (event) => event.preventDefault());
      shield.addEventListener("click", (event) => {
        event.preventDefault();
        if (!ctl.holder || Date.now() - ctl.lastToast < 1500) return;
        ctl.lastToast = Date.now();
        toast(`${titleHolderName(ctl.holder)} está editando esta sección`, "error");
      });
      wrap.append(shield);
    }
    return;
  }
  wrap.classList.remove("is-locked");
  wrap.querySelector(":scope > .lock-label")?.remove();
  wrap.querySelector(":scope > .lock-shield")?.remove();
  input.inert = false;
  input.readOnly = false;
  input.removeAttribute("tabindex");
  const color = ctl.collab?.color;
  if (ctl.focused && ctl.collab && SAFE_COLOR.test(color || "")) {
    wrap.classList.add("is-mine");
    wrap.style.setProperty("--lock-color", color);
  } else {
    wrap.classList.remove("is-mine");
    wrap.style.removeProperty("--lock-color");
  }
}

async function renderComments(pageId, canComment = true) {
  const section = $("#comments-root");
  if (!section) return;
  const list = el("div", { class: "comments-list" });
  const input = el("textarea", { class: "input", rows: 2, placeholder: "Escribe un comentario… (Enter para enviar)" });
  const load = async () => {
    const items = await api(`/pages/${pageId}/comments`);
    list.replaceChildren(
      ...items.map((comment) =>
        el(
          "div",
          { class: "comment" },
          el(
            "div",
            { class: "comment-head" },
            el("strong", {}, comment.user_name || "Usuario"),
            el("span", { class: "muted small" }, formatDate(comment.created_at)),
            comment.user_id === state.user.id && canComment
              ? el(
                  "button",
                  {
                    class: "link-btn small",
                    onclick: async () => {
                      await api(`/comments/${comment.id}`, { method: "DELETE" });
                      load();
                    },
                  },
                  "Eliminar",
                )
              : null,
          ),
          el("div", { class: "comment-body" }, comment.body),
        ),
      ),
    );
  };
  const send = async () => {
    const body = input.value.trim();
    if (!body) return;
    try {
      await api(`/pages/${pageId}/comments`, { method: "POST", body: { body } });
      input.value = "";
      await load();
    } catch (err) {
      toast(err.message, "error");
    }
  };
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      send();
    }
  });
  section.replaceChildren(
    el("h3", {}, "Comentarios"),
    list,
    canComment
      ? el("div", { class: "comment-compose" }, input, el("button", { class: "btn primary small", onclick: send }, "Comentar"))
      : el("p", { class: "muted small comment-readonly" }, "Solo puedes leer los comentarios de esta página."),
  );
  try {
    await load();
  } catch (err) {
    toast(err.message, "error");
  }
}

async function updatePage(page, changes, reload = false) {
  try {
    const updated = await api(`/pages/${page.id}`, { method: "PATCH", body: changes });
    const entry = state.pages.find((p) => p.id === page.id);
    if (entry) Object.assign(entry, { title: updated.title, icon: updated.icon });
    if (state.current?.id === page.id) Object.assign(state.current, updated);
    renderSidebar();
    if (reload) return openPage(page.id);
    renderTopbar();
  } catch (err) {
    toast(err.message, "error");
  }
}

function pickIcon(page) {
  openModal({
    title: "Icono de la página",
    width: 400,
    content: el(
      "div",
      {},
      el(
        "div",
        { class: "emoji-grid" },
        ...EMOJIS.map((emoji) =>
          el("button", { class: "emoji-btn", onclick: () => { closeModal(); updatePage(page, { icon: emoji }, true); } }, emoji),
        ),
      ),
      el(
        "div",
        { class: "modal-actions" },
        el("button", { class: "btn", onclick: () => { closeModal(); updatePage(page, { icon: null }, true); } }, "Quitar icono"),
      ),
    ),
  });
}

function pickCover(page) {
  openModal({
    title: "Portada",
    width: 380,
    content: el(
      "div",
      {},
      el(
        "div",
        { class: "swatches" },
        ...COVERS.map(([cls, label]) =>
          el("button", { class: `swatch ${cls}`, title: label, onclick: () => { closeModal(); updatePage(page, { cover: cls }, true); } }),
        ),
      ),
      el(
        "div",
        { class: "modal-actions" },
        el("button", { class: "btn", onclick: () => { closeModal(); updatePage(page, { cover: null }, true); } }, "Quitar portada"),
      ),
    ),
  });
}

async function toggleFavorite(page) {
  try {
    const value = !page.is_favorite;
    await api(`/pages/${page.id}/favorite`, { method: "POST", body: { value } });
    page.is_favorite = value;
    const entry = state.pages.find((p) => p.id === page.id);
    if (entry) entry.is_favorite = value;
    renderTopbar();
    renderSidebar();
  } catch (err) {
    toast(err.message, "error");
  }
}

function pageMenu(event, page) {
  const rect = event.currentTarget.getBoundingClientRect();
  const canWrite = state.canWrite;
  contextMenu(rect.left, rect.bottom + 4, [
    { label: "Cambiar portada", icon: "🖼️", disabled: !canWrite, onClick: () => pickCover(page) },
    { label: "Compartir…", icon: "🔒", onClick: () => openShare(page) },
    { label: "Mover a…", icon: "📂", disabled: !canWrite || page.kind === "row", onClick: () => openMoveModal(page) },
    {
      label: "Duplicar",
      icon: "⧉",
      disabled: page.kind === "row" ? !canEditPage(state.pagesById[page.parent_id]) : !canDuplicate(state.pagesById[page.id] || page),
      onClick: () => duplicatePage(page),
    },
    { label: "Copiar enlace", icon: "🔗", onClick: () => copyLink(page) },
    { label: "Exportar a Markdown", icon: "⬇️", onClick: () => downloadMarkdown(page) },
    { separator: true },
    { label: "Enviar a la papelera", icon: "🗑", danger: true, disabled: !canWrite, onClick: () => archivePage(page) },
  ]);
}

function copyLink(page) {
  // URL limpia absoluta (/p/<slug>-<uuid32>); el id basta para abrirla aunque cambie el título.
  const url = page ? `${location.origin}${pagePath(page)}` : location.href;
  navigator.clipboard
    ?.writeText(url)
    .then(() => toast("Enlace copiado"))
    .catch(() => toast("No se pudo copiar el enlace", "error"));
}

function downloadMarkdown(page) {
  const link = el("a", { href: `/api/pages/${page.id}/export`, download: "" });
  document.body.append(link);
  link.click();
  link.remove();
}

async function duplicatePage(page) {
  try {
    const copy = await api(`/pages/${page.id}/duplicate`, { method: "POST" });
    await refreshPages();
    navigate(pagePath(copy));
  } catch (err) {
    toast(err.message, "error");
  }
}

async function archivePage(page) {
  try {
    await api(`/pages/${page.id}/archive`, { method: "POST" });
    toast("Página movida a la papelera");
    const parent = page.parent_id && state.pagesById[page.parent_id];
    await refreshPages();
    navigate(parent ? pagePath(parent) : homePath());
  } catch (err) {
    toast(err.message, "error");
  }
}

async function restorePage(page) {
  try {
    await api(`/pages/${page.id}/restore`, { method: "POST" });
    await refreshPages();
    await openPage(page.id);
  } catch (err) {
    toast(err.message, "error");
  }
}

async function createPage({ kind = "page", parent_id = null } = {}) {
  try {
    // Título vacío: «Sin título» es solo el placeholder (no texto real que luego haya que borrar).
    const page = await api(`/workspaces/${state.workspace.id}/pages`, {
      method: "POST",
      body: { kind, parent_id, title: "" },
    });
    if (parent_id) {
      state.expanded.add(parent_id);
      saveExpanded();
    }
    await refreshPages();
    navigate(pagePath(page));
  } catch (err) {
    toast(err.message, "error");
  }
}

function openMoveModal(page) {
  const excluded = new Set([page.id]);
  const collect = (id) => {
    for (const p of state.pages) {
      if (p.parent_id === id && !excluded.has(p.id)) {
        excluded.add(p.id);
        collect(p.id);
      }
    }
  };
  collect(page.id);
  const depth = (p) => {
    let level = 0;
    let parent = p.parent_id;
    while (parent && state.pagesById[parent]) {
      level += 1;
      parent = state.pagesById[parent].parent_id;
    }
    return level;
  };
  const move = async (parentId) => {
    try {
      await api(`/pages/${page.id}`, { method: "PATCH", body: { parent_id: parentId } });
      closeModal();
      await refreshPages();
      await openPage(page.id);
    } catch (err) {
      toast(err.message, "error");
    }
  };
  // Solo destinos donde el usuario puede editar (el servidor lo vuelve a comprobar).
  const candidates = state.pages.filter((p) => p.kind === "page" && !excluded.has(p.id) && canEditPage(p));
  openModal({
    title: "Mover a…",
    width: 460,
    content: el(
      "div",
      { class: "move-list" },
      canWriteWorkspace()
        ? el("button", { class: "move-item", onclick: () => move(null) }, "⬆️ Nivel superior del espacio de trabajo")
        : null,
      ...candidates.map((p) =>
        el(
          "button",
          { class: "move-item", style: { paddingLeft: `${12 + depth(p) * 16}px` }, onclick: () => move(p.id) },
          `${iconFor(p)} ${p.title || "Sin título"}`,
        ),
      ),
    ),
  });
}

async function openTrash() {
  openSeq += 1;
  flushEditor();
  stopCollab();
  state.current = null;
  setDocumentTitle();
  state.editor = null;
  state.dbView = null;
  renderSidebar();
  $("#topbar").replaceChildren(
    el("nav", { class: "crumbs", "aria-label": "Ruta" }, el("span", { class: "crumb current", "aria-current": "page" }, "🗑️ Papelera")),
  );
  let items;
  try {
    items = await api(`/workspaces/${state.workspace.id}/trash`);
  } catch (err) {
    toast(err.message, "error");
    return;
  }
  const list = items.length
    ? el(
        "div",
        { class: "trash-list" },
        ...items.map((item) =>
          el(
            "div",
            { class: "trash-item" },
            el("span", { class: "tree-icon" }, iconFor(item)),
            el("span", { class: "trash-title" }, item.title || "Sin título"),
            el("span", { class: "muted small" }, formatDate(item.archived_at)),
            el("button", { class: "btn small", disabled: item.level === "edit" ? null : true, onclick: () => restoreFromTrash(item.id) }, "Restaurar"),
            el("button", { class: "btn danger small", disabled: item.level === "edit" ? null : true, onclick: () => deleteForever(item) }, "Eliminar"),
          ),
        ),
      )
    : el("p", { class: "muted" }, "La papelera está vacía.");
  $("#content").replaceChildren(el("div", { class: "page-body trash" }, el("h1", { class: "page-heading" }, "Papelera"), list));
}

async function restoreFromTrash(id) {
  try {
    await api(`/pages/${id}/restore`, { method: "POST" });
    await refreshPages();
    openTrash();
  } catch (err) {
    toast(err.message, "error");
  }
}

async function deleteForever(item) {
  const ok = await confirmDialog(`¿Eliminar «${item.title || "Sin título"}» para siempre? Esta acción no se puede deshacer.`, {
    confirmText: "Eliminar",
    danger: true,
  });
  if (!ok) return;
  try {
    await api(`/pages/${item.id}`, { method: "DELETE" });
    await refreshPages();
    openTrash();
  } catch (err) {
    toast(err.message, "error");
  }
}

// --- Búsqueda (Ctrl+K) -------------------------------------------------------------------------
// Contrato v2 del backend: categorías pages / sections / content, recientes y favoritos con q vacío
// e índice de la página («En esta página» sin consulta). Todo el texto se pinta con nodos de texto y
// <mark> creados con el(): nunca innerHTML.
const SEARCH_MIN = 2;
const BLOCK_ID = /^[0-9a-f-]{36}$/i;
const SEARCH_FILTER_KEY = "searchFilter";
const SEARCH_MORE_STEP = 25;
const SEARCH_FILTERS = [
  ["all", "Todo"],
  ["pages", "Páginas"],
  ["sections", "Secciones"],
  ["content", "Contenido"],
];
const SEARCH_GROUPS = { pages: "Páginas", sections: "Secciones", content: "Contenido", recent: "Recientes", favorites: "Favoritos" };
const RELATIVE = new Intl.RelativeTimeFormat("es", { numeric: "auto" });

// Trozos [{text, hit}] → nodos de texto y <mark>.
function marked(parts, fallback = "") {
  if (!Array.isArray(parts) || !parts.length) return [fallback];
  return parts.map((part) => (part.hit ? el("mark", { class: "search-hit" }, part.text) : part.text));
}

function timeAgo(value) {
  const date = new Date(String(value || "").replace(/(\.\d{3})\d+/, "$1"));
  if (Number.isNaN(date.getTime())) return "";
  const seconds = Math.round((date.getTime() - Date.now()) / 1000);
  const steps = [
    [60, "second"],
    [3600, "minute", 60],
    [86400, "hour", 3600],
    [2592000, "day", 86400],
    [31536000, "month", 2592000],
    [Infinity, "year", 31536000],
  ];
  const abs = Math.abs(seconds);
  if (abs < 45) return "ahora mismo";
  for (const [limit, unit, size = 1] of steps) {
    if (abs < limit) return RELATIVE.format(Math.round(seconds / size), unit);
  }
  return "";
}

function clip(text, max = 28) {
  const value = String(text || "").trim() || "Sin título";
  return value.length > max ? `${value.slice(0, max - 1)}…` : value;
}

// Ruta truncada: «Raíz › … › Padre › Página».
function crumbText(titles) {
  const list = titles.map((title) => clip(title));
  const shown = list.length > 3 ? [list[0], "…", ...list.slice(-2)] : list;
  return shown.join(" › ");
}

function blockPath(pageId, blockId) {
  return pagePath(state.pagesById[pageId] || { id: pageId }, BLOCK_ID.test(blockId || "") ? blockId : null);
}

// Lleva la vista al bloque indicado (abre en memoria los alternares cerrados que lo ocultan) y lo destaca.
function revealBlock(blockId) {
  const editor = state.editor;
  if (!editor || !BLOCK_ID.test(blockId || "")) return;
  const block = editor.find(blockId);
  if (!block) return;
  let ancestor = block.parent_block_id ? editor.find(block.parent_block_id) : null;
  let reopened = false;
  while (ancestor) {
    if (ancestor.type === "toggle" && ancestor.props?.open !== true) {
      ancestor.props = { ...(ancestor.props || {}), open: true };
      reopened = true;
    }
    ancestor = ancestor.parent_block_id ? editor.find(ancestor.parent_block_id) : null;
  }
  if (reopened) editor.render();
  requestAnimationFrame(() => {
    const node = document.querySelector(`#blocks-root [data-block="${blockId}"]`);
    if (!node) return;
    node.scrollIntoView({ block: "center", behavior: "smooth" });
    const target = node.querySelector(":scope > .block-row") || node;
    target.classList.remove("search-flash");
    void target.offsetWidth; // reinicia la animación si ya estaba aplicada
    target.classList.add("search-flash");
    setTimeout(() => target.classList.remove("search-flash"), 2600);
  });
}

function openSearch() {
  const workspaceId = state.workspace.id;
  const herePage = state.current && state.editor ? state.current : null;
  const savedFilter = sessionStorage.getItem(SEARCH_FILTER_KEY);
  let filter = SEARCH_FILTERS.some(([key]) => key === savedFilter) ? savedFilter : "all";
  let here = false;
  let view = null; // última respuesta pintada (con las listas ampliadas por «Ver más»)
  let entries = []; // opciones navegables: { node, kind, pageId, blockId, cat }
  let active = 0;
  let requestId = 0;
  let optionSeq = 0;

  const listId = `search-list-${Date.now()}`;
  const input = el("input", {
    class: "input search-input",
    placeholder: "Buscar páginas, secciones y contenido…",
    maxlength: 100,
    autocomplete: "off",
    spellcheck: "false",
    role: "combobox",
    "aria-label": "Buscar",
    "aria-expanded": "true",
    "aria-controls": listId,
    "aria-autocomplete": "list",
  });
  const chips = el("div", { class: "search-chips", role: "radiogroup", "aria-label": "Filtrar resultados" });
  const hereBox = el("input", { type: "checkbox", class: "search-here-box" });
  const hereToggle = herePage
    ? el(
        "label",
        { class: "search-here", title: "Buscar solo en la página abierta (Alt+P)" },
        hereBox,
        el("span", {}, "En esta página"),
      )
    : null;
  const status = el("div", { class: "search-status muted small", "aria-live": "polite", role: "status" });
  const hint = el(
    "div",
    { class: "search-hint muted small" },
    el("code", {}, '"frase"'), " exacta · ",
    el("code", {}, "#"), " solo secciones · ",
    el("code", {}, "/"), " solo páginas · ",
    el("kbd", {}, "Tab"), " filtro · ",
    el("kbd", {}, "Ctrl"), "+", el("kbd", {}, "Enter"), " pestaña nueva",
  );
  const results = el("div", { class: "search-results", role: "listbox", id: listId, "aria-label": "Resultados" });

  const effectiveFilter = () => (here && filter === "pages" ? "all" : filter);

  const drawChips = () => {
    const totals = view?.mode === "search" ? view.totals : null;
    const capped = view?.capped || {};
    const shown = view?.query?.type || effectiveFilter();
    const hadFocus = chips.contains(document.activeElement); // al repintar se conserva el foco del teclado
    chips.replaceChildren(
      ...SEARCH_FILTERS.map(([key, label]) => {
        const disabled = here && key === "pages";
        let count = null;
        if (totals && !disabled) {
          const cats = key === "all" ? ["pages", "sections", "content"] : [key];
          const relevant = cats.filter((cat) => shown === "all" || shown === cat);
          if (relevant.length) {
            const sum = relevant.reduce((acc, cat) => acc + (totals[cat] || 0), 0);
            count = `${sum}${relevant.some((cat) => capped[cat]) ? "+" : ""}`;
          }
        }
        return el(
          "button",
          {
            type: "button",
            class: `search-chip${shown === key ? " active" : ""}`,
            role: "radio",
            "aria-checked": shown === key ? "true" : "false",
            tabindex: shown === key ? "0" : "-1",
            disabled: disabled ? true : null,
            "data-filter": key,
            onclick: () => setFilter(key),
            onkeydown: (event) => {
              if (event.key === "ArrowRight" || event.key === "ArrowLeft") {
                event.preventDefault();
                cycleFilter(event.key === "ArrowRight" ? 1 : -1);
                chips.querySelector(".search-chip.active")?.focus();
              }
            },
          },
          label,
          count !== null ? el("span", { class: "search-chip-count" }, count) : null,
        );
      }),
    );
    if (hadFocus) chips.querySelector(".search-chip.active")?.focus();
  };

  const setFilter = (key, refocus = true) => {
    if (here && key === "pages") return;
    filter = key;
    sessionStorage.setItem(SEARCH_FILTER_KEY, key);
    drawChips();
    runSearch(true);
    if (refocus) input.focus();
  };
  const cycleFilter = (step) => {
    const keys = SEARCH_FILTERS.map(([key]) => key).filter((key) => !(here && key === "pages"));
    const index = keys.indexOf(effectiveFilter());
    setFilter(keys[(index + step + keys.length) % keys.length], false);
  };
  const setHere = (value) => {
    here = !!value && !!herePage;
    hereBox.checked = here;
    hereToggle?.classList.toggle("on", here);
    drawChips();
    runSearch(true);
  };
  hereBox.addEventListener("change", () => {
    setHere(hereBox.checked);
    input.focus();
  });

  const go = (entry, newTab = false) => {
    if (!entry) return;
    if (entry.kind === "more") {
      loadMore(entry.cat);
      return;
    }
    const { pageId, blockId } = entry;
    if (newTab) {
      openInNewTab(blockPath(pageId, blockId));
      return;
    }
    closeModal();
    if (blockId && state.current?.id === pageId && state.editor) {
      revealBlock(blockId);
      return;
    }
    state.reveal = blockId ? { page: pageId, block: blockId } : null;
    goPage(pageId);
  };

  const setActive = (index, scroll = true) => {
    if (!entries.length) {
      input.removeAttribute("aria-activedescendant");
      return;
    }
    active = Math.max(0, Math.min(index, entries.length - 1));
    entries.forEach((entry, i) => {
      entry.node.classList.toggle("active", i === active);
      entry.node.setAttribute("aria-selected", i === active ? "true" : "false");
    });
    input.setAttribute("aria-activedescendant", entries[active].node.id);
    if (scroll) entries[active].node.scrollIntoView({ block: "nearest" });
  };

  const option = (node, entry) => {
    const index = entries.length;
    node.id = `${listId}-o${++optionSeq}`;
    node.setAttribute("role", "option");
    node.setAttribute("aria-selected", "false");
    node.addEventListener("mousedown", (event) => event.preventDefault()); // conserva el foco en el input
    node.addEventListener("click", (event) => go(entries[index], event.ctrlKey || event.metaKey));
    node.addEventListener("auxclick", (event) => event.button === 1 && entry.kind !== "more" && go(entries[index], true));
    node.addEventListener("mousemove", () => active !== index && setActive(index, false));
    entries.push({ ...entry, node });
    return node;
  };

  const pageOption = (page, cat) => {
    const meta = [];
    if (page.kind !== "page") meta.push(kindLabel(page.kind));
    if (page.path?.length) meta.push(crumbText(page.path.map((p) => p.title)));
    const ago = timeAgo(page.updated_at);
    if (ago) meta.push(`editado ${ago}`);
    return option(
      el(
        "div",
        { class: "search-item search-page" },
        el("span", { class: "search-icon" }, iconFor(page)),
        el(
          "span",
          { class: "search-main" },
          el("span", { class: "search-title" }, marked(page.title_segments, page.title || "Sin título")),
          meta.length ? el("span", { class: "search-meta" }, meta.join(" · ")) : null,
        ),
        page.fuzzy ? el("span", { class: "search-badge", title: "El título se parece a lo buscado" }, "coincidencia aproximada") : null,
        page.is_favorite ? el("span", { class: "search-star", title: "Favorito", "aria-label": "Favorito" }, "★") : null,
      ),
      { kind: "page", pageId: page.id, cat },
    );
  };

  // «📗 Página › Sección superior» (en contenido el icono ya va a la izquierda).
  const placeText = (item, { headings = 2, icon = true } = {}) => {
    const tail = (item.heading_path || []).map((h) => h.text || "Sin título").slice(-headings);
    const page = clip(item.page_title, 40);
    const head = icon ? `${item.page_icon || iconFor({ kind: item.page_kind })} ${page}` : page;
    return [head, ...tail.map((t) => clip(t, 32))].join(" › ");
  };

  const sectionOption = (item, outline = false) => {
    const label = item.kind === "toggle" ? "▸" : `H${item.level}`;
    return option(
      el(
        "div",
        { class: `search-item search-section${outline ? ` outline lvl-${item.level || 0}` : ""}` },
        el("span", { class: `search-level lvl-${item.level || "t"}`, "aria-hidden": "true" }, label),
        el(
          "span",
          { class: "search-main" },
          el("span", { class: "search-title" }, marked(item.text_segments, item.text || "Sin título")),
          outline ? null : el("span", { class: "search-meta" }, placeText(item)),
        ),
      ),
      { kind: "block", pageId: item.page_id, blockId: item.block_id, cat: "sections" },
    );
  };

  const contentOption = (item) =>
    option(
      el(
        "div",
        { class: "search-item search-content" },
        el("span", { class: "search-icon" }, item.page_icon || iconFor({ kind: item.page_kind })),
        el(
          "span",
          { class: "search-main" },
          el("span", { class: "search-meta search-meta-top" }, placeText(item, { headings: 1, icon: false })),
          el("span", { class: "search-snippet-text" }, marked(item.snippet?.segments)),
        ),
      ),
      { kind: "block", pageId: item.page_id, blockId: item.block_id, cat: "content" },
    );

  const group = (cat, title, nodes, { total = null, capped = false, more = false, moreCat = cat } = {}) => {
    const headId = `${listId}-${cat}`;
    const children = [
      el(
        "div",
        { class: "search-group-head", id: headId, role: "presentation" },
        el("span", {}, title),
        total !== null ? el("span", { class: "search-count" }, `${total}${capped ? "+" : ""}`) : null,
      ),
      ...nodes,
    ];
    if (more) {
      children.push(
        option(el("div", { class: "search-item search-more" }, `Ver más ${title.toLowerCase()}…`), { kind: "more", cat: moreCat }),
      );
    }
    return el("div", { class: "search-group", role: "group", "aria-labelledby": headId }, ...children);
  };

  const emptyMessage = (text, detail = "") =>
    el("div", { class: "search-empty", role: "presentation" }, el("div", {}, text), detail ? el("div", { class: "muted small" }, detail) : null);

  const suggestion = () => {
    const query = view?.query || {};
    if (query.phrases?.length) return "Prueba sin comillas o con menos palabras.";
    if (query.operator) return `Quita el prefijo «${query.operator}» para buscar en todo.`;
    if (here) return "Desactiva «En esta página» para buscar en todo el espacio.";
    if ((query.words || []).length > 1) return "Prueba con menos palabras.";
    if (filter !== "all") return "Prueba con el filtro «Todo».";
    return "Revisa la ortografía o prueba con otra palabra.";
  };

  const render = (keep = null) => {
    entries = [];
    optionSeq = 0;
    drawChips();
    const nodes = [];
    if (!view) {
      results.replaceChildren();
      return;
    }
    if (view.mode === "recent") {
      const tooShort = input.value.trim().length > 0;
      status.textContent = tooShort ? `Escribe al menos ${SEARCH_MIN} caracteres` : "Recientes y favoritos";
      if (view.recent.length) nodes.push(group("recent", SEARCH_GROUPS.recent, view.recent.map((p) => pageOption(p, "recent"))));
      if (view.favorites.length) nodes.push(group("favorites", SEARCH_GROUPS.favorites, view.favorites.map((p) => pageOption(p, "favorites"))));
      if (!nodes.length) nodes.push(emptyMessage("Aún no hay páginas recientes."));
    } else if (view.mode === "outline") {
      const total = view.totals.sections;
      status.textContent = input.value.trim()
        ? `Escribe al menos ${SEARCH_MIN} caracteres`
        : `${total} ${total === 1 ? "sección" : "secciones"} en esta página`;
      if (view.sections.length) {
        nodes.push(
          group("outline", "En esta página", view.sections.map((s) => sectionOption(s, true)), {
            total,
            more: view.has_more.sections,
            moreCat: "sections",
          }),
        );
      } else nodes.push(emptyMessage("Esta página no tiene títulos.", "Escribe para buscar en su contenido."));
    } else {
      const { totals, capped, has_more: more } = view;
      const sum = totals.pages + totals.sections + totals.content;
      const plus = Object.values(capped).some(Boolean) ? "+" : "";
      status.textContent = sum ? `${sum}${plus} ${sum === 1 ? "resultado" : "resultados"}` : "Sin resultados";
      if (view.pages.length) {
        nodes.push(group("pages", SEARCH_GROUPS.pages, view.pages.map((p) => pageOption(p, "pages")), { total: totals.pages, more: more.pages }));
      }
      if (view.sections.length) {
        nodes.push(group("sections", SEARCH_GROUPS.sections, view.sections.map((s) => sectionOption(s)), { total: totals.sections, capped: capped.sections, more: more.sections }));
      }
      if (view.content.length) {
        nodes.push(group("content", SEARCH_GROUPS.content, view.content.map(contentOption), { total: totals.content, capped: capped.content, more: more.content }));
      }
      if (!nodes.length) nodes.push(emptyMessage(`Sin resultados para «${input.value.trim()}».`, suggestion()));
    }
    results.replaceChildren(...nodes);
    results.classList.remove("is-loading");
    results.dataset.q = view.query?.q ?? "";
    let index = 0;
    if (keep) {
      const found = entries.findIndex((entry) => entry.cat === keep.cat && entry.kind !== "more");
      if (found >= 0) index = Math.min(found + keep.offset, entries.length - 1);
    }
    setActive(index, !!keep);
  };

  const request = (params) => {
    const search = new URLSearchParams({ q: input.value.trim(), ...params });
    if (here && herePage) search.set("page_id", herePage.id);
    return api(`/workspaces/${workspaceId}/search?${search}`);
  };

  const doSearch = async () => {
    const mine = ++requestId;
    const q = input.value.trim();
    if (q.length >= SEARCH_MIN) {
      status.textContent = "Buscando…";
      results.classList.add("is-loading");
    }
    try {
      const data = await request({ type: effectiveFilter() });
      if (mine !== requestId) return; // llegó una respuesta de una búsqueda anterior
      view = data;
      render();
    } catch (err) {
      if (mine !== requestId) return;
      results.classList.remove("is-loading");
      status.textContent = "No se pudo buscar";
      toast(err.message, "error");
    }
  };
  const debounced = debounce(doSearch, 180);
  function runSearch(now = false) {
    if (now) {
      requestId += 1;
      doSearch();
    } else debounced();
  }

  async function loadMore(cat) {
    if (!view) return;
    const mine = requestId;
    const offset = view[cat].length;
    status.textContent = "Cargando…";
    try {
      const data = await request({ type: cat, offset, limit: SEARCH_MORE_STEP });
      if (mine !== requestId || !view) return;
      view[cat] = [...view[cat], ...data[cat]];
      view.has_more = { ...view.has_more, [cat]: data.has_more[cat] };
      const keepCat = view.mode === "outline" ? "sections" : cat;
      render({ cat: keepCat, offset });
    } catch (err) {
      if (mine === requestId) toast(err.message, "error");
    }
  }

  input.addEventListener("input", () => {
    if (input.value.trim().length >= SEARCH_MIN) {
      status.textContent = "Buscando…";
      results.classList.add("is-loading");
    }
    runSearch();
  });
  input.addEventListener("keydown", (event) => {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      setActive(active + 1);
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      setActive(active - 1);
    } else if (event.key === "Home" && event.ctrlKey) {
      event.preventDefault();
      setActive(0);
    } else if (event.key === "End" && event.ctrlKey) {
      event.preventDefault();
      setActive(entries.length - 1);
    } else if (event.key === "Enter") {
      event.preventDefault();
      if (event.isComposing) return;
      go(entries[active], event.ctrlKey || event.metaKey);
    } else if (event.key === "Tab") {
      event.preventDefault();
      cycleFilter(event.shiftKey ? -1 : 1);
    } else if (event.altKey && !event.ctrlKey && event.key.toLowerCase() === "p" && herePage) {
      event.preventDefault();
      setHere(!here);
    }
  });

  openModal({
    title: "Buscar",
    width: 680,
    content: el(
      "div",
      { class: "search-dialog" },
      input,
      el("div", { class: "search-bar" }, chips, hereToggle),
      hint,
      status,
      results,
    ),
  });
  drawChips();
  runSearch(true);
  setTimeout(() => input.focus(), 0);
}

function workspaceMenu(event) {
  const rect = event.currentTarget.getBoundingClientRect();
  contextMenu(rect.left, rect.bottom + 4, [
    { heading: "Espacios de trabajo" },
    ...state.workspaces.map((ws) => ({
      label: ws.name,
      icon: "🏢",
      active: ws.id === state.workspace.id,
      onClick: () => switchWorkspace(ws.id),
    })),
    { separator: true },
    { label: "Nuevo espacio de trabajo", icon: "＋", onClick: () => createWorkspace() },
    { label: "Miembros y permisos", icon: "👥", onClick: () => openMembers() },
  ]);
}

async function switchWorkspace(id) {
  const ws = state.workspaces.find((w) => w.id === id);
  if (!ws) return;
  flushEditor();
  stopCollab();
  state.workspace = ws;
  localStorage.setItem("workspace", id);
  state.expanded = loadExpanded();
  state.current = null;
  state.editor = null;
  state.dbView = null;
  try {
    await refreshPages();
    history.replaceState(null, "", HOME_PATH);
    await route();
  } catch (err) {
    toast(err.message, "error");
  }
}

async function createWorkspace() {
  const name = await promptDialog("Nombre del espacio de trabajo", "Mi espacio");
  if (!name) return;
  try {
    const ws = await api("/workspaces", { method: "POST", body: { name } });
    state.workspaces.push(ws);
    await switchWorkspace(ws.id);
  } catch (err) {
    toast(err.message, "error");
  }
}

async function openMembers() {
  const panel = membersPanel(state.workspace);
  openModal({ title: "Miembros y permisos", width: 540, content: panel.node });
  await panel.init();
}

// Contenido de «Miembros» (pestaña «Espacio de trabajo» del diálogo Compartir).
function membersPanel(ws) {
  const isOwner = ws.role === "owner";
  const list = el("div", { class: "member-list" });
  const nameInput = el("input", { class: "input", value: ws.name, maxlength: 80, disabled: isOwner ? null : true });
  const emailInput = el("input", { class: "input", type: "email", placeholder: "correo@ejemplo.com" });
  const roleSelect = el("select", { class: "input" }, el("option", { value: "editor" }, "Puede editar"), el("option", { value: "viewer" }, "Lector (ver y comentar)"));

  const load = async () => {
    const members = await api(`/workspaces/${ws.id}/members`);
    list.replaceChildren(
      ...members.map((member) =>
        el(
          "div",
          { class: "member-row" },
          el("div", { class: "member-avatar" }, (member.name || "?").charAt(0).toUpperCase()),
          el("div", { class: "grow" }, el("div", {}, member.name), el("div", { class: "muted small" }, member.email)),
          el("span", { class: "chip chip-gray" }, roleLabel(member.role)),
          isOwner && member.role !== "owner"
            ? el(
                "button",
                {
                  class: "icon-btn",
                  title: "Quitar del espacio",
                  onclick: async () => {
                    try {
                      await api(`/workspaces/${ws.id}/members/${member.id}`, { method: "DELETE" });
                      load();
                    } catch (err) {
                      toast(err.message, "error");
                    }
                  },
                },
                "✕",
              )
            : null,
        ),
      ),
    );
  };

  const saveName = async () => {
    try {
      const updated = await api(`/workspaces/${ws.id}`, { method: "PATCH", body: { name: nameInput.value.trim() } });
      ws.name = updated.name;
      const entry = state.workspaces.find((w) => w.id === ws.id);
      if (entry) entry.name = updated.name;
      renderSidebar();
      toast("Nombre actualizado");
    } catch (err) {
      toast(err.message, "error");
    }
  };

  const invite = async () => {
    const email = emailInput.value.trim();
    if (!email) return;
    try {
      await api(`/workspaces/${ws.id}/members`, { method: "POST", body: { email, role: roleSelect.value } });
      emailInput.value = "";
      toast("Miembro añadido");
      load();
    } catch (err) {
      toast(err.message, "error");
    }
  };

  const linkBox = isOwner ? el("div", { class: "invite-link" }) : null;

  const node = el(
    "div",
    {},
    el("label", { class: "field" }, "Nombre del espacio de trabajo"),
    el("div", { class: "row-gap" }, nameInput, isOwner ? el("button", { class: "btn small", onclick: saveName }, "Guardar") : null),
    el("h4", {}, "Miembros"),
    list,
    isOwner
      ? el("div", { class: "invite" }, emailInput, roleSelect, el("button", { class: "btn primary small", onclick: invite }, "Invitar"))
      : el("p", { class: "muted small" }, "Solo el propietario puede invitar miembros."),
    isOwner ? el("p", { class: "muted small" }, "La persona invitada debe tener una cuenta registrada.") : null,
    linkBox,
  );
  const init = async () => {
    try {
      await load();
      if (linkBox) await renderInviteLink(linkBox, ws);
    } catch (err) {
      toast(err.message, "error");
    }
  };
  return { node, init };
}

// --- Compartir: permisos de la página + miembros del espacio --------------------------------------
const INHERIT = "inherit";

async function openShare(page) {
  const ws = state.workspace;
  const pagePanel = el("div", { class: "share-panel", role: "tabpanel" });
  const members = membersPanel(ws);
  const wsPanel = el("div", { class: "share-panel", role: "tabpanel", hidden: true }, members.node);
  let membersLoaded = false;
  const tabs = [
    { id: "page", label: "Esta página", panel: pagePanel },
    { id: "workspace", label: "Espacio de trabajo", panel: wsPanel },
  ];
  const buttons = tabs.map((tab, index) =>
    el(
      "button",
      {
        class: `share-tab${index === 0 ? " active" : ""}`,
        role: "tab",
        "aria-selected": index === 0 ? "true" : "false",
        onclick: async () => {
          buttons.forEach((b, i) => {
            b.classList.toggle("active", i === index);
            b.setAttribute("aria-selected", i === index ? "true" : "false");
            tabs[i].panel.hidden = i !== index;
          });
          if (tab.id === "workspace" && !membersLoaded) {
            membersLoaded = true;
            await members.init();
          }
        },
      },
      tab.label,
    ),
  );
  openModal({
    title: `Compartir «${page.title || "Sin título"}»`,
    width: 600,
    content: el("div", { class: "share-dialog" }, el("div", { class: "share-tabs", role: "tablist" }, ...buttons), pagePanel, wsPanel),
  });
  await renderPagePermissions(pagePanel, page);
}

function sourceText(member) {
  if (member.source === "owner") return "Propietario del espacio: acceso completo siempre";
  if (member.source === "own") return "Permiso propio de esta página";
  if (member.source === "inherited") {
    const from = member.inherited_from;
    return from?.id ? `Heredado de «${from.title || "Sin título"}»` : "Heredado de una página superior";
  }
  return `Según su rol en el espacio (${member.role === "viewer" ? "Lector: puede ver y comentar" : roleLabel(member.role)})`;
}

async function renderPagePermissions(box, page) {
  box.replaceChildren(el("p", { class: "muted small" }, "Cargando permisos…"));
  let data;
  try {
    data = await api(`/pages/${page.id}/permissions`);
  } catch (err) {
    box.replaceChildren(el("p", { class: "muted" }, err.message));
    return;
  }
  const apply = async (request) => {
    try {
      data = await request();
      paint();
      await refreshPages().catch(() => {});
      if (state.current?.id === page.id) {
        state.current.custom_permissions = data.own_permissions > 0;
        renderTopbar();
      }
    } catch (err) {
      toast(err.message, "error");
      paint();
    }
  };
  const paint = () => {
    if (!data.can_manage) {
      const me = data.members[0];
      box.replaceChildren(
        ...[
          el("p", {}, "Tu nivel en esta página: ", el("strong", {}, me ? levelLabel(me.level) : "—")),
          me ? el("p", { class: "muted small" }, sourceText(me)) : null,
          el("p", { class: "muted small share-note" }, "Solo el propietario del espacio puede cambiar los permisos de las páginas."),
        ].filter(Boolean),
      );
      return;
    }
    const isRow = data.kind === "row";
    const rows = data.members.map((member) => {
      const fixed = member.role === "owner" || isRow;
      const select = el(
        "select",
        {
          class: "input level-select",
          "aria-label": `Nivel de ${member.name} en esta página`,
          disabled: fixed ? true : null,
          onchange: (event) => {
            const value = event.target.value;
            const path = `/pages/${page.id}/permissions/${member.user_id}`;
            apply(() => (value === INHERIT ? api(path, { method: "DELETE" }) : api(path, { method: "PUT", body: { level: value } })));
          },
        },
        el("option", { value: INHERIT, selected: !member.explicit }, "Heredar"),
        ...["none", "view", "comment", "edit"].map((level) =>
          el("option", { value: level, selected: member.explicit === level }, levelLabel(level)),
        ),
      );
      const lowered = member.role !== "owner" && LEVEL_RANK[member.level] < LEVEL_RANK[member.workspace_level];
      const raised = member.role !== "owner" && LEVEL_RANK[member.level] > LEVEL_RANK[member.workspace_level];
      return el(
        "div",
        { class: "member-row perm-row" },
        el("div", { class: "member-avatar" }, (member.name || "?").charAt(0).toUpperCase()),
        el(
          "div",
          { class: "grow" },
          el("div", {}, member.name, " ", el("span", { class: "chip chip-gray" }, roleLabel(member.role))),
          el("div", { class: "muted small" }, member.email),
          el(
            "div",
            { class: "small perm-effective" },
            el("span", { class: `level-chip level-${member.level}` }, levelLabel(member.level)),
            " ",
            el("span", { class: "muted" }, sourceText(member)),
            lowered ? el("span", { class: "perm-flag" }, " · restringido") : null,
            raised ? el("span", { class: "perm-flag up" }, " · ampliado") : null,
          ),
        ),
        member.role === "owner" ? el("span", { class: "muted small" }, "Siempre") : select,
      );
    });
    // replaceChildren no ignora null (lo pintaría como texto «null»): se filtran los vacíos.
    box.replaceChildren(
      ...[
        data.restricted
          ? el("div", { class: "perm-warning" }, "🔒 Página restringida: algunos miembros tienen menos acceso del que les da su rol en el espacio. Los cambios también se aplican a sus subpáginas (salvo las que tengan permisos propios).")
          : el("p", { class: "muted small" }, "Los niveles se heredan de la página superior o del rol en el espacio. Un nivel propio se aplica a esta página y a sus subpáginas."),
        isRow ? el("p", { class: "muted small" }, "Las filas heredan los permisos de su base de datos; cámbialos en la base de datos.") : null,
        el("div", { class: "member-list" }, ...rows),
        el(
          "div",
          { class: "modal-actions" },
          el(
            "button",
            {
              class: "btn small",
              disabled: data.own_permissions ? null : true,
              title: "Quita todos los permisos propios de esta página para que vuelva a heredar",
              onclick: () => apply(() => api(`/pages/${page.id}/permissions/reset`, { method: "POST" })),
            },
            "Restablecer a heredado",
          ),
        ),
      ].filter(Boolean),
    );
  };
  paint();
}

async function copyText(text, input) {
  try {
    if (!navigator.clipboard) throw new Error("sin portapapeles");
    await navigator.clipboard.writeText(text);
    toast("Enlace copiado");
  } catch {
    input?.select();
    if (document.execCommand("copy")) toast("Enlace copiado");
    else toast("No se pudo copiar; selecciona el enlace y cópialo a mano", "error");
  }
}

// Enlace de invitación (solo propietario). El servidor guarda el hash del token, así que la URL
// completa solo se conoce al crearla; se recuerda en esta pestaña para poder copiarla de nuevo.
async function renderInviteLink(box, ws) {
  const { invite } = await api(`/workspaces/${ws.id}/invite-link`);
  const url = invite ? sessionStorage.getItem(`inviteUrl:${invite.id}`) : null;
  const roleSelect = el(
    "select",
    { class: "input" },
    el("option", { value: "editor", selected: invite?.role !== "viewer" }, "Puede editar"),
    el("option", { value: "viewer", selected: invite?.role === "viewer" }, "Lector (ver y comentar)"),
  );
  const expirySelect = el(
    "select",
    { class: "input" },
    el("option", { value: "" }, "Sin caducidad"),
    el("option", { value: "1" }, "Caduca en 1 día"),
    el("option", { value: "7" }, "Caduca en 7 días"),
    el("option", { value: "30" }, "Caduca en 30 días"),
  );
  const create = async () => {
    try {
      const days = expirySelect.value ? Number(expirySelect.value) : null;
      const created = await api(`/workspaces/${ws.id}/invite-link`, {
        method: "POST",
        body: { role: roleSelect.value, expires_in_days: days },
      });
      const fullUrl = `${location.origin}${created.path}`;
      sessionStorage.setItem(`inviteUrl:${created.id}`, fullUrl);
      await renderInviteLink(box, ws);
      toast(invite ? "Enlace regenerado; el anterior ya no funciona" : "Enlace creado");
    } catch (err) {
      toast(err.message, "error");
    }
  };
  const revoke = async () => {
    try {
      await api(`/workspaces/${ws.id}/invite-link`, { method: "DELETE" });
      if (invite) sessionStorage.removeItem(`inviteUrl:${invite.id}`);
      await renderInviteLink(box, ws);
      toast("Enlace revocado");
    } catch (err) {
      toast(err.message, "error");
    }
  };
  const status = invite
    ? `Enlace activo · ${roleLabel(invite.role)} · ${invite.expires_at ? `caduca el ${formatDate(invite.expires_at)}` : "sin caducidad"}`
    : "No hay ningún enlace activo.";
  let urlRow = null;
  if (invite && url) {
    const urlInput = el("input", { class: "input", readonly: true, value: url, onfocus: (event) => event.target.select() });
    urlRow = el("div", { class: "invite" }, urlInput, el("button", { class: "btn primary small", onclick: () => copyText(url, urlInput) }, "Copiar enlace"));
  } else if (invite) {
    urlRow = el("p", { class: "muted small" }, "Por seguridad el enlace solo se muestra al crearlo. Regenéralo para obtener uno nuevo.");
  }
  box.replaceChildren(
    el("h4", {}, "Enlace de invitación"),
    el("p", { class: "muted small" }, "Cualquiera con el enlace y una cuenta podrá unirse a este espacio con el rol elegido."),
    el("p", { class: "small" }, status),
    ...(urlRow ? [urlRow] : []),
    el(
      "div",
      { class: "invite" },
      roleSelect,
      expirySelect,
      el("button", { class: "btn small", onclick: create, title: invite ? "Crea un enlace nuevo e invalida el actual" : null }, invite ? "Regenerar" : "Crear enlace"),
      invite ? el("button", { class: "btn danger small", onclick: revoke }, "Revocar") : null,
    ),
  );
}

async function logout() {
  try {
    await api("/auth/logout", { method: "POST" });
  } catch {
    // La sesión se limpia en el cliente aunque falle la petición.
  }
  renderAuth();
}

captureInvite();
boot();
