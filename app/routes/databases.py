from fastapi import APIRouter, HTTPException
from psycopg.types.json import Jsonb

from ..db import transaction
from ..deps import ClientId, CurrentUser, page_access, parse_uuid
from ..realtime import hub
from ..schemas import DatabaseUpdate, RowCreate, RowUpdate
from ..services import (
    apply_view,
    clean_database_definition,
    clean_row_properties,
    serialize_row,
)

router = APIRouter(prefix="/api", tags=["databases"])


def _database_page(cur, page_id: str, user_id, write: bool = False) -> dict:
    page = page_access(cur, page_id, user_id, write=write)
    if page["kind"] != "database":
        raise HTTPException(400, "La página no es una base de datos")
    return page


@router.patch("/databases/{page_id}")
def update_database(page_id: str, body: DatabaseUpdate, user: CurrentUser):
    with transaction() as cur:
        page = _database_page(cur, parse_uuid(page_id), user["id"], write=True)
        cur.execute("SELECT props_def, views FROM databases WHERE page_id = %s", (page["id"],))
        current = cur.fetchone()
        props_def = body.props_def if body.props_def is not None else current["props_def"]
        views = body.views if body.views is not None else current["views"]
        props, views = clean_database_definition(props_def, views)

        kept = {p["id"] for p in props}
        removed = [p["id"] for p in current["props_def"] if p["id"] not in kept]
        if removed:
            cur.execute(
                "UPDATE pages SET properties = properties - %s::text[] WHERE parent_id = %s AND kind = 'row'",
                (removed, page["id"]),
            )
        cur.execute(
            "UPDATE databases SET props_def = %s, views = %s WHERE page_id = %s RETURNING props_def, views",
            (Jsonb(props), Jsonb(views), page["id"]),
        )
        definition = cur.fetchone()
        cur.execute("UPDATE pages SET updated_at = now() WHERE id = %s", (page["id"],))
    return definition


@router.get("/databases/{page_id}/rows")
def list_rows(page_id: str, user: CurrentUser, view_id: str | None = None):
    with transaction() as cur:
        page = _database_page(cur, parse_uuid(page_id), user["id"])
        cur.execute("SELECT props_def, views FROM databases WHERE page_id = %s", (page["id"],))
        database = cur.fetchone()
        view = next((v for v in database["views"] if v["id"] == view_id), None)
        if view is None and database["views"]:
            view = database["views"][0]
        cur.execute(
            """
            SELECT * FROM pages
            WHERE parent_id = %s AND kind = 'row' AND archived_at IS NULL
            ORDER BY created_at
            """,
            (page["id"],),
        )
        rows = [serialize_row(row, database["props_def"]) for row in cur.fetchall()]
    if view:
        rows = apply_view(rows, database["props_def"], view)
    return {"database": database, "view": view, "rows": rows}


@router.post("/databases/{page_id}/rows", status_code=201)
def create_row(page_id: str, body: RowCreate, user: CurrentUser):
    with transaction() as cur:
        page = _database_page(cur, parse_uuid(page_id), user["id"], write=True)
        cur.execute("SELECT props_def FROM databases WHERE page_id = %s", (page["id"],))
        props_def = cur.fetchone()["props_def"]
        properties = clean_row_properties(props_def, body.properties)
        cur.execute(
            """
            INSERT INTO pages (workspace_id, parent_id, kind, title, icon, properties, created_by)
            VALUES (%s, %s, 'row', %s, %s, %s, %s) RETURNING *
            """,
            (page["workspace_id"], page["id"], body.title.strip(), body.icon, Jsonb(properties), user["id"]),
        )
        row = cur.fetchone()
    return serialize_row(row, props_def)


@router.patch("/rows/{row_id}")
def update_row(row_id: str, body: RowUpdate, user: CurrentUser, client_id: ClientId):
    rid = parse_uuid(row_id)
    fields = body.model_fields_set
    with transaction() as cur:
        row = page_access(cur, rid, user["id"], write=True)
        if row["kind"] != "row":
            raise HTTPException(400, "La página no es una fila de base de datos")
        cur.execute("SELECT props_def FROM databases WHERE page_id = %s", (row["parent_id"],))
        props_def = cur.fetchone()["props_def"]

        assignments: list[str] = []
        params: list = []
        if "title" in fields and body.title is not None:
            hub.assert_title_unlocked(row["id"], user["id"], client_id)
            assignments.append("title = %s")
            params.append(body.title.strip())
        if "icon" in fields:
            assignments.append("icon = %s")
            params.append(body.icon or None)
        if body.properties is not None:
            cleaned = clean_row_properties(props_def, body.properties)
            if cleaned:
                assignments.append("properties = properties || %s::jsonb")
                params.append(Jsonb(cleaned))
        if assignments:
            cur.execute(
                f"UPDATE pages SET {', '.join(assignments)}, updated_at = now() WHERE id = %s RETURNING *",
                (*params, rid),
            )
            row = cur.fetchone()
    return serialize_row(row, props_def)
