from typing import Any, Literal, Optional

from pydantic import BaseModel, Field


class RegisterIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    email: str = Field(min_length=5, max_length=190)
    password: str = Field(min_length=6, max_length=200)


class LoginIn(BaseModel):
    email: str
    password: str


class WorkspaceIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class MemberIn(BaseModel):
    email: str
    role: Literal["editor", "viewer"] = "editor"


class PageCreate(BaseModel):
    kind: Literal["page", "database"] = "page"
    parent_id: Optional[str] = None
    title: str = Field(default="", max_length=300)
    icon: Optional[str] = Field(default=None, max_length=32)


class PageUpdate(BaseModel):
    title: Optional[str] = Field(default=None, max_length=300)
    icon: Optional[str] = Field(default=None, max_length=32)
    cover: Optional[str] = Field(default=None, max_length=500)
    parent_id: Optional[str] = None


class FavoriteIn(BaseModel):
    value: bool


class BlockCreate(BaseModel):
    type: str = "paragraph"
    content: str = Field(default="", max_length=50_000)
    props: dict[str, Any] = Field(default_factory=dict)
    parent_block_id: Optional[str] = None
    after_id: Optional[str] = None


class BlockUpdate(BaseModel):
    type: Optional[str] = None
    content: Optional[str] = Field(default=None, max_length=50_000)
    props: Optional[dict[str, Any]] = None


class BlockMove(BaseModel):
    parent_block_id: Optional[str] = None
    after_id: Optional[str] = None


class CommentIn(BaseModel):
    body: str = Field(min_length=1, max_length=5_000)


class DatabaseUpdate(BaseModel):
    props_def: Optional[list[dict[str, Any]]] = None
    views: Optional[list[dict[str, Any]]] = None


class RowCreate(BaseModel):
    title: str = Field(default="", max_length=300)
    icon: Optional[str] = Field(default=None, max_length=32)
    properties: dict[str, Any] = Field(default_factory=dict)


class RowUpdate(BaseModel):
    title: Optional[str] = Field(default=None, max_length=300)
    icon: Optional[str] = Field(default=None, max_length=32)
    properties: Optional[dict[str, Any]] = None


class InviteLinkIn(BaseModel):
    role: Literal["editor", "viewer"] = "editor"
    expires_in_days: Optional[int] = Field(default=None, ge=1, le=365)
