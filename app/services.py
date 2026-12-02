import json
import uuid
from datetime import date

from fastapi import HTTPException
from psycopg.types.json import Jsonb

from .permissions import redact_block
from .sanitizer import COLOR_NAMES, html_to_markdown, sanitize_html

BLOCK_TYPES = {
    "paragraph", "heading_1", "heading_2", "heading_3", "bulleted_list", "numbered_list",
    "to_do", "toggle", "quote", "callout", "code", "divider", "image", "file", "bookmark",
    "child_page",
}
PROPERTY_TYPES = {
    "title", "text", "number", "select", "multi_select", "date", "checkbox", "url", "email",
    "created_time", "last_edited_time",
}
COMPUTED_TYPES = {"title", "created_time", "last_edited_time"}
OPTION_TYPES = {"select", "multi_select"}
VIEW_TYPES = {"table", "board", "list", "gallery"}
FILTER_OPS = {"equals", "not_equals", "contains", "not_contains", "is_empty", "is_not_empty", "gt", "lt"}
SAFE_URL_PREFIXES = ("http://", "https://", "/api/files/")
# Bloques que admiten color de texto (props.color) y de fondo (props.bg) de bloque completo.
COLORABLE_TYPES = {
    "paragraph", "heading_1", "heading_2", "heading_3", "bulleted_list", "numbered_list",
    "to_do", "toggle", "quote", "callout",
}
BLOCK_COLOR_KEYS = ("color", "bg")
DEFAULT_ICONS = {"page": "📄", "database": "🗃️"}

WELCOME_BLOCKS = [
    ("heading_1", "¡Bienvenido! 👋", {}),
    ("paragraph", "Este es tu espacio de trabajo. Escribe <b>/</b> en una línea vacía para insertar bloques o usa <b>Ctrl+K</b> para buscar.", {}),
    ("heading_2", "Primeros pasos", {}),
    ("to_do", "Crea una página nueva desde la barra lateral", {"checked": False}),
    ("to_do", "Crea una base de datos y cambia entre tabla, tablero, lista y galería", {"checked": False}),
    ("to_do", "Sube una imagen con el bloque de imagen", {"checked": False}),
    ("callout", "Todo se guarda automáticamente mientras escribes.", {"icon": "💡"}),
    ("quote", "Organiza tu trabajo como quieras.", {}),
    ("code", "print('Hola desde Note!')", {"language": "python"}),
]


def default_props_def() -> list[dict]:
    return [
        {"id": "title", "name": "Nombre", "type": "title"},
        {
            "id": "status", "name": "Estado", "type": "select",
            "options": [
                {"id": "todo", "name": "Por hacer", "color": "gray"},
                {"id": "doing", "name": "En curso", "color": "blue"},
                {"id": "done", "name": "Hecho", "color": "green"},
            ],
        },
        {
            "id": "tags", "name": "Etiquetas", "type": "multi_select",
            "options": [
                {"id": "urgent", "name": "Urgente", "color": "red"},
                {"id": "idea", "name": "Idea", "color": "yellow"},
                {"id": "work", "name": "Trabajo", "color": "purple"},
            ],
        },
        {"id": "date", "name": "Fecha", "type": "date"},
        {"id": "done", "name": "Completado", "type": "checkbox"},
        {"id": "created", "name": "Creado", "type": "created_time"},
    ]


def default_views() -> list[dict]:
    base = {"filters": [], "sorts": [], "group_by": None, "hidden": []}
    return [
        {"id": "view-table", "name": "Tabla", "type": "table", **base},
        {"id": "view-board", "name": "Tablero", "type": "board", **{**base, "group_by": "status"}},
        {"id": "view-list", "name": "Lista", "type": "list", **base},
        {"id": "view-gallery", "name": "Galería", "type": "gallery", **base},
    ]


def create_workspace(cur, user_id, name: str):
    cur.execute("INSERT INTO workspaces (name, owner_id) VALUES (%s, %s) RETURNING id", (name, user_id))
    workspace_id = cur.fetchone()["id"]
    cur.execute(
        "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES (%s, %s, 'owner')",
        (workspace_id, user_id),
    )
    return workspace_id


def next_page_position(cur, workspace_id, parent_id) -> float:
    cur.execute(
        """
        SELECT COALESCE(MAX(position), 0) + 1 AS pos FROM pages
        WHERE workspace_id = %s AND parent_id IS NOT DISTINCT FROM %s AND kind <> 'row'
        """,
        (workspace_id, parent_id),
    )
    return cur.fetchone()["pos"]


def insert_page(cur, workspace_id, parent_id, kind, title, icon, user_id, position=None):
    if position is None:
        position = next_page_position(cur, workspace_id, parent_id)
    cur.execute(
        """
        INSERT INTO pages (workspace_id, parent_id, kind, title, icon, position, created_by)
        VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING *
        """,
        (workspace_id, parent_id, kind, title, icon or DEFAULT_ICONS.get(kind), position, user_id),
    )
    page = cur.fetchone()
    if kind == "database":
        cur.execute(
            "INSERT INTO databases (page_id, props_def, views) VALUES (%s, %s, %s)",
            (page["id"], Jsonb(default_props_def()), Jsonb(default_views())),
        )
    return page


def insert_block(cur, page_id, parent_block_id, block_type, content, props, position):
    cur.execute(
        """
        INSERT INTO blocks (page_id, parent_block_id, type, content, props, position)
        VALUES (%s, %s, %s, %s, %s, %s) RETURNING *
        """,
        (page_id, parent_block_id, block_type, content, Jsonb(props or {}), position),
    )
    return cur.fetchone()


def create_welcome_page(cur, workspace_id, user_id):
    page = insert_page(cur, workspace_id, None, "page", "Bienvenido", "👋", user_id)
    for index, (block_type, content, props) in enumerate(WELCOME_BLOCKS, start=1):
        content = content if block_type == "code" else sanitize_html(content)
        insert_block(cur, page["id"], None, block_type, content, props, float(index))
    return page


def block_position(cur, page_id, parent_block_id, after_id, exclude_id=None) -> float:
    if after_id:
        if after_id == exclude_id:
            raise HTTPException(400, "Un bloque no puede ir después de sí mismo")
        cur.execute(
            """
            SELECT position FROM blocks
            WHERE id = %s AND page_id = %s AND parent_block_id IS NOT DISTINCT FROM %s
            """,
            (after_id, page_id, parent_block_id),
        )
        anchor = cur.fetchone()
        if not anchor:
            raise HTTPException(400, "El bloque de referencia no está en esa posición")
        cur.execute(
            """
            SELECT position FROM blocks
            WHERE page_id = %s AND parent_block_id IS NOT DISTINCT FROM %s
              AND position > %s AND id IS DISTINCT FROM %s
            ORDER BY position LIMIT 1
            """,
            (page_id, parent_block_id, anchor["position"], exclude_id),
        )
        following = cur.fetchone()
        return (anchor["position"] + following["position"]) / 2 if following else anchor["position"] + 1
    cur.execute(
        """
        SELECT MIN(position) AS pos FROM blocks
        WHERE page_id = %s AND parent_block_id IS NOT DISTINCT FROM %s AND id IS DISTINCT FROM %s
        """,
        (page_id, parent_block_id, exclude_id),
    )
    first = cur.fetchone()["pos"]
    return first - 1 if first is not None else 1.0


def clean_block(block_type: str, content: str, props: dict | None):
    if block_type not in BLOCK_TYPES:
        raise HTTPException(422, f"Tipo de bloque no soportado: {block_type}")
    if block_type == "divider":
        content = ""
    elif block_type != "code":
        content = sanitize_html(content)
    props = dict(props or {})
    if block_type in ("image", "file", "bookmark"):
        url = str(props.get("url") or "")
        if url and not url.startswith(SAFE_URL_PREFIXES):
            raise HTTPException(422, "La URL debe empezar por http://, https:// o /api/files/")
        props["url"] = url
    for key in BLOCK_COLOR_KEYS:
        if key not in props:
            continue
        value = props[key]
        if value in (None, "", "default") or block_type not in COLORABLE_TYPES:
            # Sin color, o un tipo que no lo admite (código, imagen, divisor…): se quita.
            props.pop(key)
        elif not isinstance(value, str) or value not in COLOR_NAMES:
            raise HTTPException(422, "Color de bloque no válido")
    if len(json.dumps(props, ensure_ascii=False)) > 4000:
        raise HTTPException(422, "Las propiedades del bloque son demasiado grandes")
    return content, props


def clone_page(cur, page_id, parent_id, user_id, title_suffix: str = "", position=None):
    cur.execute("SELECT * FROM pages WHERE id = %s", (page_id,))
    src = cur.fetchone()
    new_id = uuid.uuid4()
    cur.execute(
        """
        INSERT INTO pages (id, workspace_id, parent_id, kind, title, icon, cover, position, properties, created_by)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            new_id, src["workspace_id"], parent_id, src["kind"], src["title"] + title_suffix,
            src["icon"], src["cover"], position if position is not None else src["position"],
            Jsonb(src["properties"]), user_id,
        ),
    )
    if src["kind"] == "database":
        cur.execute("SELECT props_def, views FROM databases WHERE page_id = %s", (page_id,))
        database = cur.fetchone()
        cur.execute(
            "INSERT INTO databases (page_id, props_def, views) VALUES (%s, %s, %s)",
            (new_id, Jsonb(database["props_def"]), Jsonb(database["views"])),
        )
        cur.execute(
            "SELECT id, position FROM pages WHERE parent_id = %s AND kind = 'row' AND archived_at IS NULL ORDER BY created_at",
            (page_id,),
        )
        for row in cur.fetchall():
            clone_page(cur, row["id"], new_id, user_id, "", row["position"])

    cur.execute(
        "SELECT id, parent_block_id, type, content, props, position FROM blocks WHERE page_id = %s",
        (page_id,),
    )
    pending = cur.fetchall()
    id_map: dict = {}
    while pending:
        deferred = []
        for block in pending:
            if block["parent_block_id"] is not None and block["parent_block_id"] not in id_map:
                deferred.append(block)
                continue
            new_block_id = uuid.uuid4()
            id_map[block["id"]] = new_block_id
            cur.execute(
                """
                INSERT INTO blocks (id, page_id, parent_block_id, type, content, props, position)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    new_block_id, new_id, id_map.get(block["parent_block_id"]), block["type"],
                    block["content"], Jsonb(block["props"]), block["position"],
                ),
            )
        if len(deferred) == len(pending):
            break
        pending = deferred
    return new_id


def breadcrumbs(cur, page_id):
    cur.execute(
        """
        WITH RECURSIVE chain AS (
            SELECT id, parent_id, title, icon, 0 AS depth FROM pages WHERE id = %s
            UNION ALL
            SELECT p.id, p.parent_id, p.title, p.icon, c.depth + 1
            FROM pages p JOIN chain c ON p.id = c.parent_id
        )
        SELECT id, title, icon FROM chain WHERE depth > 0 ORDER BY depth DESC
        """,
        (page_id,),
    )
    return cur.fetchall()


def clean_database_definition(props_def: list, views: list):
    props, ids = [], set()
    for raw in props_def:
        if not isinstance(raw, dict):
            raise HTTPException(422, "Definición de propiedad inválida")
        pid = str(raw.get("id") or "")[:64]
        name = str(raw.get("name") or "").strip()[:80]
        ptype = raw.get("type")
        if not pid or not name or ptype not in PROPERTY_TYPES:
            raise HTTPException(422, "Propiedad inválida")
        if pid in ids:
            raise HTTPException(422, "Hay propiedades con el mismo identificador")
        ids.add(pid)
        prop = {"id": pid, "name": name, "type": ptype}
        if ptype in OPTION_TYPES:
            prop["options"] = [
                {
                    "id": str(opt["id"])[:64],
                    "name": str(opt.get("name") or "")[:60],
                    "color": str(opt.get("color") or "gray")[:20],
                }
                for opt in raw.get("options") or []
                if isinstance(opt, dict) and opt.get("id")
            ]
        props.append(prop)
    if not any(p["type"] == "title" for p in props):
        raise HTTPException(422, "La base de datos necesita una propiedad de título")

    cleaned_views = []
    for raw in views:
        if not isinstance(raw, dict) or raw.get("type") not in VIEW_TYPES:
            raise HTTPException(422, "Vista inválida")
        cleaned_views.append({
            "id": str(raw.get("id") or uuid.uuid4())[:64],
            "name": str(raw.get("name") or "Vista")[:60],
            "type": raw["type"],
            "filters": [
                {"property": f.get("property"), "op": f.get("op"), "value": f.get("value")}
                for f in raw.get("filters") or []
                if isinstance(f, dict) and f.get("property") in ids and f.get("op") in FILTER_OPS
            ],
            "sorts": [
                {"property": s.get("property"), "direction": "desc" if s.get("direction") == "desc" else "asc"}
                for s in raw.get("sorts") or []
                if isinstance(s, dict) and s.get("property") in ids
            ],
            "group_by": raw.get("group_by") if raw.get("group_by") in ids else None,
            "hidden": [h for h in raw.get("hidden") or [] if h in ids],
        })
    if not cleaned_views:
        cleaned_views = default_views()
    return props, cleaned_views


def normalize_property(prop: dict, value):
    ptype, name = prop["type"], prop["name"]
    if value is None:
        return None
    if ptype in ("text", "url", "email"):
        return str(value).strip() or None
    if ptype == "number":
        if value == "":
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            raise HTTPException(422, f"«{name}» debe ser un número")
    if ptype == "checkbox":
        return bool(value)
    if ptype == "date":
        if not value:
            return None
        try:
            return date.fromisoformat(str(value)[:10]).isoformat()
        except ValueError:
            raise HTTPException(422, f"«{name}» debe ser una fecha válida")
    if ptype in OPTION_TYPES:
        allowed = {opt["id"] for opt in prop.get("options", [])}
        values = value if ptype == "multi_select" else [value]
        chosen = []
        for item in values or []:
            if str(item) not in allowed:
                raise HTTPException(422, f"Opción no válida en «{name}»")
            if str(item) not in chosen:
                chosen.append(str(item))
        if ptype == "select":
            return chosen[0] if chosen else None
        return chosen
    return value


def clean_row_properties(props_def: list, incoming: dict) -> dict:
    by_id = {p["id"]: p for p in props_def}
    cleaned = {}
    for pid, value in incoming.items():
        prop = by_id.get(pid)
        if not prop or prop["type"] in COMPUTED_TYPES:
            continue
        cleaned[pid] = normalize_property(prop, value)
    return cleaned


def serialize_row(row, props_def: list) -> dict:
    props = dict(row["properties"] or {})
    for prop in props_def:
        if prop["type"] == "title":
            props[prop["id"]] = row["title"]
        elif prop["type"] == "created_time":
            props[prop["id"]] = row["created_at"].isoformat()
        elif prop["type"] == "last_edited_time":
            props[prop["id"]] = row["updated_at"].isoformat()
    return {
        "id": str(row["id"]),
        "title": row["title"],
        "icon": row["icon"],
        "cover": row["cover"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "properties": props,
    }


def _is_empty(value) -> bool:
    return value is None or value == "" or value == []


def _as_number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _match(prop: dict, value, op: str, target) -> bool:
    if op == "is_empty":
        return _is_empty(value)
    if op == "is_not_empty":
        return not _is_empty(value)
    if target is None or target == "":
        return True
    if _is_empty(value):
        return op in ("not_equals", "not_contains")
    if isinstance(value, list):
        hit = target in value
        return not hit if op in ("not_equals", "not_contains") else hit
    if op in ("gt", "lt"):
        a, b = _as_number(value), _as_number(target)
        if a is None or b is None:
            a, b = str(value), str(target)
        return a > b if op == "gt" else a < b
    if prop["type"] == "checkbox":
        same = bool(value) == bool(target)
    elif prop["type"] == "number":
        same = _as_number(value) == _as_number(target)
    else:
        same = str(value) == str(target)
    if op == "equals":
        return same
    if op == "not_equals":
        return not same
    if op == "contains":
        return str(target).lower() in str(value).lower()
    if op == "not_contains":
        return str(target).lower() not in str(value).lower()
    return True


def _sort_key(prop: dict, value, option_names: dict):
    if prop["type"] == "checkbox":
        return int(bool(value))
    if prop["type"] == "number":
        return _as_number(value) or 0.0
    if prop["type"] == "select":
        return option_names.get(value, "").lower()
    if prop["type"] == "multi_select":
        return ", ".join(option_names.get(v, "") for v in value).lower()
    return str(value).lower()


def apply_view(rows: list[dict], props_def: list, view: dict) -> list[dict]:
    by_id = {p["id"]: p for p in props_def}
    for flt in view.get("filters") or []:
        prop = by_id.get(flt.get("property"))
        if prop:
            rows = [r for r in rows if _match(prop, r["properties"].get(prop["id"]), flt.get("op"), flt.get("value"))]
    for srt in reversed(view.get("sorts") or []):
        prop = by_id.get(srt.get("property"))
        if not prop:
            continue
        names = {opt["id"]: opt["name"] for opt in prop.get("options", [])}
        filled = [r for r in rows if not _is_empty(r["properties"].get(prop["id"]))]
        empty = [r for r in rows if _is_empty(r["properties"].get(prop["id"]))]
        filled.sort(
            key=lambda r: _sort_key(prop, r["properties"].get(prop["id"]), names),
            reverse=srt.get("direction") == "desc",
        )
        rows = filled + empty
    return rows


def page_markdown(cur, page: dict, access=None) -> str:
    """Markdown de la página. Con ``access`` (permissions.AccessMap) se ocultan los títulos de
    subpáginas y menciones a páginas que el usuario no puede ver."""
    lines = [f"# {page['title'] or 'Sin título'}", ""]
    if page["kind"] == "database":
        cur.execute(
            "SELECT title FROM pages WHERE parent_id = %s AND kind = 'row' AND archived_at IS NULL ORDER BY created_at",
            (page["id"],),
        )
        for row in cur.fetchall():
            lines.append(f"- {row['title'] or 'Sin título'}")
        lines.append("")
    cur.execute(
        "SELECT id, parent_block_id, type, content, props FROM blocks WHERE page_id = %s ORDER BY position",
        (page["id"],),
    )
    children: dict = {}
    for block in cur.fetchall():
        if access is not None:
            block = redact_block(block, access)
        children.setdefault(block["parent_block_id"], []).append(block)
    _render_markdown(children, None, 0, lines)
    return "\n".join(lines).rstrip() + "\n"


def _render_markdown(children: dict, parent_id, depth: int, lines: list[str]) -> None:
    indent = "    " * depth
    number = 0
    for block in children.get(parent_id, []):
        number = number + 1 if block["type"] == "numbered_list" else 0
        props = block["props"] or {}
        text = html_to_markdown(block["content"])
        kind = block["type"]
        if kind == "heading_1":
            line = f"# {text}"
        elif kind == "heading_2":
            line = f"## {text}"
        elif kind == "heading_3":
            line = f"### {text}"
        elif kind == "bulleted_list":
            line = f"- {text}"
        elif kind == "numbered_list":
            line = f"{number}. {text}"
        elif kind == "to_do":
            line = f"- [{'x' if props.get('checked') else ' '}] {text}"
        elif kind == "toggle":
            line = f"- ▸ {text}"
        elif kind == "quote":
            line = f"> {text}"
        elif kind == "callout":
            line = f"> {props.get('icon', '💡')} {text}"
        elif kind == "code":
            line = f"```{props.get('language', '')}\n{block['content']}\n```"
        elif kind == "divider":
            line = "---"
        elif kind == "image":
            line = f"![{props.get('caption', '')}]({props.get('url', '')})"
        elif kind in ("file", "bookmark"):
            url = props.get("url", "")
            line = f"[{props.get('name') or url}]({url})"
        elif kind == "child_page":
            line = f"📄 {props.get('title') or 'Subpágina'}"
        else:
            line = text
        lines.extend(indent + part for part in line.split("\n"))
        if depth == 0:
            lines.append("")
        _render_markdown(children, block["id"], depth + 1, lines)
