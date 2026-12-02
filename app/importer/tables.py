"""CSV de Notion y tablas → definición de base de datos con tipos inferidos por columna."""

import csv
import io
import re
from datetime import date

from .model import MAX_COLUMNS, TableData

OPTION_COLORS = ["blue", "green", "orange", "purple", "pink", "red", "yellow", "gray"]
MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6, "july": 7,
    "august": 8, "september": 9, "october": 10, "november": 11, "december": 12,
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "jun": 6, "jul": 7, "aug": 8, "sep": 9, "sept": 9,
    "oct": 10, "nov": 11, "dec": 12,
    "enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6, "julio": 7, "agosto": 8,
    "septiembre": 9, "setiembre": 9, "octubre": 10, "noviembre": 11, "diciembre": 12,
}
URL_RE = re.compile(r"^https?://[^\s]+$", re.I)
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
NUMBER_RE = re.compile(r"^[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?$")
DECIMAL_COMMA_RE = re.compile(r"^[-+]?\d+,\d{1,2}$")
CHECK_TRUE = {"yes", "true", "sí", "si"}
CHECK_VALUES = CHECK_TRUE | {"no", "false"}
# Relaciones de Notion: «Otra página (Otra%20página%20<hash>.md)» → «Otra página».
RELATION_RE = re.compile(r"\s*\((?:[^()]*?)\.(?:md|html|csv)\)|\s*\(https://www\.notion\.so/[^)]*\)")


def clean_cell(value: str) -> str:
    value = (value or "").replace("\x00", "").strip()
    return RELATION_RE.sub("", value).strip()


def parse_number(value: str):
    value = value.strip()
    if NUMBER_RE.match(value):
        return float(value.replace(",", ""))
    if DECIMAL_COMMA_RE.match(value):
        return float(value.replace(",", "."))
    return None


def parse_date(value: str):
    value = value.strip().lstrip("@").split("→")[0].strip()
    if not value:
        return None
    patterns = (
        (r"^(\d{4})-(\d{1,2})-(\d{1,2})", lambda m: (int(m[1]), int(m[2]), int(m[3]))),
        (r"^(\d{4})/(\d{1,2})/(\d{1,2})", lambda m: (int(m[1]), int(m[2]), int(m[3]))),
        (r"^([A-Za-z]{3,9})\.? (\d{1,2}),? (\d{4})", lambda m: (int(m[3]), MONTHS.get(m[1].lower()), int(m[2]))),
        (r"^(\d{1,2}) de ([a-záéíóú]+) de (\d{4})", lambda m: (int(m[3]), MONTHS.get(m[2].lower()), int(m[1]))),
    )
    for pattern, parts in patterns:
        match = re.match(pattern, value, re.I)
        if match:
            year, month, day = parts(match)
            if not month:
                return None
            try:
                return date(year, month, day).isoformat()
            except ValueError:
                return None
    return None


def _unique(values):
    seen, out = set(), []
    for value in values:
        if value not in seen:
            seen.add(value)
            out.append(value)
    return out


def infer_type(values: list[str]) -> tuple[str, list[str]]:
    nonempty = [v for v in values if v]
    if not nonempty:
        return "text", []
    if {v.lower() for v in nonempty} <= CHECK_VALUES:
        return "checkbox", []
    if all(parse_number(v) is not None for v in nonempty):
        return "number", []
    if all(parse_date(v) for v in nonempty):
        return "date", []
    if all(URL_RE.match(v) for v in nonempty):
        return "url", []
    if all(EMAIL_RE.match(v) for v in nonempty):
        return "email", []
    if all(len(v) <= 100 for v in nonempty) and len(nonempty) >= 2:
        if any("," in v for v in nonempty):
            tokens = [t.strip() for v in nonempty for t in v.split(",") if t.strip()]
            distinct = _unique(tokens)
            if len(distinct) <= 30 and len(tokens) > len(distinct) and all(len(t) <= 60 for t in distinct):
                return "multi_select", distinct
        else:
            distinct = _unique(nonempty)
            if len(distinct) <= 12 and len(nonempty) > len(distinct) and all(len(t) <= 60 for t in distinct):
                return "select", distinct
    return "text", []


def coerce(prop: dict, raw: str):
    raw = (raw or "").strip()
    ptype = prop["type"]
    if ptype == "checkbox":
        return raw.lower() in CHECK_TRUE
    if not raw:
        return None
    if ptype == "number":
        return parse_number(raw)
    if ptype == "date":
        return parse_date(raw)
    if ptype in ("select", "multi_select"):
        by_name = {opt["name"]: opt["id"] for opt in prop.get("options", [])}
        if ptype == "select":
            return by_name.get(raw)
        return _unique([by_name[t.strip()] for t in raw.split(",") if t.strip() in by_name])
    return raw[:5000]


def build_database(header: list[str], rows: list[list[str]]):
    """Devuelve (props_def, filas) donde cada fila es (título, {prop_id: valor})."""
    header = header[:MAX_COLUMNS] or ["Nombre"]
    props = [{"id": "title", "name": (header[0] or "Nombre")[:80], "type": "title"}]
    for index, name in enumerate(header[1:], start=1):
        values = [clean_cell(row[index]) if index < len(row) else "" for row in rows]
        ptype, options = infer_type(values)
        prop = {"id": f"p{index}", "name": (name.strip() or f"Columna {index + 1}")[:80], "type": ptype}
        if options:
            prop["options"] = [
                {"id": f"o{n + 1}", "name": opt[:60], "color": OPTION_COLORS[n % len(OPTION_COLORS)]}
                for n, opt in enumerate(options)
            ]
        props.append(prop)
    typed = []
    for row in rows:
        title = clean_cell(row[0]) if row else ""
        values = {}
        for index, prop in enumerate(props[1:], start=1):
            raw = clean_cell(row[index]) if index < len(row) else ""
            value = coerce(prop, raw)
            if value is not None and value != []:
                values[prop["id"]] = value
        typed.append((title, values))
    return props, typed


def default_database_views(props: list[dict]) -> list[dict]:
    base = {"filters": [], "sorts": [], "group_by": None, "hidden": []}
    views = [{"id": "view-table", "name": "Tabla", "type": "table", **base}]
    group = next((p["id"] for p in props if p["type"] == "select"), None)
    if group:
        views.append({"id": "view-board", "name": "Tablero", "type": "board", **{**base, "group_by": group}})
    views.append({"id": "view-list", "name": "Lista", "type": "list", **base})
    views.append({"id": "view-gallery", "name": "Galería", "type": "gallery", **base})
    return views


def parse_csv(text: str, src_dir: str) -> TableData:
    csv.field_size_limit(10 * 1024 * 1024)
    text = text.lstrip("\ufeff").replace("\x00", "")
    reader = csv.reader(io.StringIO(text, newline=""))
    rows = [row for row in reader if any(cell.strip() for cell in row)]
    if not rows:
        return TableData(header=["Nombre"], rows=[], src_dir=src_dir)
    header = [h.strip() for h in rows[0]][:MAX_COLUMNS]
    body = [(row + [""] * len(header))[: len(header)] for row in rows[1:]]
    return TableData(header=header, rows=body, refs=[None] * len(body), src_dir=src_dir)
