from fastapi import APIRouter, Cookie, HTTPException, Response

from ..config import SESSION_DAYS
from ..db import transaction
from ..deps import SESSION_COOKIE, CurrentUser
from ..schemas import LoginIn, RegisterIn
from ..security import hash_password, new_session_token, verify_password
from ..services import create_welcome_page, create_workspace

router = APIRouter(prefix="/api", tags=["auth"])


def _start_session(response: Response, cur, user_id) -> None:
    token = new_session_token()
    cur.execute(
        "INSERT INTO sessions (token, user_id, expires_at) VALUES (%s, %s, now() + make_interval(days => %s))",
        (token, user_id, SESSION_DAYS),
    )
    response.set_cookie(
        SESSION_COOKIE, token, max_age=SESSION_DAYS * 86400, httponly=True, samesite="lax"
    )


@router.post("/auth/register", status_code=201)
def register(body: RegisterIn, response: Response):
    email = body.email.strip().lower()
    if "@" not in email:
        raise HTTPException(422, "Correo no válido")
    with transaction() as cur:
        cur.execute("SELECT id FROM users WHERE email = %s", (email,))
        if cur.fetchone():
            raise HTTPException(409, "Ese correo ya está registrado")
        cur.execute(
            "INSERT INTO users (email, name, password_hash) VALUES (%s, %s, %s) RETURNING id, email, name",
            (email, body.name.strip(), hash_password(body.password)),
        )
        user = cur.fetchone()
        workspace_id = create_workspace(cur, user["id"], "Mi espacio de trabajo")
        create_welcome_page(cur, workspace_id, user["id"])
        _start_session(response, cur, user["id"])
    return user


@router.post("/auth/login")
def login(body: LoginIn, response: Response):
    email = body.email.strip().lower()
    with transaction() as cur:
        cur.execute("SELECT id, email, name, password_hash FROM users WHERE email = %s", (email,))
        row = cur.fetchone()
        if not row or not verify_password(body.password, row["password_hash"]):
            raise HTTPException(401, "Correo o contraseña incorrectos")
        _start_session(response, cur, row["id"])
    return {"id": row["id"], "email": row["email"], "name": row["name"]}


@router.post("/auth/logout")
def logout(response: Response, notion_session: str | None = Cookie(default=None)):
    if notion_session:
        with transaction() as cur:
            cur.execute("DELETE FROM sessions WHERE token = %s", (notion_session,))
    response.delete_cookie(SESSION_COOKIE)
    return {"ok": True}


@router.get("/me")
def me(user: CurrentUser):
    with transaction() as cur:
        cur.execute(
            """
            SELECT w.id, w.name, m.role
            FROM workspace_members m JOIN workspaces w ON w.id = m.workspace_id
            WHERE m.user_id = %s ORDER BY w.created_at
            """,
            (user["id"],),
        )
        workspaces = cur.fetchall()
    return {"user": user, "workspaces": workspaces}
