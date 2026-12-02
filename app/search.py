"""Motor de búsqueda del espacio de trabajo (contrato v2).

Categorías:
  * pages    – títulos de páginas, bases de datos y filas (en memoria, con tolerancia a erratas).
  * sections – bloques de título (heading_1/2/3) y alternar, por su texto.
  * content  – resto de bloques con texto (fragmento con las coincidencias).

Todo se compara sobre texto plano «plegado»: minúsculas, sin acentos (la ñ se conserva) y con los
espacios colapsados. SQL hace un prefiltro con expresiones regulares derivadas de la misma tabla de
plegado (`needle_regex`) y Python valida, ordena y
construye los fragmentos. Las consultas van siempre parametrizadas; `%`, `_` y demás símbolos son literales.
"""

import re
import unicodedata
from datetime import datetime

from .permissions import redact_html
from .sanitizer import html_to_text

SEARCH_VERSION = 2
SEARCH_MIN = 2
SEARCH_MAX = 100
DEFAULT_LIMITS = {"pages": 10, "sections": 10, "content": 15}
MAX_LIMIT = 50
MAX_OFFSET = 1000
FUZZY_CANDIDATES = 2000  # títulos (los más recientes) evaluados con distancia de edición
BLOCK_CANDIDATES = 2000  # bloques validados en Python por categoría (secciones / contenido)
MAX_NEEDLES = 12
RECENT_LIMIT = 8
FAVORITES_LIMIT = 5
SNIPPET_CONTEXT = 120  # longitud aproximada del fragmento de contenido
SECTION_CONTEXT = 160
MAX_DEPTH = 200

SECTION_TYPES = ("heading_1", "heading_2", "heading_3", "toggle")
HEADING_LEVEL = {"heading_1": 1, "heading_2": 2, "heading_3": 3}
NO_TEXT_TYPES = ("divider", "child_page")
CATEGORIES = ("pages", "sections", "content")

# Tiers de relevancia (menor = mejor).
EXACT, PREFIX, WORD_PREFIX, CONTAINS, FUZZY = range(5)
MATCH_NAMES = {EXACT: "exact", PREFIX: "prefix", WORD_PREFIX: "word_prefix", CONTAINS: "contains", FUZZY: "fuzzy"}


# --- Plegado -------------------------------------------------------------------
def _build_fold() -> dict[str, str]:
    fold = {"\u00a0": " "}
    for code in range(0xC0, 0x250):
        char = chr(code)
        if char in "ñÑ":
            continue
        decomposed = unicodedata.normalize("NFD", char)
        if len(decomposed) > 1 and decomposed[0].isascii() and decomposed[0].isalpha():
            fold[char] = decomposed[0].lower()
    return fold


_FOLD = _build_fold()

# Texto plano aproximado del bloque en SQL (sin etiquetas; las entidades se contemplan en la regex).
RAW_PLAIN_SQL = r"""
CASE b.type
    WHEN 'code' THEN b.content
    WHEN 'image' THEN coalesce(b.props->>'caption', '')
    WHEN 'file' THEN coalesce(b.props->>'name', '')
    WHEN 'bookmark' THEN coalesce(b.props->>'url', '')
    WHEN 'divider' THEN ''
    WHEN 'child_page' THEN ''
    ELSE regexp_replace(regexp_replace(b.content, '<br\s*/?>', ' ', 'gi'), '<[^>]*>', '', 'g')
END
"""

# Variantes por letra base (a → aA + àáâ…ÀÁÂ…), derivadas de la misma tabla de plegado que usa Python.
_VARIANTS: dict[str, str] = {}
for _char, _base in _FOLD.items():
    if _base.isalpha():
        _VARIANTS[_base] = _VARIANTS.get(_base, _base + _base.upper()) + _char
_COMBINING = "[\u0300-\u036f]*"
_ENTITY_ALTS = {
    " ": "(?:\\s|\u00a0|&nbsp;|&#160;)+",
    "&": "(?:&|&amp;)",
    "<": "(?:<|&lt;)",
    ">": "(?:>|&gt;)",
    '"': '(?:"|&quot;)',
    "'": "(?:'|&#39;|&#x27;|&apos;)",
    "ñ": "(?:ñ|n\u0303)",  # la ñ no se pliega, pero puede venir descompuesta (NFD)
}


def needle_regex(needle: str) -> str:
    """Expresión regular (ARE de PostgreSQL, para `~*`) equivalente a buscar la aguja plegada.

    Es un prefiltro: puede aceptar de más (Python valida después), pero no debe perder coincidencias.
    Sustituye a translate()+lower() sobre todo el texto, que es lento con miles de bloques. Cada
    carácter no alfanumérico se escapa, así que `%`, `_`, `.`, `*`… son literales.
    """
    out = []
    for char in needle:
        if char in _ENTITY_ALTS:
            out.append(_ENTITY_ALTS[char])
        elif char in _VARIANTS:
            out.append(f"[{_VARIANTS[char]}]{_COMBINING}")
        elif char.isalnum():
            out.append(char + _COMBINING)
        else:
            out.append("\\" + char)
    return "".join(out)


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", str(text or ""))).strip()


def fold(text: str) -> str:
    """Plegado que conserva la longitud del texto normalizado (para alinear coincidencias)."""
    out = []
    for char in normalize(text):
        if char in _FOLD:
            out.append(_FOLD[char])
        else:
            low = char.lower()
            out.append(low if len(low) == 1 else char)
    return "".join(out)


def block_text(block: dict) -> str:
    kind = block["type"]
    props = block.get("props") or {}
    if kind == "code":
        text = block.get("content") or ""
    elif kind == "image":
        text = props.get("caption")
    elif kind == "file":
        text = props.get("name")
    elif kind == "bookmark":
        text = props.get("url")
    elif kind in NO_TEXT_TYPES:
        text = ""
    else:
        text = html_to_text(block.get("content") or "")
    return normalize(text)


# --- Consulta ------------------------------------------------------------------
_QUOTES = str.maketrans({"“": '"', "”": '"', "„": '"', "«": '"', "»": '"'})


class SearchQuery:
    """Consulta interpretada.

    * `"frase exacta"` entre comillas: debe aparecer tal cual (sin distinguir acentos/mayúsculas).
    * Resto de palabras: todas deben aparecer (AND), en cualquier orden.
    * Prefijo `#`: solo secciones (títulos dentro de las páginas). Prefijo `/`: solo páginas.
    * Las palabras de una letra se ignoran si hay otras más largas.
    """

    def __init__(self, raw: str):
        text = unicodedata.normalize("NFC", raw or "").translate(_QUOTES).strip()
        self.operator = None
        if text[:1] in ("#", "/"):
            self.operator = text[0]
            text = text[1:].strip()
        phrases: list[str] = []

        def take(match):
            folded = fold(match.group(1))
            if folded and folded not in phrases:
                phrases.append(folded)
            return " "

        rest = re.sub(r'"([^"]*)"', take, text).replace('"', " ")
        words: list[str] = []
        for word in rest.split():
            folded = fold(word)
            if folded and folded not in words:
                words.append(folded)
        if phrases or any(len(w) >= 2 for w in words):
            words = [w for w in words if len(w) >= 2]
        self.phrases = phrases[:MAX_NEEDLES]
        self.words = words[: max(0, MAX_NEEDLES - len(self.phrases))]
        self.needles = self.phrases + self.words
        self.full = fold(text.replace('"', " "))  # consulta natural, para exacto / empieza por
        self.too_short = len(self.full) < SEARCH_MIN or not self.needles

    @property
    def scope(self) -> str | None:
        return {"#": "sections", "/": "pages"}.get(self.operator)


# --- Coincidencias y fragmentos --------------------------------------------------
def _merge(ranges: list[tuple[int, int]], text: str = "") -> list[tuple[int, int]]:
    """Une rangos solapados o separados solo por espacios («café de x» se resalta de una vez)."""
    merged: list[tuple[int, int]] = []
    for start, end in sorted(ranges):
        if merged and (start <= merged[-1][1] or (text and not text[merged[-1][1]:start].strip())):
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def find_ranges(folded: str, needles: list[str], limit: int = 60) -> list[tuple[int, int]] | None:
    """Rangos de las apariciones de cada aguja, o None si alguna no aparece.

    Las agujas cortas (≤ 2 caracteres) solo se resaltan al inicio de palabra (o la primera aparición si
    no hay ninguna), para no salpicar el texto de marcas dentro de otras palabras.
    """
    ranges = []
    for needle in needles:
        index = folded.find(needle)
        if index < 0:
            return None
        short = len(needle) <= 2
        own = []
        while index >= 0 and len(ranges) + len(own) < limit:
            if not short or _at_word_start(folded, index):
                own.append((index, index + len(needle)))
            index = folded.find(needle, index + 1)
        if not own:
            first = folded.find(needle)
            own.append((first, first + len(needle)))
        ranges.extend(own)
    return _merge(ranges, folded)


def match_ranges(folded: str, query: "SearchQuery") -> list[tuple[int, int]] | None:
    """Como find_ranges, y además la consulta completa seguida se resalta como un único tramo."""
    ranges = find_ranges(folded, query.needles)
    if ranges is None or len(query.needles) < 2 or not query.full:
        return ranges
    extra = []
    index = folded.find(query.full)
    while index >= 0 and len(extra) < 10:
        extra.append((index, index + len(query.full)))
        index = folded.find(query.full, index + 1)
    return _merge(ranges + extra, folded) if extra else ranges


def _at_word_start(folded: str, index: int) -> bool:
    return index == 0 or not folded[index - 1].isalnum()


def text_tier(folded: str, query: SearchQuery) -> int:
    if folded == query.full:
        return EXACT
    if folded.startswith(query.full):
        return PREFIX
    for needle in query.needles:
        index = folded.find(needle)
        found = False
        while index >= 0:
            if _at_word_start(folded, index):
                found = True
                break
            index = folded.find(needle, index + 1)
        if not found:
            return CONTAINS
    return WORD_PREFIX


def segments(text: str, ranges: list[tuple[int, int]], start: int = 0, end: int | None = None) -> list[dict]:
    """Trozos [{text, hit}] de text[start:end]; los rangos se recortan a la ventana."""
    end = len(text) if end is None else end
    out = []
    cursor = start
    for a, b in ranges:
        a, b = max(a, start), min(b, end)
        if a >= b:
            continue
        if a > cursor:
            out.append({"text": text[cursor:a], "hit": False})
        out.append({"text": text[a:b], "hit": True})
        cursor = b
    if cursor < end:
        out.append({"text": text[cursor:end], "hit": False})
    return out


def anchor_range(folded: str, ranges: list[tuple[int, int]], query: "SearchQuery | None") -> tuple[int, int]:
    """Rango donde centrar el fragmento: la consulta completa seguida si aparece; si no, la aguja más larga."""
    anchor = -1
    if query is not None:
        anchor = folded.find(query.full)
        if anchor < 0 and query.needles:
            anchor = folded.find(max(query.needles, key=len))
    for start, end in ranges:
        if start <= anchor < end:
            return start, end
    return ranges[0]


def snippet(text: str, ranges: list[tuple[int, int]], context: int = SNIPPET_CONTEXT, anchor: tuple[int, int] | None = None) -> dict:
    """Ventana alrededor de la coincidencia principal: {before, match, after, segments}."""
    first_start, first_end = anchor or ranges[0]
    side = max(20, (context - (first_end - first_start)) // 2)
    left = max(0, first_start - side)
    right = min(len(text), first_end + side)
    if left > 0:  # no cortar palabras a la izquierda
        space = text.find(" ", left, first_start)
        if 0 <= space < first_start:
            left = space + 1
    if right < len(text):
        space = text.rfind(" ", first_end, right)
        if space > first_end:
            right = space
    before = text[left:first_start]
    after = text[first_end:right]
    parts = segments(text, ranges, left, right)
    if left > 0:
        before = "…" + before
        parts.insert(0, {"text": "…", "hit": False})
    if right < len(text):
        after = after + "…"
        parts.append({"text": "…", "hit": False})
    return {"before": before, "match": text[first_start:first_end], "after": after, "segments": parts}


def _within_one(a: str, b: str) -> bool:
    """Distancia de Damerau (OSA) ≤ 1."""
    if a == b:
        return True
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    if la == lb:
        diff = [i for i in range(la) if a[i] != b[i]]
        if len(diff) == 1:
            return True
        return len(diff) == 2 and diff[1] == diff[0] + 1 and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]]
    if la > lb:
        a, b = b, a
    i = 0
    while i < len(a) and a[i] == b[i]:
        i += 1
    return a[i:] == b[i + 1:]


def fuzzy_word(needle: str, words: list[tuple[int, int, str]]) -> tuple[int, int] | None:
    """Rango de la palabra del título a distancia ≤1 de la aguja (o de un prefijo, si la aguja tiene ≥5)."""
    n = len(needle)
    for start, end, word in words:
        if _within_one(needle, word):
            return start, end
        if n >= 5 and len(word) > n:
            for size in (n - 1, n, n + 1):
                if size < len(word) and _within_one(needle, word[:size]):
                    return start, end
    return None


def title_match(title: str, query: SearchQuery, allow_fuzzy: bool) -> tuple[int, list[tuple[int, int]]] | None:
    folded = fold(title)
    if not folded:
        return None
    ranges = match_ranges(folded, query)
    if ranges is not None:
        return text_tier(folded, query), ranges
    if not allow_fuzzy:
        return None
    if any(p not in folded for p in query.phrases):
        return None
    words = [(m.start(), m.end(), m.group()) for m in re.finditer(r"\w+", folded)]
    found: list[tuple[int, int]] = []
    fuzzy = False
    for needle in query.words:
        exact = find_ranges(folded, [needle])
        if exact is not None:
            found.extend(exact)
            continue
        if len(needle) < 4:
            return None
        hit = fuzzy_word(needle, words)
        if not hit:
            return None
        fuzzy = True
        found.append(hit)
    for phrase in query.phrases:
        found.extend(find_ranges(folded, [phrase]) or [])
    return (FUZZY, _merge(found, folded)) if fuzzy else None


# --- Acceso a datos ------------------------------------------------------------
def _iso(value):
    return value.isoformat() if isinstance(value, datetime) else value


def load_pages(cur, workspace_id: str, user_id) -> list[dict]:
    cur.execute(
        """
        SELECT p.id, p.parent_id, p.kind, p.title, p.icon, p.updated_at,
               (f.page_id IS NOT NULL) AS is_favorite
        FROM pages p
        LEFT JOIN favorites f ON f.page_id = p.id AND f.user_id = %s
        WHERE p.workspace_id = %s AND p.archived_at IS NULL
        ORDER BY p.updated_at DESC, p.id
        """,
        (user_id, workspace_id),
    )
    return cur.fetchall()


HIDDEN_CRUMB = {"id": None, "title": "…", "icon": None, "kind": "restricted"}


class PageIndex:
    """Páginas buscables. Con ``access`` (permissions.AccessMap) solo entran las páginas con acceso;
    las demás se conservan sin título para poder recorrer la jerarquía y pintarlas como «…»."""

    def __init__(self, pages: list[dict], access=None):
        self.parents = {str(p["id"]): p["parent_id"] for p in pages}
        if access is not None and not access.unrestricted:
            pages = [p for p in pages if access.can(p["id"])]
        self.pages = pages
        self.by_id = {str(p["id"]): p for p in pages}

    def path(self, page: dict) -> list[dict]:
        trail = []
        seen = {str(page["id"])}
        parent = page["parent_id"]
        while parent is not None and str(parent) not in seen and len(trail) < MAX_DEPTH:
            seen.add(str(parent))
            node = self.by_id.get(str(parent))
            if node:
                trail.append({"id": node["id"], "title": node["title"], "icon": node["icon"], "kind": node["kind"]})
                parent = node["parent_id"]
                continue
            if str(parent) not in self.parents:
                break
            if not trail or trail[-1]["id"] is not None:
                trail.append(dict(HIDDEN_CRUMB))  # antecesor sin acceso: ni id ni título
            parent = self.parents[str(parent)]
        trail.reverse()
        return trail

    def summary(self, page: dict) -> dict:
        parent = self.by_id.get(str(page["parent_id"])) if page["parent_id"] else None
        return {
            "id": page["id"],
            "kind": page["kind"],
            "title": page["title"],
            "icon": page["icon"],
            "parent_id": parent["id"] if parent else None,
            "parent_title": parent["title"] if parent else ("…" if page["parent_id"] else None),
            "path": self.path(page),
            "updated_at": _iso(page["updated_at"]),
            "is_favorite": page["is_favorite"],
        }


def _page_sort_key(page: dict):
    stamp = page["updated_at"].timestamp() if isinstance(page["updated_at"], datetime) else 0
    return (not page["is_favorite"], -stamp)


def search_pages(index: PageIndex, query: SearchQuery) -> list[dict]:
    hits = []
    fuzzy_budget = FUZZY_CANDIDATES
    can_fuzzy = any(len(w) >= 4 for w in query.words)
    for page in index.pages:  # ya vienen por updated_at DESC: el presupuesto favorece lo reciente
        allow = can_fuzzy and fuzzy_budget > 0
        if allow:
            fuzzy_budget -= 1
        result = title_match(page["title"] or "", query, allow)
        if result:
            tier, ranges = result
            hits.append((tier, page, ranges))
    hits.sort(key=lambda h: (h[0], *_page_sort_key(h[1])))
    out = []
    for tier, page, ranges in hits:
        title = normalize(page["title"])
        out.append({
            **index.summary(page),
            "match": MATCH_NAMES[tier],
            "fuzzy": tier == FUZZY,
            "title_segments": segments(title, ranges),
        })
    return out


def fetch_block_candidates(cur, workspace_id: str, query: SearchQuery, page_id: str | None, want_sections: bool, want_content: bool, allowed_ids: list | None = None) -> dict:
    """Bloques que contienen todas las agujas (prefiltro SQL), separados por categoría, con tope.

    ``allowed_ids`` (None = todas) limita los bloques a las páginas a las que el usuario tiene acceso.
    """
    params = {"ws": workspace_id, "sections": list(SECTION_TYPES), "notext": list(NO_TEXT_TYPES), "cap": BLOCK_CANDIDATES + 1}
    conditions = []
    for i, needle in enumerate(query.needles):
        params[f"r{i}"] = needle_regex(needle)
        conditions.append(f"x.plain ~* %(r{i})s")
    kinds = []
    if want_sections:
        kinds.append("b.type = ANY(%(sections)s)")
    if want_content:
        kinds.append("NOT (b.type = ANY(%(sections)s) OR b.type = ANY(%(notext)s))")
    scope = ""
    if page_id:
        params["page"] = page_id
        scope = "AND b.page_id = %(page)s"
    if allowed_ids is not None:
        params["allowed"] = allowed_ids
        scope += " AND b.page_id = ANY(%(allowed)s::uuid[])"
    cur.execute(
        f"""
        SELECT id, page_id, type, content, props, parent_block_id, is_section FROM (
            SELECT x.*, row_number() OVER (
                PARTITION BY x.is_section ORDER BY x.p_updated DESC, x.page_id, x.position, x.created_at) AS n
            FROM (
                SELECT b.id, b.page_id, b.type, b.content, b.props, b.parent_block_id, b.position, b.created_at,
                       p.updated_at AS p_updated, b.type = ANY(%(sections)s) AS is_section,
                       {RAW_PLAIN_SQL} AS plain
                FROM blocks b JOIN pages p ON p.id = b.page_id
                WHERE p.workspace_id = %(ws)s AND p.archived_at IS NULL {scope}
                  AND ({" OR ".join(kinds)})
                OFFSET 0
            ) x
            WHERE {" AND ".join(conditions)}
        ) hits
        WHERE n <= %(cap)s
        """,
        params,
    )
    out = {"sections": [], "content": []}
    for row in cur.fetchall():
        out["sections" if row["is_section"] else "content"].append(row)
    return out


def outline_context(cur, page_ids: list, access=None) -> dict:
    """Para cada bloque de las páginas dadas: títulos/alternar que lo contienen, en orden de documento.

    Con ``access`` (permissions.AccessMap) las menciones a páginas sin acceso se redactan antes de
    extraer el texto (heading_path nunca lleva sus títulos).
    """
    if not page_ids:
        return {}
    cur.execute(
        """
        SELECT id, page_id, parent_block_id, type, position, created_at,
               CASE WHEN type = ANY(%s) THEN content ELSE '' END AS content
        FROM blocks WHERE page_id = ANY(%s)
        ORDER BY page_id, position, created_at
        """,
        (list(SECTION_TYPES), page_ids),
    )
    children: dict = {}
    for row in cur.fetchall():
        if access is not None and not access.unrestricted:
            row["content"] = redact_html(row["content"], access)
        children.setdefault((row["page_id"], row["parent_block_id"]), []).append(row)
    paths: dict = {}

    def entry(block):
        return {"block_id": block["id"], "text": block_text(block)[:120],
                "level": HEADING_LEVEL.get(block["type"]), "kind": "toggle" if block["type"] == "toggle" else "heading"}

    def walk(page_id, parent_id, stack, depth):
        if depth > MAX_DEPTH:
            return
        for block in children.get((page_id, parent_id), []):
            if block["id"] in paths:
                continue
            level = HEADING_LEVEL.get(block["type"])
            if level:
                while stack and stack[-1]["kind"] == "heading" and stack[-1]["level"] >= level:
                    stack.pop()
                paths[block["id"]] = list(stack)
                stack.append(entry(block))
            else:
                paths[block["id"]] = list(stack)
            if (page_id, block["id"]) in children:
                mark = len(stack)
                if block["type"] == "toggle":
                    stack.append(entry(block))
                walk(page_id, block["id"], stack, depth + 1)
                del stack[mark:]

    for page_id in {key[0] for key in children}:
        walk(page_id, None, [], 0)
    return paths


def _block_sort_key(index: PageIndex, block: dict):
    page = index.by_id.get(str(block["page_id"]))
    return _page_sort_key(page) if page else (True, 0)


def rank_sections(index: PageIndex, query: SearchQuery, rows: list[dict]) -> list[dict]:
    hits = []
    for order, row in enumerate(rows):
        text = block_text(row)
        folded = fold(text)
        if len(folded) != len(text):
            continue
        ranges = match_ranges(folded, query)
        if ranges is None:
            continue
        hits.append((text_tier(folded, query), _block_sort_key(index, row), order, row, text, ranges,
                     anchor_range(folded, ranges, query)))
    hits.sort(key=lambda h: (h[0], h[1], h[2]))
    return [{"row": h[3], "text": h[4], "ranges": h[5], "anchor": h[6], "match": MATCH_NAMES[h[0]]} for h in hits]


def rank_content(index: PageIndex, query: SearchQuery, rows: list[dict]) -> list[dict]:
    hits = []
    for order, row in enumerate(rows):
        text = block_text(row)
        folded = fold(text)
        if len(folded) != len(text):
            continue
        ranges = match_ranges(folded, query)
        if ranges is None:
            continue
        phrase_first = 0 if len(query.needles) == 1 or query.full in folded else 1
        hits.append((phrase_first, _block_sort_key(index, row), order, row, text, ranges,
                     anchor_range(folded, ranges, query)))
    hits.sort(key=lambda h: (h[0], h[1], h[2]))
    return [{"row": h[3], "text": h[4], "ranges": h[5], "anchor": h[6]} for h in hits]


def _page_ref(index: PageIndex, page_id) -> dict:
    page = index.by_id.get(str(page_id)) or {}
    return {
        "page_id": page_id,
        "page_title": page.get("title"),
        "page_icon": page.get("icon"),
        "page_kind": page.get("kind"),
        "path": index.path(page) if page else [],
        "updated_at": _iso(page.get("updated_at")),
        "is_favorite": page.get("is_favorite", False),
    }


def section_item(index: PageIndex, hit: dict, paths: dict) -> dict:
    row = hit["row"]
    text = hit["text"]
    if len(text) > SECTION_CONTEXT and hit["ranges"]:
        part = snippet(text, hit["ranges"], SECTION_CONTEXT, anchor=hit.get("anchor"))
        parts = part["segments"]
    else:
        parts = segments(text, hit["ranges"])
    return {
        "block_id": row["id"],
        **_page_ref(index, row["page_id"]),
        "kind": "toggle" if row["type"] == "toggle" else "heading",
        "block_type": row["type"],
        "level": HEADING_LEVEL.get(row["type"]),
        "text": text,
        "text_segments": parts,
        "heading_path": paths.get(row["id"], []),
        "match": hit.get("match"),
    }


def content_item(index: PageIndex, hit: dict, paths: dict) -> dict:
    row = hit["row"]
    return {
        "block_id": row["id"],
        **_page_ref(index, row["page_id"]),
        "block_type": row["type"],
        "snippet": snippet(hit["text"], hit["ranges"], anchor=hit.get("anchor")),
        "heading_path": paths.get(row["id"], []),
    }


def page_outline(cur, page_id: str, access=None) -> list[dict]:
    """Títulos de una página en orden de documento (para «En esta página» sin consulta).

    Con ``access`` se redactan las menciones a páginas sin acceso."""
    cur.execute(
        """
        SELECT id, page_id, parent_block_id, type, content, props, position, created_at
        FROM blocks WHERE page_id = %s ORDER BY position, created_at
        """,
        (page_id,),
    )
    rows = cur.fetchall()
    children: dict = {}
    for row in rows:
        if access is not None and not access.unrestricted:
            row["content"] = redact_html(row["content"], access)
        children.setdefault(row["parent_block_id"], []).append(row)
    ordered: list[dict] = []
    seen = set()

    def walk(parent_id, depth):
        if depth > MAX_DEPTH:
            return
        for block in children.get(parent_id, []):
            if block["id"] in seen:
                continue
            seen.add(block["id"])
            if block["type"] in HEADING_LEVEL:
                ordered.append(block)
            walk(block["id"], depth + 1)

    walk(None, 0)
    return ordered
