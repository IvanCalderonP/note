from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query

from .. import access_sync, permissions
from ..db import transaction
from ..deps import CurrentUser, parse_uuid, workspace_role
from .. import search as engine
from ..schemas import MemberIn, WorkspaceIn
from ..services import create_welcome_page, create_workspace

router = APIRouter(prefix="/api/workspaces", tags=["workspaces"])


@router.post("", status_code=201)
def new_workspace(body: WorkspaceIn, user: CurrentUser):
    with transaction() as cur:
        workspace_id = create_workspace(cur, user["id"], body.name.strip())
        create_welcome_page(cur, workspace_id, user["id"])
        cur.execute("SELECT id, name, role FROM workspaces w JOIN workspace_members m ON m.workspace_id = w.id WHERE w.id = %s AND m.user_id = %s", (workspace_id, user["id"]))
        return cur.fetchone()


@router.patch("/{workspace_id}")
def rename_workspace(workspace_id: str, body: WorkspaceIn, user: CurrentUser):
    wid = parse_uuid(workspace_id)
    with transaction() as cur:
        if workspace_role(cur, wid, user["id"]) != "owner":
            raise HTTPException(403, "Solo el propietario puede cambiar el nombre")
        cur.execute("UPDATE workspaces SET name = %s WHERE id = %s RETURNING id, name", (body.name.strip(), wid))
        return cur.fetchone()


@router.get("/{workspace_id}/members")
def list_members(workspace_id: str, user: CurrentUser):
    wid = parse_uuid(workspace_id)
    with transaction() as cur:
        workspace_role(cur, wid, user["id"])
        cur.execute(
            """
            SELECT u.id, u.name, u.email, m.role
            FROM workspace_members m JOIN users u ON u.id = m.user_id
            WHERE m.workspace_id = %s ORDER BY m.joined_at
            """,
            (wid,),
        )
        return cur.fetchall()


@router.post("/{workspace_id}/members", status_code=201)
def add_member(workspace_id: str, body: MemberIn, user: CurrentUser):
    wid = parse_uuid(workspace_id)
    email = body.email.strip().lower()
    with transaction() as cur:
        if workspace_role(cur, wid, user["id"]) != "owner":
            raise HTTPException(403, "Solo el propietario puede invitar miembros")
        cur.execute("SELECT id, name, email FROM users WHERE email = %s", (email,))
        target = cur.fetchone()
        if not target:
            raise HTTPException(404, "No existe un usuario con ese correo. Debe registrarse primero.")
        cur.execute(
            """
            INSERT INTO workspace_members (workspace_id, user_id, role) VALUES (%s, %s, %s)
            ON CONFLICT (workspace_id, user_id) DO UPDATE SET role = EXCLUDED.role
                WHERE workspace_members.role <> 'owner'
            """,
            (wid, target["id"], body.role),
        )
    # Cambiar el rol cambia el nivel heredado del espacio: se reevalúan sus sockets abiertos.
    access_sync.recheck(wid, None, [target["id"]])
    return {**target, "role": body.role}


@router.delete("/{workspace_id}/members/{member_id}")
def remove_member(workspace_id: str, member_id: str, user: CurrentUser):
    wid = parse_uuid(workspace_id)
    mid = parse_uuid(member_id)
    with transaction() as cur:
        if workspace_role(cur, wid, user["id"]) != "owner":
            raise HTTPException(403, "Solo el propietario puede quitar miembros")
        if mid == str(user["id"]):
            raise HTTPException(400, "El propietario no puede quitarse a sí mismo")
        cur.execute("DELETE FROM workspace_members WHERE workspace_id = %s AND user_id = %s AND role <> 'owner'", (wid, mid))
        if cur.rowcount:
            # Sus permisos por página en este espacio dejan de tener sentido (no se reactivan si vuelve).
            cur.execute(
                "DELETE FROM page_permissions pp USING pages p WHERE p.id = pp.page_id AND p.workspace_id = %s AND pp.user_id = %s",
                (wid, mid),
            )
    access_sync.recheck(wid, None, [mid])
    return {"ok": True}


@router.get("/{workspace_id}/pages")
def sidebar_pages(workspace_id: str, user: CurrentUser):
    """Páginas visibles para el usuario (nivel efectivo distinto de «Sin acceso»).

    Si una página visible cuelga de otra sin acceso, se devuelve con ``parent_id`` nulo y
    ``shared: true`` (la barra lateral la muestra en «Compartido contigo») sin exponer el padre.
    """
    wid = parse_uuid(workspace_id)
    with transaction() as cur:
        role = workspace_role(cur, wid, user["id"])
        access = permissions.accessible_page_levels(cur, wid, user["id"], role)
        cur.execute(
            """
            SELECT p.id, p.parent_id, p.kind, p.title, p.icon, p.position, p.updated_at,
                   EXISTS (SELECT 1 FROM favorites f WHERE f.page_id = p.id AND f.user_id = %s) AS is_favorite,
                   EXISTS (SELECT 1 FROM page_permissions pp WHERE pp.page_id = p.id) AS custom_permissions
            FROM pages p
            WHERE p.workspace_id = %s AND p.archived_at IS NULL AND p.kind <> 'row'
            ORDER BY p.position
            """,
            (user["id"], wid),
        )
        out = []
        for page in cur.fetchall():
            level = access.level(page["id"])
            if level == "none":
                continue
            page["level"] = level
            page["shared"] = False
            if page["parent_id"] is not None and not access.can(page["parent_id"]):
                page["parent_id"] = None
                page["shared"] = True
            out.append(page)
        return out


@router.get("/{workspace_id}/trash")
def trash(workspace_id: str, user: CurrentUser):
    """Solo lo que el usuario puede ver. Se listan las raíces archivadas de su visibilidad."""
    wid = parse_uuid(workspace_id)
    with transaction() as cur:
        role = workspace_role(cur, wid, user["id"])
        access = permissions.accessible_page_levels(cur, wid, user["id"], role)
        cur.execute(
            """
            SELECT p.id, p.kind, p.title, p.icon, p.archived_at, p.parent_id,
                   (parent.archived_at IS NOT NULL) AS parent_archived
            FROM pages p
            LEFT JOIN pages parent ON parent.id = p.parent_id
            WHERE p.workspace_id = %s AND p.archived_at IS NOT NULL
            ORDER BY p.archived_at DESC
            """,
            (wid,),
        )
        out = []
        for page in cur.fetchall():
            if not access.can(page["id"]):
                continue
            if page["parent_archived"] and access.can(page["parent_id"]):
                continue  # se restaura junto con su padre visible
            level = access.level(page["id"])
            out.append({
                "id": page["id"], "kind": page["kind"], "title": page["title"], "icon": page["icon"],
                "archived_at": page["archived_at"], "level": level,
            })
        return out


# --- Búsqueda (contrato v2, ver app/search.py y README) --------------------------
@router.get("/{workspace_id}/search")
def search(
    workspace_id: str,
    user: CurrentUser,
    q: Annotated[str, Query(max_length=engine.SEARCH_MAX)] = "",
    type: Literal["all", "pages", "sections", "content"] = "all",
    page_id: Annotated[str | None, Query(max_length=64)] = None,
    limit: Annotated[int | None, Query(ge=1, le=engine.MAX_LIMIT)] = None,
    offset: Annotated[int, Query(ge=0, le=engine.MAX_OFFSET)] = 0,
):
    wid = parse_uuid(workspace_id)
    pid = parse_uuid(page_id) if page_id else None
    query = engine.SearchQuery(q)
    scope = query.scope or type
    want = {cat: scope in ("all", cat) for cat in engine.CATEGORIES}
    if pid:
        want["pages"] = False  # «En esta página»: solo secciones y contenido de la página
    limits = {cat: limit or engine.DEFAULT_LIMITS[cat] for cat in engine.CATEGORIES}
    result = {
        "version": engine.SEARCH_VERSION,
        "mode": "search",
        "query": {
            "q": q, "type": scope, "operator": query.operator, "page_id": pid,
            "phrases": query.phrases, "words": query.words, "too_short": query.too_short,
        },
        "pages": [], "sections": [], "content": [], "recent": [], "favorites": [],
        "totals": {cat: 0 for cat in engine.CATEGORIES},
        "has_more": {cat: False for cat in engine.CATEGORIES},
        "capped": {cat: False for cat in engine.CATEGORIES},
        "limits": limits,
        "offset": offset,
    }
    with transaction() as cur:
        role = workspace_role(cur, wid, user["id"])
        access = permissions.accessible_page_levels(cur, wid, user["id"], role)
        # Solo páginas con acceso; los antecesores sin acceso aparecen como «…» en las rutas.
        index = engine.PageIndex(engine.load_pages(cur, wid, user["id"]), access)
        if pid and pid not in index.by_id:
            raise HTTPException(404, "Página no encontrada")

        def window(cat, items):
            result["totals"][cat] = len(items)
            result["has_more"][cat] = offset + limits[cat] < len(items)
            return items[offset:offset + limits[cat]]

        if query.too_short:
            if pid:  # índice de la página: sus títulos en orden de documento
                result["mode"] = "outline"
                rows = window("sections", engine.page_outline(cur, pid, access))
                paths = engine.outline_context(cur, [pid], access)
                result["sections"] = [
                    engine.section_item(index, {"row": row, "text": engine.block_text(row), "ranges": []}, paths)
                    for row in rows
                ]
            else:
                result["mode"] = "recent"
                pages = index.pages  # por updated_at DESC
                result["recent"] = [index.summary(p) for p in pages[:engine.RECENT_LIMIT]]
                result["favorites"] = [index.summary(p) for p in pages if p["is_favorite"]][:engine.FAVORITES_LIMIT]
            return result

        if want["pages"]:
            result["pages"] = window("pages", engine.search_pages(index, query))
        if want["sections"] or want["content"]:
            found = engine.fetch_block_candidates(
                cur, wid, query, pid, want["sections"], want["content"], access.allowed_ids()
            )
            for cat in ("sections", "content"):
                if not access.unrestricted:
                    # El texto de menciones a páginas sin acceso no es buscable ni aparece en fragmentos.
                    for row in found[cat]:
                        row["content"] = permissions.redact_html(row["content"], access)
                if len(found[cat]) > engine.BLOCK_CANDIDATES:
                    found[cat] = found[cat][:engine.BLOCK_CANDIDATES]
                    result["capped"][cat] = True
            sections = window("sections", engine.rank_sections(index, query, found["sections"])) if want["sections"] else []
            content = window("content", engine.rank_content(index, query, found["content"])) if want["content"] else []
            page_ids = list({hit["row"]["page_id"] for hit in sections + content})
            paths = engine.outline_context(cur, page_ids, access)
            result["sections"] = [engine.section_item(index, hit, paths) for hit in sections]
            result["content"] = [engine.content_item(index, hit, paths) for hit in content]
    return result
