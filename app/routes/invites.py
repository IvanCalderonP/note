import hashlib
import re
import secrets

from fastapi import APIRouter, Cookie, HTTPException

from .. import access_sync
from ..db import transaction
from ..deps import CurrentUser, parse_uuid, workspace_role
from ..schemas import InviteLinkIn

router = APIRouter(prefix="/api", tags=["invites"])

TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{20,128}$")
INVALID_LINK = "El enlace de invitación no es válido o fue revocado"
ROLE_RANK = {"viewer": 1, "editor": 2, "owner": 3}


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def _owner_only(cur, workspace_id: str, user_id) -> None:
    if workspace_role(cur, workspace_id, user_id) != "owner":
        raise HTTPException(403, "Solo el propietario puede gestionar el enlace de invitación")


def _active_invite(cur, token: str) -> dict:
    """Devuelve la invitación vigente del token o lanza 404/410. Solo se compara su hash."""
    if not TOKEN_RE.fullmatch(token or ""):
        raise HTTPException(404, INVALID_LINK)
    cur.execute(
        """
        SELECT i.id, i.workspace_id, i.role, i.expires_at, w.name AS workspace_name,
               u.name AS inviter_name, (i.expires_at IS NOT NULL AND i.expires_at <= now()) AS expired
        FROM workspace_invites i
        JOIN workspaces w ON w.id = i.workspace_id
        LEFT JOIN users u ON u.id = i.created_by
        WHERE i.token_hash = %s AND i.revoked_at IS NULL
        """,
        (_hash(token),),
    )
    invite = cur.fetchone()
    if not invite:
        raise HTTPException(404, INVALID_LINK)
    if invite["expired"]:
        raise HTTPException(410, "El enlace de invitación ha caducado. Pide uno nuevo al propietario.")
    return invite


def _public_link(row: dict | None) -> dict | None:
    if not row:
        return None
    return {k: row[k] for k in ("id", "role", "created_at", "expires_at")}


@router.get("/workspaces/{workspace_id}/invite-link")
def get_invite_link(workspace_id: str, user: CurrentUser):
    wid = parse_uuid(workspace_id)
    with transaction() as cur:
        _owner_only(cur, wid, user["id"])
        cur.execute(
            """
            SELECT id, role, created_at, expires_at FROM workspace_invites
            WHERE workspace_id = %s AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at > now())
            ORDER BY created_at DESC LIMIT 1
            """,
            (wid,),
        )
        return {"invite": _public_link(cur.fetchone())}


@router.post("/workspaces/{workspace_id}/invite-link", status_code=201)
def create_invite_link(workspace_id: str, body: InviteLinkIn, user: CurrentUser):
    """Crea un enlace nuevo y revoca el anterior. El token solo se devuelve en esta respuesta."""
    wid = parse_uuid(workspace_id)
    token = secrets.token_urlsafe(32)
    with transaction() as cur:
        _owner_only(cur, wid, user["id"])
        cur.execute(
            "UPDATE workspace_invites SET revoked_at = now() WHERE workspace_id = %s AND revoked_at IS NULL",
            (wid,),
        )
        cur.execute(
            """
            INSERT INTO workspace_invites (workspace_id, token_hash, role, created_by, expires_at)
            VALUES (%s, %s, %s, %s,
                    CASE WHEN %s::int IS NULL THEN NULL ELSE now() + make_interval(days => %s::int) END)
            RETURNING id, role, created_at, expires_at
            """,
            (wid, _hash(token), body.role, user["id"], body.expires_in_days, body.expires_in_days),
        )
        invite = cur.fetchone()
    return {**_public_link(invite), "token": token, "path": f"/join/{token}"}


@router.delete("/workspaces/{workspace_id}/invite-link")
def revoke_invite_link(workspace_id: str, user: CurrentUser):
    wid = parse_uuid(workspace_id)
    with transaction() as cur:
        _owner_only(cur, wid, user["id"])
        cur.execute(
            "UPDATE workspace_invites SET revoked_at = now() WHERE workspace_id = %s AND revoked_at IS NULL",
            (wid,),
        )
    return {"ok": True}


@router.get("/invites/{token}")
def invite_info(token: str, notion_session: str | None = Cookie(default=None)):
    """Información mínima para la pantalla de invitación; no requiere sesión."""
    with transaction() as cur:
        invite = _active_invite(cur, token)
        current_role = None
        if notion_session:
            cur.execute(
                """
                SELECT m.role FROM sessions s
                JOIN workspace_members m ON m.user_id = s.user_id AND m.workspace_id = %s
                WHERE s.token = %s AND s.expires_at > now()
                """,
                (invite["workspace_id"], notion_session),
            )
            row = cur.fetchone()
            current_role = row["role"] if row else None
    return {
        "workspace_name": invite["workspace_name"],
        "inviter_name": invite["inviter_name"],
        "role": invite["role"],
        "expires_at": invite["expires_at"],
        "current_role": current_role,
    }


@router.post("/invites/{token}/accept")
def accept_invite(token: str, user: CurrentUser):
    with transaction() as cur:
        invite = _active_invite(cur, token)
        cur.execute(
            "SELECT role FROM workspace_members WHERE workspace_id = %s AND user_id = %s FOR UPDATE",
            (invite["workspace_id"], user["id"]),
        )
        member = cur.fetchone()
        previous = member["role"] if member else None
        role = previous
        if previous is None:
            cur.execute(
                "INSERT INTO workspace_members (workspace_id, user_id, role) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                (invite["workspace_id"], user["id"], invite["role"]),
            )
            role = invite["role"]
        elif ROLE_RANK[invite["role"]] > ROLE_RANK[previous]:
            # Nunca se degrada un rol; el enlace de editor sí asciende a un lector.
            cur.execute(
                "UPDATE workspace_members SET role = %s WHERE workspace_id = %s AND user_id = %s",
                (invite["role"], invite["workspace_id"], user["id"]),
            )
            role = invite["role"]
    if role != previous:
        # Alta o ascenso: cambia el nivel heredado del espacio; se reevalúan sus sockets abiertos.
        access_sync.recheck(invite["workspace_id"], None, [user["id"]])
    return {
        "workspace": {"id": invite["workspace_id"], "name": invite["workspace_name"], "role": role},
        "already_member": previous is not None,
        "previous_role": previous,
    }
