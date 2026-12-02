import { api } from "./api.js";
import { el, toast, contextMenu, promptDialog, confirmDialog, formatDate, openModal, closeModal } from "./ui.js";

export const PROPERTY_TYPES = [
  ["text", "Texto"],
  ["number", "Número"],
  ["select", "Selección"],
  ["multi_select", "Selección múltiple"],
  ["date", "Fecha"],
  ["checkbox", "Casilla"],
  ["url", "URL"],
  ["email", "Correo"],
  ["created_time", "Fecha de creación"],
  ["last_edited_time", "Última edición"],
];
const TYPE_LABEL = Object.fromEntries([["title", "Título"], ...PROPERTY_TYPES]);
const VIEW_TYPES = [
  ["table", "Tabla"],
  ["board", "Tablero"],
  ["list", "Lista"],
  ["gallery", "Galería"],
];
const VIEW_ICON = { table: "▦", board: "▥", list: "☰", gallery: "▣" };
const COLORS = ["gray", "blue", "green", "red", "yellow", "purple", "orange", "pink"];
const NO_VALUE_OPS = new Set(["is_empty", "is_not_empty"]);
const OPERATORS = {
  text: [["contains", "contiene"], ["not_contains", "no contiene"], ["equals", "es"], ["not_equals", "no es"], ["is_empty", "está vacío"], ["is_not_empty", "no está vacío"]],
  number: [["equals", "="], ["not_equals", "≠"], ["gt", ">"], ["lt", "<"], ["is_empty", "está vacío"], ["is_not_empty", "no está vacío"]],
  select: [["equals", "es"], ["not_equals", "no es"], ["is_empty", "está vacío"], ["is_not_empty", "no está vacío"]],
  multi_select: [["contains", "contiene"], ["not_contains", "no contiene"], ["is_empty", "está vacío"], ["is_not_empty", "no está vacío"]],
  date: [["equals", "es"], ["gt", "después de"], ["lt", "antes de"], ["is_empty", "está vacío"], ["is_not_empty", "no está vacío"]],
  checkbox: [["equals", "es"]],
};

const newId = (prefix) => `${prefix}-${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`;

function operatorsFor(prop) {
  if (prop.type === "created_time" || prop.type === "last_edited_time") return OPERATORS.date;
  return OPERATORS[prop.type] || OPERATORS.text;
}

function optionOf(prop, id) {
  return (prop.options || []).find((option) => option.id === id);
}

function chip(option) {
  return el("span", { class: `chip chip-${option.color}` }, option.name);
}

export function rowValues(row, defs) {
  const values = { ...(row.properties || {}) };
  for (const prop of defs) {
    if (prop.type === "title") values[prop.id] = row.title;
    else if (prop.type === "created_time") values[prop.id] = row.created_at;
    else if (prop.type === "last_edited_time") values[prop.id] = row.updated_at;
  }
  return values;
}

function displayValue(prop, value) {
  if (value === null || value === undefined || value === "" || (Array.isArray(value) && !value.length)) return null;
  switch (prop.type) {
    case "checkbox":
      return value ? "☑" : "☐";
    case "select": {
      const option = optionOf(prop, value);
      return option ? chip(option) : null;
    }
    case "multi_select":
      return el("span", { class: "chips" }, ...value.map((id) => {
        const option = optionOf(prop, id);
        return option ? chip(option) : null;
      }));
    case "created_time":
    case "last_edited_time":
      return formatDate(value);
    default:
      return String(value);
  }
}

function multiCell(prop, value, readonly, onSave) {
  const selected = Array.isArray(value) ? value : [];
  const wrap = el("div", { class: "chips" });
  for (const id of selected) {
    const option = optionOf(prop, id);
    if (!option) continue;
    wrap.append(
      el(
        "span",
        { class: `chip chip-${option.color}` },
        option.name,
        readonly ? null : el("button", { class: "chip-x", onclick: () => onSave(selected.filter((x) => x !== id)) }, "×"),
      ),
    );
  }
  if (!readonly) {
    const add = el(
      "select",
      { class: "chip-add", onchange: (event) => event.target.value && onSave([...selected, event.target.value]) },
      el("option", { value: "" }, "+"),
      ...(prop.options || []).filter((o) => !selected.includes(o.id)).map((o) => el("option", { value: o.id }, o.name)),
    );
    wrap.append(add);
  }
  return wrap;
}

export function renderCell(prop, row, editable, onSave) {
  const value = row.properties?.[prop.id] ?? null;
  const readonly = !editable;
  switch (prop.type) {
    case "number":
      return el("input", {
        class: "cell-input num",
        type: "number",
        step: "any",
        value: value ?? "",
        disabled: readonly ? true : null,
        onchange: (event) => onSave(event.target.value === "" ? null : Number(event.target.value)),
      });
    case "checkbox":
      return el("input", {
        class: "cell-check",
        type: "checkbox",
        checked: !!value,
        disabled: readonly ? true : null,
        onchange: (event) => onSave(event.target.checked),
      });
    case "select":
      return el(
        "select",
        {
          class: `cell-select${optionOf(prop, value) ? ` chip-${optionOf(prop, value).color}` : ""}`,
          disabled: readonly ? true : null,
          onchange: (event) => onSave(event.target.value || null),
        },
        el("option", { value: "" }, "—"),
        ...(prop.options || []).map((o) => el("option", { value: o.id, selected: o.id === value }, o.name)),
      );
    case "multi_select":
      return multiCell(prop, value, readonly, onSave);
    case "date":
      return el("input", {
        class: "cell-input",
        type: "date",
        value: value ?? "",
        disabled: readonly ? true : null,
        onchange: (event) => onSave(event.target.value || null),
      });
    case "url":
    case "email":
    case "text":
      return el("input", {
        class: "cell-input",
        type: prop.type === "text" ? "text" : prop.type,
        value: value ?? "",
        placeholder: "Vacío",
        disabled: readonly ? true : null,
        onchange: (event) => onSave(event.target.value.trim() || null),
      });
    case "created_time":
    case "last_edited_time":
      return el("span", { class: "muted cell-static" }, formatDate(value));
    default:
      return el("span", {}, value === null ? "" : String(value));
  }
}

export async function saveRowProperty(rowId, propId, value) {
  return api(`/rows/${rowId}`, { method: "PATCH", body: { properties: { [propId]: value } } });
}

export function renderPropertyPanel(container, page, defs, editable) {
  const row = { ...page, properties: rowValues(page, defs) };
  const rows = defs
    .filter((prop) => prop.type !== "title")
    .map((prop) =>
      el(
        "div",
        { class: "prop-row" },
        el("div", { class: "prop-name" }, prop.name),
        el(
          "div",
          { class: "prop-value" },
          renderCell(prop, row, editable, async (value) => {
            try {
              const updated = await saveRowProperty(page.id, prop.id, value);
              row.properties = rowValues({ ...page, ...updated }, defs);
            } catch (err) {
              toast(err.message, "error");
            }
          }),
        ),
      ),
    );
  container.replaceChildren(el("div", { class: "prop-panel" }, ...rows));
}

export class DatabaseView {
  constructor(container, pageId, { editable, onOpenRow }) {
    this.container = container;
    this.pageId = pageId;
    this.editable = editable;
    this.onOpenRow = onOpenRow;
    this.db = null;
    this.view = null;
    this.viewId = null;
    this.rows = [];
    this.dragId = null;
    container.classList.add("database");
    this.load();
  }

  get defs() {
    return this.db.props_def;
  }

  get titleProp() {
    return this.defs.find((p) => p.type === "title");
  }

  get hiddenIds() {
    return new Set(this.view?.hidden || []);
  }

  visibleProps() {
    return this.defs.filter((p) => p.type !== "title" && !this.hiddenIds.has(p.id));
  }

  groupProp() {
    const configured = this.view?.group_by && this.defs.find((p) => p.id === this.view.group_by);
    if (configured && configured.type === "select") return configured;
    return this.defs.find((p) => p.type === "select") || null;
  }

  async load() {
    try {
      const query = this.viewId ? `?view_id=${encodeURIComponent(this.viewId)}` : "";
      const data = await api(`/databases/${this.pageId}/rows${query}`);
      this.db = data.database;
      this.view = data.view;
      this.viewId = data.view?.id ?? null;
      this.rows = data.rows;
      this.render();
    } catch (err) {
      toast(err.message, "error");
    }
  }

  render() {
    let body;
    if (this.view?.type === "board") body = this.renderBoard();
    else if (this.view?.type === "list") body = this.renderList();
    else if (this.view?.type === "gallery") body = this.renderGallery();
    else body = this.renderTable();
    this.container.replaceChildren(this.renderToolbar(), body);
  }

  renderToolbar() {
    const tabs = el(
      "div",
      { class: "db-tabs" },
      ...this.db.views.map((v) =>
        el(
          "button",
          {
            class: `db-tab${v.id === this.viewId ? " active" : ""}`,
            onclick: () => {
              this.viewId = v.id;
              this.load();
            },
          },
          `${VIEW_ICON[v.type] || "▦"} ${v.name}`,
        ),
      ),
      this.editable ? el("button", { class: "db-tab add", title: "Nueva vista", onclick: () => this.newView() }, "+") : null,
    );
    const filters = this.view.filters?.length || 0;
    const sorts = this.view.sorts?.length || 0;
    const actions = el(
      "div",
      { class: "db-actions" },
      el("button", { class: "btn small", onclick: () => this.openFilters() }, `Filtros y orden${filters + sorts ? ` · ${filters + sorts}` : ""}`),
      el("button", { class: "btn small", onclick: () => this.openProperties() }, "Propiedades"),
      el("button", { class: "btn small", title: "Opciones de la vista", onclick: (event) => this.viewMenu(event, this.view) }, "⋯"),
      this.editable ? el("button", { class: "btn primary small", onclick: () => this.addRow() }, "+ Nuevo") : null,
    );
    return el("div", { class: "db-bar" }, tabs, actions);
  }

  renderTable() {
    const props = this.visibleProps();
    const head = el(
      "tr",
      {},
      el("th", { class: "col-title", onclick: (event) => this.propMenu(event, this.titleProp) }, this.titleProp.name, " ▾"),
      ...props.map((prop) => el("th", { onclick: (event) => this.propMenu(event, prop) }, prop.name, " ▾")),
      el("th", { class: "col-add", title: "Añadir propiedad", onclick: () => this.addProperty() }, "+"),
    );
    const body = this.rows.map((row) =>
      el(
        "tr",
        { class: "db-row" },
        el(
          "td",
          { class: "cell-title" },
          el("input", {
            class: "title-input",
            value: row.title,
            placeholder: "Sin título",
            disabled: this.editable ? null : true,
            onchange: (event) => this.saveTitle(row, event.target.value),
          }),
          el("button", { class: "open-row", title: "Abrir página", onclick: () => this.onOpenRow(row.id) }, "↗"),
        ),
        ...props.map((prop) => el("td", { class: "cell" }, renderCell(prop, row, this.editable, (value) => this.saveProp(row, prop, value)))),
        el("td", {}),
      ),
    );
    return el(
      "div",
      { class: "db-scroll" },
      el("table", { class: "db-table" }, el("thead", {}, head), el("tbody", {}, ...body)),
      this.rows.length ? null : el("div", { class: "db-empty muted" }, "Todavía no hay filas. Pulsa «+ Nuevo» para añadir una."),
    );
  }

  renderBoard() {
    const group = this.groupProp();
    if (!group) {
      return el("div", { class: "db-empty muted" }, "Añade una propiedad de tipo Selección para agrupar las tarjetas en el tablero.");
    }
    const columns = [...(group.options || []), { id: null, name: "Sin valor", color: "gray" }];
    return el(
      "div",
      { class: "board" },
      ...columns.map((option) => {
        const cards = this.rows.filter((row) => (row.properties?.[group.id] || null) === option.id);
        return el(
          "div",
          {
            class: "board-col",
            ondragover: (event) => event.preventDefault(),
            ondrop: (event) => this.dropCard(event, group, option.id),
          },
          el("div", { class: "board-col-head" }, chip(option), el("span", { class: "muted" }, String(cards.length))),
          ...cards.map((row) => this.renderCard(row, group)),
          this.editable ? el("button", { class: "add-card", onclick: () => this.addRow({ [group.id]: option.id }) }, "+ Nuevo") : null,
        );
      }),
    );
  }

  renderCard(row, group = null) {
    const props = this.visibleProps().filter((p) => p.id !== group?.id).slice(0, 4);
    return el(
      "div",
      {
        class: "card",
        draggable: this.editable && group ? "true" : null,
        ondragstart: (event) => {
          this.dragId = row.id;
          event.dataTransfer.effectAllowed = "move";
          event.dataTransfer.setData("text/plain", row.id);
        },
        onclick: () => this.onOpenRow(row.id),
      },
      el("div", { class: "card-title" }, row.title || "Sin título"),
      ...props.map((prop) => {
        const shown = displayValue(prop, row.properties?.[prop.id]);
        return shown ? el("div", { class: "card-prop" }, el("span", { class: "card-label" }, prop.name), shown) : null;
      }),
    );
  }

  renderList() {
    const props = this.visibleProps().slice(0, 3);
    return el(
      "div",
      { class: "db-list" },
      ...this.rows.map((row) =>
        el(
          "div",
          { class: "list-row", onclick: () => this.onOpenRow(row.id) },
          el("span", { class: "list-title" }, `${row.icon || "📄"} ${row.title || "Sin título"}`),
          el(
            "span",
            { class: "list-props" },
            ...props.map((prop) => {
              const shown = displayValue(prop, row.properties?.[prop.id]);
              return shown ? el("span", { class: "list-prop" }, shown) : null;
            }),
          ),
        ),
      ),
    );
  }

  renderGallery() {
    return el("div", { class: "gallery" }, ...this.rows.map((row) => this.renderCard(row)));
  }

  dropCard(event, group, optionId) {
    event.preventDefault();
    const id = this.dragId;
    this.dragId = null;
    const row = this.rows.find((r) => r.id === id);
    if (!row || (row.properties?.[group.id] || null) === optionId) return;
    this.saveProp(row, group, optionId);
  }

  async saveTitle(row, title) {
    if (title === row.title) return;
    try {
      const updated = await api(`/rows/${row.id}`, { method: "PATCH", body: { title } });
      Object.assign(row, updated);
    } catch (err) {
      toast(err.message, "error");
    }
  }

  async saveProp(row, prop, value) {
    try {
      const updated = await saveRowProperty(row.id, prop.id, value);
      Object.assign(row, updated);
      if (this.view.type !== "table") this.render();
    } catch (err) {
      toast(err.message, "error");
      this.render();
    }
  }

  async addRow(initial = {}) {
    try {
      const row = await api(`/databases/${this.pageId}/rows`, { method: "POST", body: { title: "", properties: initial } });
      this.onOpenRow(row.id);
    } catch (err) {
      toast(err.message, "error");
    }
  }

  async saveViews(views) {
    try {
      await api(`/databases/${this.pageId}`, { method: "PATCH", body: { views } });
      await this.load();
    } catch (err) {
      toast(err.message, "error");
    }
  }

  saveView(changes) {
    return this.saveViews(this.db.views.map((v) => (v.id === this.view.id ? { ...v, ...changes } : v)));
  }

  async saveDefinition(props_def) {
    try {
      await api(`/databases/${this.pageId}`, { method: "PATCH", body: { props_def } });
      await this.load();
    } catch (err) {
      toast(err.message, "error");
    }
  }

  viewMenu(event, view) {
    const rect = event.currentTarget.getBoundingClientRect();
    const items = [
      {
        label: "Renombrar",
        icon: "✎",
        onClick: async () => {
          const name = await promptDialog("Nombre de la vista", view.name);
          if (name) this.saveViews(this.db.views.map((v) => (v.id === view.id ? { ...v, name } : v)));
        },
      },
      { heading: "Mostrar como" },
      ...VIEW_TYPES.map(([type, label]) => ({
        label,
        icon: VIEW_ICON[type],
        active: view.type === type,
        onClick: () => {
          const group = type === "board" ? view.group_by || this.groupProp()?.id || null : view.group_by;
          this.saveViews(this.db.views.map((v) => (v.id === view.id ? { ...v, type, group_by: group } : v)));
        },
      })),
      { separator: true },
      {
        label: "Eliminar vista",
        icon: "🗑",
        danger: true,
        disabled: this.db.views.length <= 1,
        onClick: async () => {
          if (!(await confirmDialog(`¿Eliminar la vista «${view.name}»?`, { confirmText: "Eliminar", danger: true }))) return;
          this.viewId = null;
          this.saveViews(this.db.views.filter((v) => v.id !== view.id));
        },
      },
    ];
    contextMenu(rect.left, rect.bottom + 4, items);
  }

  newView() {
    promptDialog("Nombre de la nueva vista", "Nueva vista").then((name) => {
      if (!name) return;
      openModal({
        title: "Tipo de vista",
        width: 420,
        content: el(
          "div",
          { class: "type-grid" },
          ...VIEW_TYPES.map(([type, label]) =>
            el(
              "button",
              {
                class: "type-btn",
                onclick: () => {
                  closeModal();
                  const view = {
                    id: newId("view"),
                    name,
                    type,
                    filters: [],
                    sorts: [],
                    group_by: type === "board" ? this.groupProp()?.id || null : null,
                    hidden: [],
                  };
                  this.viewId = view.id;
                  this.saveViews([...this.db.views, view]);
                },
              },
              `${VIEW_ICON[type]} ${label}`,
            ),
          ),
        ),
      });
    });
  }

  openFilters() {
    const draft = {
      filters: structuredClone(this.view.filters || []),
      sorts: structuredClone(this.view.sorts || []),
    };
    const filterList = el("div", { class: "fl-list" });
    const sortList = el("div", { class: "fl-list" });
    const drawFilters = () => {
      filterList.replaceChildren(
        ...(draft.filters.length
          ? draft.filters.map((filter, index) => this.filterEditor(filter, index, draft, drawFilters))
          : [el("div", { class: "muted small" }, "Sin filtros")]),
      );
    };
    const drawSorts = () => {
      sortList.replaceChildren(
        ...(draft.sorts.length
          ? draft.sorts.map((sort, index) => this.sortEditor(sort, index, draft, drawSorts))
          : [el("div", { class: "muted small" }, "Sin orden personalizado")]),
      );
    };
    const body = el(
      "div",
      {},
      el(
        "div",
        { class: "section-title" },
        "Filtros",
        el("button", { class: "link-btn", onclick: () => { draft.filters.push({ property: this.defs[0].id, op: "contains", value: "" }); drawFilters(); } }, "+ Añadir filtro"),
      ),
      filterList,
      el(
        "div",
        { class: "section-title" },
        "Orden",
        el("button", { class: "link-btn", onclick: () => { draft.sorts.push({ property: this.defs[0].id, direction: "asc" }); drawSorts(); } }, "+ Añadir orden"),
      ),
      sortList,
      el(
        "div",
        { class: "modal-actions" },
        el("button", { class: "btn", onclick: () => closeModal() }, "Cancelar"),
        el("button", {
          class: "btn primary",
          onclick: async () => {
            closeModal();
            await this.saveView({ filters: draft.filters, sorts: draft.sorts });
          },
        }, "Aplicar"),
      ),
    );
    openModal({ title: "Filtros y orden", content: body, width: 600 });
    drawFilters();
    drawSorts();
  }

  filterEditor(filter, index, draft, redraw) {
    const prop = this.defs.find((p) => p.id === filter.property) || this.defs[0];
    filter.property = prop.id;
    const ops = operatorsFor(prop);
    if (!ops.some(([op]) => op === filter.op)) filter.op = ops[0][0];
    const propSelect = el(
      "select",
      { class: "input", onchange: (event) => { filter.property = event.target.value; filter.value = null; redraw(); } },
      ...this.defs.map((d) => el("option", { value: d.id, selected: d.id === prop.id }, d.name)),
    );
    const opSelect = el(
      "select",
      { class: "input", onchange: (event) => { filter.op = event.target.value; redraw(); } },
      ...ops.map(([op, label]) => el("option", { value: op, selected: op === filter.op }, label)),
    );
    const value = NO_VALUE_OPS.has(filter.op) ? null : this.valueControl(prop, filter);
    return el(
      "div",
      { class: "fl-row" },
      propSelect,
      opSelect,
      value,
      el("button", { class: "icon-btn", title: "Quitar", onclick: () => { draft.filters.splice(index, 1); redraw(); } }, "✕"),
    );
  }

  valueControl(prop, filter) {
    const set = (value) => { filter.value = value; };
    if (prop.type === "checkbox") {
      if (typeof filter.value !== "boolean") filter.value = true;
      return el(
        "select",
        { class: "input", onchange: (event) => set(event.target.value === "true") },
        el("option", { value: "true", selected: filter.value === true }, "Sí"),
        el("option", { value: "false", selected: filter.value === false }, "No"),
      );
    }
    if (prop.type === "select" || prop.type === "multi_select") {
      return el(
        "select",
        { class: "input", onchange: (event) => set(event.target.value) },
        el("option", { value: "" }, "—"),
        ...(prop.options || []).map((o) => el("option", { value: o.id, selected: o.id === filter.value }, o.name)),
      );
    }
    if (prop.type === "number") {
      return el("input", { class: "input", type: "number", value: filter.value ?? "", oninput: (event) => set(event.target.value === "" ? "" : Number(event.target.value)) });
    }
    if (prop.type === "date" || prop.type === "created_time" || prop.type === "last_edited_time") {
      return el("input", { class: "input", type: "date", value: filter.value ?? "", onchange: (event) => set(event.target.value) });
    }
    return el("input", { class: "input", placeholder: "Valor", value: filter.value ?? "", oninput: (event) => set(event.target.value) });
  }

  sortEditor(sort, index, draft, redraw) {
    const select = el(
      "select",
      { class: "input", onchange: (event) => { sort.property = event.target.value; } },
      ...this.defs.map((d) => el("option", { value: d.id, selected: d.id === sort.property }, d.name)),
    );
    const direction = el(
      "select",
      { class: "input", onchange: (event) => { sort.direction = event.target.value; } },
      el("option", { value: "asc", selected: sort.direction !== "desc" }, "Ascendente"),
      el("option", { value: "desc", selected: sort.direction === "desc" }, "Descendente"),
    );
    return el(
      "div",
      { class: "fl-row" },
      select,
      direction,
      el("button", { class: "icon-btn", title: "Quitar", onclick: () => { draft.sorts.splice(index, 1); redraw(); } }, "✕"),
    );
  }

  openProperties() {
    const hidden = new Set(this.view.hidden || []);
    const list = el(
      "div",
      { class: "prop-list" },
      ...this.defs.map((prop) =>
        el(
          "label",
          { class: "prop-toggle" },
          el("input", {
            type: "checkbox",
            checked: !hidden.has(prop.id),
            disabled: prop.type === "title" ? true : null,
            onchange: (event) => {
              if (event.target.checked) hidden.delete(prop.id);
              else hidden.add(prop.id);
            },
          }),
          el("span", {}, prop.name),
          el("span", { class: "muted small" }, TYPE_LABEL[prop.type] || prop.type),
        ),
      ),
    );
    const body = el(
      "div",
      {},
      list,
      el(
        "div",
        { class: "modal-actions" },
        this.editable ? el("button", { class: "btn", onclick: () => this.addProperty() }, "+ Nueva propiedad") : null,
        el("button", { class: "btn primary", onclick: async () => { closeModal(); await this.saveView({ hidden: [...hidden] }); } }, "Listo"),
      ),
    );
    openModal({ title: "Propiedades", content: body, width: 420 });
  }

  propMenu(event, prop) {
    const rect = event.currentTarget.getBoundingClientRect();
    const items = [
      { label: "Ordenar A → Z", icon: "↑", onClick: () => this.saveView({ sorts: [{ property: prop.id, direction: "asc" }] }) },
      { label: "Ordenar Z → A", icon: "↓", onClick: () => this.saveView({ sorts: [{ property: prop.id, direction: "desc" }] }) },
    ];
    if (prop.type !== "title") {
      items.push({ label: "Ocultar", icon: "👁", onClick: () => this.saveView({ hidden: [...(this.view.hidden || []), prop.id] }) });
    }
    items.push({
      label: "Renombrar",
      icon: "✎",
      onClick: async () => {
        const name = await promptDialog("Nombre de la propiedad", prop.name);
        if (name) this.saveDefinition(this.defs.map((p) => (p.id === prop.id ? { ...p, name } : p)));
      },
    });
    if (prop.type === "select" || prop.type === "multi_select") {
      items.push({ label: "Editar opciones", icon: "☰", onClick: () => this.editOptions(prop) });
    }
    if (prop.type !== "title") {
      items.push(
        { separator: true },
        {
          label: "Eliminar propiedad",
          icon: "🗑",
          danger: true,
          onClick: async () => {
            if (!(await confirmDialog(`¿Eliminar «${prop.name}» y todos sus valores?`, { confirmText: "Eliminar", danger: true }))) return;
            this.saveDefinition(this.defs.filter((p) => p.id !== prop.id));
          },
        },
      );
    }
    contextMenu(rect.left, rect.bottom + 4, items);
  }

  addProperty() {
    promptDialog("Nombre de la propiedad", "Nueva propiedad").then((name) => {
      if (!name) return;
      openModal({
        title: "Tipo de propiedad",
        width: 420,
        content: el(
          "div",
          { class: "type-grid" },
          ...PROPERTY_TYPES.map(([type, label]) =>
            el(
              "button",
              {
                class: "type-btn",
                onclick: () => {
                  closeModal();
                  const prop = { id: newId("p"), name, type };
                  if (type === "select" || type === "multi_select") {
                    prop.options = [{ id: newId("o"), name: "Opción 1", color: "blue" }];
                  }
                  this.saveDefinition([...this.defs, prop]);
                },
              },
              label,
            ),
          ),
        ),
      });
    });
  }

  editOptions(prop) {
    const options = structuredClone(prop.options || []);
    const list = el("div", { class: "opt-list" });
    const draw = () => {
      list.replaceChildren(
        ...options.map((option, index) =>
          el(
            "div",
            { class: "opt-row" },
            el("input", { class: "input", value: option.name, oninput: (event) => { option.name = event.target.value; } }),
            el(
              "select",
              { class: "input", onchange: (event) => { option.color = event.target.value; } },
              ...COLORS.map((c) => el("option", { value: c, selected: c === option.color }, c)),
            ),
            el("button", { class: "icon-btn", title: "Quitar", onclick: () => { options.splice(index, 1); draw(); } }, "✕"),
          ),
        ),
      );
    };
    draw();
    const body = el(
      "div",
      {},
      list,
      el("button", { class: "link-btn", onclick: () => { options.push({ id: newId("o"), name: "Nueva opción", color: "gray" }); draw(); } }, "+ Añadir opción"),
      el(
        "div",
        { class: "modal-actions" },
        el("button", { class: "btn", onclick: () => closeModal() }, "Cancelar"),
        el("button", {
          class: "btn primary",
          onclick: () => {
            closeModal();
            this.saveDefinition(this.defs.map((p) => (p.id === prop.id ? { ...p, options } : p)));
          },
        }, "Guardar"),
      ),
    );
    openModal({ title: `Opciones de «${prop.name}»`, content: body, width: 460 });
  }
}
