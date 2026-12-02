export function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") {
      node.className = value;
    } else if (key === "style" && typeof value === "object") {
      Object.assign(node.style, value);
    } else if (key.startsWith("on") && typeof value === "function") {
      node.addEventListener(key.slice(2), value);
    } else if (key === "value" || key === "checked" || key === "selected") {
      node[key] = value;
    } else {
      node.setAttribute(key, value === true ? "" : String(value));
    }
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

export const $ = (selector, scope = document) => scope.querySelector(selector);

export function escapeHtml(text) {
  return String(text ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function debounce(fn, ms = 400) {
  let timer;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), ms);
  };
}

export function formatDate(value) {
  if (!value) return "";
  const iso = String(value).replace(/(\.\d{3})\d+/, "$1");
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleString("es", { dateStyle: "medium", timeStyle: "short" });
}

export function toast(message, kind = "info", { actionLabel, onAction, duration = 3500 } = {}) {
  const container = document.getElementById("toasts") || document.body.appendChild(el("div", { id: "toasts" }));
  const item = el("div", { class: `toast ${kind}` }, el("span", {}, message));
  if (actionLabel) {
    item.append(
      el(
        "button",
        {
          class: "toast-action",
          onclick: () => {
            item.remove();
            onAction?.();
          },
        },
        actionLabel,
      ),
    );
  }
  container.append(item);
  setTimeout(() => item.remove(), duration);
}

export const EMOJIS = [
  "📄", "📝", "📚", "📌", "💡", "🎯", "🚀", "⭐", "🔥", "✅", "📅", "📊", "🧠", "💼", "🏠", "🛒",
  "🎨", "🎵", "🍕", "✈️", "💰", "🧪", "🔧", "📁", "🗂️", "🌱", "❤️", "🐶", "🌍", "🏆", "🧩", "📷",
];

let activeModal = null;

export function openModal({ title = "", content, width = 480, onClose } = {}) {
  closeModal();
  const panel = el(
    "div",
    { class: "modal", style: { width: `${width}px` } },
    el(
      "div",
      { class: "modal-head" },
      el("h3", {}, title),
      el("button", { class: "icon-btn", title: "Cerrar", onclick: () => closeModal() }, "✕"),
    ),
    el("div", { class: "modal-body" }, content),
  );
  const backdrop = el("div", { class: "modal-backdrop" }, panel);
  backdrop.addEventListener("mousedown", (event) => {
    if (event.target === backdrop) closeModal();
  });
  document.body.append(backdrop);
  activeModal = { backdrop, onClose };
  return { close: closeModal, body: panel.querySelector(".modal-body") };
}

export function closeModal() {
  if (!activeModal) return;
  const { backdrop, onClose } = activeModal;
  activeModal = null;
  backdrop.remove();
  onClose?.();
}

export function confirmDialog(message, { confirmText = "Aceptar", danger = false } = {}) {
  return new Promise((resolve) => {
    let answered = false;
    const answer = (value) => {
      answered = true;
      closeModal();
      resolve(value);
    };
    const content = el(
      "div",
      {},
      el("p", { class: "muted" }, message),
      el(
        "div",
        { class: "modal-actions" },
        el("button", { class: "btn", onclick: () => answer(false) }, "Cancelar"),
        el("button", { class: danger ? "btn danger" : "btn primary", onclick: () => answer(true) }, confirmText),
      ),
    );
    openModal({ title: "Confirmar", content, width: 380, onClose: () => !answered && resolve(false) });
  });
}

export function promptDialog(label, value = "", { placeholder = "" } = {}) {
  return new Promise((resolve) => {
    let answered = false;
    const input = el("input", { class: "input", value, placeholder });
    const answer = (result) => {
      answered = true;
      closeModal();
      resolve(result);
    };
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter") answer(input.value.trim() || null);
    });
    const content = el(
      "div",
      {},
      input,
      el(
        "div",
        { class: "modal-actions" },
        el("button", { class: "btn", onclick: () => answer(null) }, "Cancelar"),
        el("button", { class: "btn primary", onclick: () => answer(input.value.trim() || null) }, "Aceptar"),
      ),
    );
    openModal({ title: label, content, width: 420, onClose: () => !answered && resolve(null) });
    setTimeout(() => {
      input.focus();
      input.select();
    }, 0);
  });
}

let activeMenu = null;

function onOutsideMenu(event) {
  if (activeMenu && !activeMenu.contains(event.target)) closeContextMenu();
}

export function closeContextMenu() {
  if (!activeMenu) return;
  activeMenu.remove();
  activeMenu = null;
  document.removeEventListener("mousedown", onOutsideMenu, true);
}

export function contextMenu(x, y, items) {
  closeContextMenu();
  const menu = el("div", { class: "menu" });
  for (const item of items) {
    if (item.separator) {
      menu.append(el("div", { class: "menu-sep" }));
    } else if (item.heading) {
      menu.append(el("div", { class: "menu-heading" }, item.heading));
    } else if (item.href && !item.disabled) {
      // Enlace real: clic normal lo resuelve el router (SPA); Ctrl/Cmd/medio abre pestaña nueva.
      menu.append(
        el(
          "a",
          {
            class: `menu-item${item.active ? " active" : ""}`,
            href: item.href,
            title: item.title || null,
            onclick: () => closeContextMenu(),
          },
          el("span", { class: "menu-icon" }, item.icon || ""),
          el("span", { class: "menu-label" }, item.label),
        ),
      );
    } else {
      menu.append(
        el(
          "button",
          {
            class: `menu-item${item.danger ? " danger" : ""}${item.active ? " active" : ""}`,
            disabled: item.disabled ? true : null,
            onclick: () => {
              closeContextMenu();
              item.onClick?.();
            },
          },
          el("span", { class: "menu-icon" }, item.icon || ""),
          el("span", { class: "menu-label" }, item.label),
        ),
      );
    }
  }
  document.body.append(menu);
  menu.style.left = `${x}px`;
  menu.style.top = `${y}px`;
  const rect = menu.getBoundingClientRect();
  if (rect.right > innerWidth) menu.style.left = `${Math.max(8, innerWidth - rect.width - 8)}px`;
  if (rect.bottom > innerHeight) menu.style.top = `${Math.max(8, innerHeight - rect.height - 8)}px`;
  activeMenu = menu;
  document.addEventListener("mousedown", onOutsideMenu, true);
  return menu;
}

document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  if (activeMenu) closeContextMenu();
  else if (activeModal) closeModal();
});
