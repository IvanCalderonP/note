"""Representación intermedia común a todos los conversores (Markdown, HTML, CSV y PDF).

Los conversores producen `Doc` con bloques `B` cuyo `content` es HTML en línea *sin* sanear todavía:
los enlaces internos se guardan como marcadores (`link_token`) que se resuelven cuando ya existen
los UUID de todas las páginas importadas. Todo pasa por `clean_block`/`sanitize_html` al insertar.
"""

import html
import re
from dataclasses import dataclass, field
from typing import Any

from fastapi import HTTPException

# Límites anti-DoS (además de los del archivo comprimido, ver archive.py).
MAX_BLOCKS_PER_PAGE = 5000
MAX_DEPTH = 20
MAX_PAGES = 10000
MAX_COLUMNS = 100
MAX_CONTENT = 50_000
MAX_TITLE = 300
MAX_WARNINGS_RETURNED = 100

HASH_RE = re.compile(r"(?:\s|_)?([0-9a-f]{32})$", re.I)
ANY_HASH_RE = re.compile(r"(?<![0-9a-f])([0-9a-f]{32})(?![0-9a-f])", re.I)
LINK_TOKEN_RE = re.compile("\ue000(\\d+)\ue001")

CODE_LANGUAGES = {
    "plaintext", "python", "javascript", "typescript", "html", "css", "sql", "bash", "json", "java",
    "c", "cpp", "csharp", "go", "rust", "php", "markdown",
}
CODE_ALIASES = {
    "plain": "plaintext", "plain text": "plaintext", "text": "plaintext", "txt": "plaintext", "": "plaintext",
    "py": "python", "python3": "python", "js": "javascript", "jsx": "javascript", "node": "javascript",
    "ecmascript": "javascript", "ts": "typescript", "tsx": "typescript", "htm": "html", "xml": "html",
    "xhtml": "html", "scss": "css", "sass": "css", "less": "css", "postgresql": "sql", "postgres": "sql",
    "mysql": "sql", "plsql": "sql", "sh": "bash", "shell": "bash", "zsh": "bash", "console": "bash",
    "json5": "json", "c++": "cpp", "cc": "cpp", "c#": "csharp", "cs": "csharp", "golang": "go",
    "rs": "rust", "md": "markdown",
}


def code_language(value: str | None) -> str:
    lang = (value or "").strip().lower()
    lang = CODE_ALIASES.get(lang, lang)
    return lang if lang in CODE_LANGUAGES else "plaintext"


def fail(message: str, status: int = 422):
    raise HTTPException(status, message)


def clean_title(stem: str) -> str:
    """«Mi página 0123…cdef» → «Mi página» (sin el hash de 32 hex que añade Notion)."""
    title = HASH_RE.sub("", stem.strip()).strip()
    return title or stem.strip()


def text_escape(value: str) -> str:
    return html.escape(value or "", quote=False)


@dataclass
class TableData:
    header: list[str]
    rows: list[list[str]]
    refs: list[Any] = field(default_factory=list)  # por fila: (src_dir, href) del primer enlace o None
    title: str = ""
    src_dir: str = ""


@dataclass
class B:
    """Bloque intermedio. `kind` especiales: ref (enlace en su línea), table, node (subpágina)."""
    type: str
    content: str = ""
    props: dict = field(default_factory=dict)
    children: list["B"] = field(default_factory=list)
    src: str = ""          # image/file/ref: destino tal como aparece en el documento
    src_dir: str = ""      # carpeta virtual del documento (para resolver rutas relativas)
    label: str = ""        # texto del enlace/pie
    table: TableData | None = None
    node: Any = None


@dataclass
class Doc:
    title: str = ""
    icon: str | None = None
    blocks: list[B] = field(default_factory=list)
    prop_pairs: list[tuple[str, str]] = field(default_factory=list)
    prop_blocks: list[B] = field(default_factory=list)  # las mismas líneas como párrafos (si no es fila)
    is_database: bool = False   # HTML de una base de datos a página completa
    fmt: str = ""


class Links:
    """Enlaces internos pendientes: el marcador se sustituye por una mención o por texto plano."""

    def __init__(self):
        self.items: list[tuple[str, str, str]] = []

    def token(self, src_dir: str, href: str, label_html: str) -> str:
        self.items.append((src_dir, href, label_html))
        return f"\ue000{len(self.items) - 1}\ue001"


@dataclass
class Warnings:
    items: list[str] = field(default_factory=list)
    seen: set = field(default_factory=set)
    total: int = 0

    def add(self, message: str):
        if message in self.seen:
            return
        self.seen.add(message)
        self.total += 1
        if len(self.items) < MAX_WARNINGS_RETURNED:
            self.items.append(message)
