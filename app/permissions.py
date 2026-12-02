"""Permisos por página (dentro de un espacio de trabajo).

Nivel efectivo de un usuario en una página:
  1. El propietario del espacio siempre tiene ``edit`` y es el único que gestiona permisos.
  2. Si la página tiene una fila propia en ``page_permissions`` para el usuario, ese nivel.
  3. Si no, el de la página antecesora más cercana con fila (herencia hasta la raíz; las filas de
     una base de datos heredan de su base).
  4. Si no hay ninguna, el rol del espacio: editor → ``edit``, lector → ``comment`` (ve y comenta).

``none`` significa sin acceso y se responde siempre 404 «Página no encontrada» (nunca 403) para no
revelar que la página existe. Un nivel propio puede restringir o ampliar el rol del espacio.
"""

import re

from fastapi import HTTPException

LEVELS = ("none", "view", "comment", "edit")
RANK = {level: index for index, level in enumerate(LEVELS)}
# Un lector del espacio puede ver y comentar (como antes de los permisos por página); «Solo ver»
# explícito le quita comentar.
ROLE_LEVEL = {"owner": "edit", "editor": "edit", "viewer": "comment"}
IN_TRASH = "La página está en la papelera: restáurala para modificarla"
MAX_DEPTH = 500
NOT_FOUND = "Página no encontrada"
HIDDEN_TITLE = "…"

# Cadena de antecesores de una página (profundidad 0 = la propia página).
CHAIN_CTE = """
WITH RECURSIVE chain AS (
    SELECT p.id, p.parent_id, p.title, p.icon, p.kind, p.archived_at, 0 AS depth FROM pages p WHERE p.id = %(page)s
    UNION ALL
    SELECT p.id, p.parent_id, p.title, p.icon, p.kind, p.archived_at, c.depth + 1
    FROM pages p JOIN chain c ON p.id = c.parent_id
    WHERE c.depth < 500
)
"""

# Nivel explícito más cercano (propio o heredado) de un usuario: una sola subconsulta sobre la CTE.
EXPLICIT_LEVEL_SQL = """
(SELECT pp.level FROM chain c
 JOIN page_permissions pp ON pp.page_id = c.id AND pp.user_id = %(user)s
 ORDER BY c.depth LIMIT 1)
"""


def at_least(level: str | None, needed: str) -> bool:
    return RANK.get(level or "none", 0) >= RANK[needed]


def resolve(role: str, explicit: str | None) -> str:
    if role == "owner":
        return "edit"
    return explicit or ROLE_LEVEL.get(role, "none")


def capabilities(role: str, level: str, archived: bool = False) -> dict:
    """En una página en la papelera (ella o un antecesor) no se escribe nada: solo restaurar/eliminar."""
    return {
        "level": level,
        "can_write": level == "edit" and not archived,
        "can_comment": at_least(level, "comment") and not archived,
        "can_manage": role == "owner" and not archived,
        "can_restore": level == "edit" and archived,
    }


def load_page(cur, page_id: str, user_id) -> dict | None:
    """Página + rol del usuario en su espacio + nivel efectivo, en UNA consulta (CTE de antecesores)."""
    cur.execute(
        CHAIN_CTE
        + f"""
        SELECT p.*, m.role,
               EXISTS (SELECT 1 FROM favorites f WHERE f.page_id = p.id AND f.user_id = %(user)s) AS is_favorite,
               {EXPLICIT_LEVEL_SQL} AS explicit_level,
               EXISTS (SELECT 1 FROM chain c WHERE c.archived_at IS NOT NULL) AS in_trash
        FROM pages p
        JOIN workspace_members m ON m.workspace_id = p.workspace_id AND m.user_id = %(user)s
        WHERE p.id = %(page)s
        """,
        {"page": page_id, "user": user_id},
    )
    page = cur.fetchone()
    if not page:
        return None
    page["level"] = resolve(page["role"], page.pop("explicit_level"))
    return page


def effective_level(cur, page_id, user_id) -> str:
    """Nivel efectivo (``none`` si no es miembro del espacio o la página no existe)."""
    page = load_page(cur, str(page_id), user_id)
    return page["level"] if page else "none"


def require(cur, page_id: str, user_id, need: str = "view", allow_archived: bool = False) -> dict:
    """Carga la página exigiendo un nivel. Sin acceso → 404; con acceso insuficiente → 403.

    Cualquier escritura (``edit``/``comment``) en una página en la papelera → 409, salvo
    ``allow_archived`` (restaurar y eliminar definitivamente).
    """
    page = load_page(cur, page_id, user_id)
    if not page or page["level"] == "none":
        raise HTTPException(404, NOT_FOUND)
    if not at_least(page["level"], need):
        if need == "edit":
            raise HTTPException(403, "No tienes permiso de edición en esta página")
        raise HTTPException(403, "No tienes permiso para comentar en esta página")
    if need != "view" and page["in_trash"] and not allow_archived:
        raise HTTPException(409, IN_TRASH)
    return page


# --- Mapa de niveles de todo un espacio (listados, búsqueda, papelera) -------------------------
class AccessMap:
    """Niveles de un usuario en todas las páginas de un espacio, calculados con una CTE descendente."""

    def __init__(self, role: str, levels: dict[str, str] | None):
        self.role = role
        self.base = ROLE_LEVEL.get(role, "none")
        self._levels = levels  # None = sin permisos propios: todo vale el rol del espacio

    @property
    def unrestricted(self) -> bool:
        return self._levels is None

    def level(self, page_id) -> str:
        if self._levels is None:
            return self.base
        return self._levels.get(str(page_id), "none")

    def can(self, page_id, need: str = "view") -> bool:
        return at_least(self.level(page_id), need)

    def allowed_ids(self) -> list[str] | None:
        """Ids con al menos «ver», o None si el usuario ve todo el espacio (evita listas enormes)."""
        if self._levels is None:
            return None
        return [pid for pid, level in self._levels.items() if level != "none"]


def accessible_page_levels(cur, workspace_id: str, user_id, role: str | None = None) -> AccessMap:
    if role is None:
        cur.execute(
            "SELECT role FROM workspace_members WHERE workspace_id = %s AND user_id = %s",
            (workspace_id, user_id),
        )
        row = cur.fetchone()
        role = row["role"] if row else None
    if role is None:
        return AccessMap("none", {})
    if role == "owner":
        return AccessMap(role, None)
    cur.execute(
        """
        SELECT EXISTS (
            SELECT 1 FROM page_permissions pp JOIN pages p ON p.id = pp.page_id
            WHERE pp.user_id = %s AND p.workspace_id = %s
        ) AS any
        """,
        (user_id, workspace_id),
    )
    if not cur.fetchone()["any"]:
        return AccessMap(role, None)
    cur.execute(
        """
        WITH RECURSIVE tree AS (
            SELECT p.id, COALESCE(pp.level, %(base)s)::text AS level, 0 AS depth
            FROM pages p
            LEFT JOIN page_permissions pp ON pp.page_id = p.id AND pp.user_id = %(user)s
            WHERE p.workspace_id = %(ws)s AND p.parent_id IS NULL
            UNION ALL
            SELECT p.id, COALESCE(pp.level, t.level)::text, t.depth + 1
            FROM pages p
            JOIN tree t ON p.parent_id = t.id
            LEFT JOIN page_permissions pp ON pp.page_id = p.id AND pp.user_id = %(user)s
            WHERE t.depth < 500
        )
        SELECT id, level FROM tree
        """,
        {"base": ROLE_LEVEL[role], "user": user_id, "ws": workspace_id},
    )
    return AccessMap(role, {str(row["id"]): row["level"] for row in cur.fetchall()})


def accessible_page_ids(cur, workspace_id: str, user_id) -> list[str] | None:
    """Ids visibles para el usuario (None = todas las del espacio)."""
    return accessible_page_levels(cur, workspace_id, user_id).allowed_ids()


# --- Niveles de todos los miembros en una página (gestión y tiempo real) ----------------------
def page_chain(cur, page_id: str) -> list[dict]:
    """Antecesores de la página, desde ella (depth 0) hasta la raíz."""
    cur.execute(CHAIN_CTE + "SELECT id, parent_id, title, icon, kind, depth FROM chain ORDER BY depth", {"page": page_id})
    return cur.fetchall()


def member_levels(cur, page_id: str, workspace_id: str) -> list[dict]:
    """Por cada miembro del espacio: nivel efectivo, origen y nivel propio en esta página."""
    chain = page_chain(cur, page_id)
    by_id = {str(node["id"]): node for node in chain}
    cur.execute(
        "SELECT page_id, user_id, level FROM page_permissions WHERE page_id = ANY(%s)",
        ([node["id"] for node in chain],),
    )
    rows: dict[str, dict[str, str]] = {}
    for row in cur.fetchall():
        rows.setdefault(str(row["user_id"]), {})[str(row["page_id"])] = row["level"]
    cur.execute(
        """
        SELECT u.id, u.name, u.email, m.role
        FROM workspace_members m JOIN users u ON u.id = m.user_id
        WHERE m.workspace_id = %s ORDER BY (m.role = 'owner') DESC, m.joined_at
        """,
        (workspace_id,),
    )
    out = []
    for member in cur.fetchall():
        uid = str(member["id"])
        own = rows.get(uid, {})
        explicit = own.get(str(page_id))
        entry = {
            "user_id": uid, "name": member["name"], "email": member["email"], "role": member["role"],
            "explicit": None if member["role"] == "owner" else explicit,
            "level": None, "source": None, "inherited_from": None,
            "workspace_level": ROLE_LEVEL.get(member["role"], "none"),
        }
        if member["role"] == "owner":
            entry.update(level="edit", source="owner")
        else:
            for node in chain:
                level = own.get(str(node["id"]))
                if level is None:
                    continue
                if node["depth"] == 0:
                    entry.update(level=level, source="own")
                else:
                    origin = by_id[str(node["id"])]
                    entry.update(level=level, source="inherited",
                                 inherited_from={"id": origin["id"], "title": origin["title"], "icon": origin["icon"]})
                break
            else:
                entry.update(level=ROLE_LEVEL.get(member["role"], "none"), source="workspace")
        out.append(entry)
    return out


def levels_by_user(cur, page_id: str, workspace_id: str) -> dict[str, str]:
    return {m["user_id"]: m["level"] for m in member_levels(cur, page_id, workspace_id)}


# --- Breadcrumbs y redacción de contenido ---------------------------------------------------
def visible_breadcrumbs(cur, page_id: str, role: str, user_id) -> tuple[list[dict], bool]:
    """Antecesores de la página (raíz → padre) con «…» en los que el usuario no puede ver.

    Devuelve (crumbs, parent_visible). Los antecesores ocultos no exponen id ni título.
    """
    cur.execute(
        CHAIN_CTE
        + """
        SELECT c.id, c.title, c.icon, c.depth, pp.level
        FROM chain c LEFT JOIN page_permissions pp ON pp.page_id = c.id AND pp.user_id = %(user)s
        ORDER BY c.depth DESC
        """,
        {"page": page_id, "user": user_id},
    )
    nodes = cur.fetchall()
    level = ROLE_LEVEL.get(role, "none")
    crumbs: list[dict] = []
    parent_visible = True
    for node in nodes:
        level = "edit" if role == "owner" else (node["level"] or level)
        if node["depth"] == 0:
            break
        visible = level != "none"
        if node["depth"] == 1:
            parent_visible = visible
        if visible:
            crumbs.append({"id": node["id"], "title": node["title"], "icon": node["icon"]})
        elif not crumbs or crumbs[-1]["id"] is not None:
            crumbs.append({"id": None, "title": HIDDEN_TITLE, "icon": None, "restricted": True})
    return crumbs, parent_visible


_MENTION_RE = re.compile(
    r'(<a class="mention" data-page-id="([0-9a-f-]{36})" href="#/p/[0-9a-f-]{36}">)(.*?)(</a>)', re.S
)
HIDDEN_MENTION = "📄 Página"


class VisibleSet:
    """Acceso reducido a un conjunto de páginas (las referenciadas por un mensaje); mismo contrato
    que AccessMap para redact_block/redact_html."""

    unrestricted = False

    def __init__(self, allowed):
        self.allowed = {str(pid) for pid in allowed}

    def can(self, page_id, need: str = "view") -> bool:
        return str(page_id) in self.allowed


DENY_ALL = VisibleSet(())


def referenced_pages(block: dict) -> set[str]:
    """Páginas cuyo título puede aparecer en un bloque: destino de subpágina y menciones."""
    refs: set[str] = set()
    if block.get("type") == "child_page":
        target = (block.get("props") or {}).get("page_id")
        if target:
            refs.add(str(target).lower())
    content = block.get("content") or ""
    if 'class="mention"' in content:
        refs.update(m.group(2) for m in _MENTION_RE.finditer(content))
    return refs


def visible_for_users(cur, workspace_id: str, page_ids, user_ids) -> dict[str, VisibleSet]:
    """Para cada usuario, cuáles de ``page_ids`` puede ver (3 consultas por página referenciada,
    independientemente del número de usuarios). Páginas inexistentes o de otro espacio: ocultas."""
    ids = sorted({str(p) for p in page_ids})
    allowed: dict[str, set] = {str(u): set() for u in user_ids}
    if not ids:
        return {u: VisibleSet(a) for u, a in allowed.items()}
    cur.execute("SELECT id FROM pages WHERE id = ANY(%s::uuid[]) AND workspace_id = %s", (ids, workspace_id))
    existing = [str(row["id"]) for row in cur.fetchall()]
    for pid in existing:
        levels = levels_by_user(cur, pid, workspace_id)
        for uid in allowed:
            if levels.get(uid, "none") != "none":
                allowed[uid].add(pid)
    return {u: VisibleSet(a) for u, a in allowed.items()}


def redact_html(content: str, access: AccessMap) -> str:
    """El texto de las menciones a páginas sin acceso (copia del título) se sustituye."""
    if access.unrestricted or 'class="mention"' not in (content or ""):
        return content

    def repl(match):
        if access.can(match.group(2)):
            return match.group(0)
        return match.group(1) + HIDDEN_MENTION + match.group(4)

    return _MENTION_RE.sub(repl, content)


def redact_block(block: dict, access: AccessMap) -> dict:
    """Copia del bloque sin títulos de páginas inaccesibles (subpáginas y menciones)."""
    if access.unrestricted:
        return block
    if block.get("type") == "child_page":
        target = (block.get("props") or {}).get("page_id")
        if target and not access.can(target):
            return {**block, "props": {"restricted": True}}
        return block
    content = block.get("content")
    if content and 'class="mention"' in content:
        return {**block, "content": redact_html(content, access)}
    return block
