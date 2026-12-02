"""Reconstruye el árbol de una exportación de Notion y lo escribe en la base de datos.

Fases (todas dentro de la misma transacción, que abre la ruta):
  0. Leer y convertir cada documento (.md/.html/.csv/.pdf) a la representación intermedia.
  1. Árbol: «Título <hash>.ext» + carpeta homónima «Título <hash>/» con los hijos; bases de datos
     (CSV, HTML de colección o tablas) con sus filas; páginas contenedoras y orden alfabético.
  2. Crear todas las páginas (ya existen todos los UUID).
  3. Insertar los bloques: los enlaces internos se convierten en menciones o subpáginas.
Los archivos adjuntos se copian a UPLOAD_DIR; si algo falla, `discard_files()` los borra.
"""

import html
import posixpath
import re
import shutil
import unicodedata
import uuid
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote

from fastapi import HTTPException
from psycopg.types.json import Jsonb

from ..config import MAX_UPLOAD_BYTES, UPLOAD_DIR
from ..services import (
    DEFAULT_ICONS,
    clean_block,
    clean_database_definition,
    clean_row_properties,
    insert_block,
    insert_page,
    next_page_position,
)
from .archive import FileSet
from .htmlconv import parse_html
from .markdown import parse_markdown
from .model import (
    ANY_HASH_RE,
    HASH_RE,
    LINK_TOKEN_RE,
    MAX_BLOCKS_PER_PAGE,
    MAX_CONTENT,
    MAX_DEPTH,
    MAX_PAGES,
    MAX_TITLE,
    B,
    Doc,
    Links,
    Warnings,
    clean_title,
    fail,
    text_escape,
)
from .pdf import PdfProblem, parse_pdf
from .tables import build_database, default_database_views, parse_csv

DOC_EXT = {".md": "md", ".markdown": "md", ".html": "html", ".htm": "html"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
DANGEROUS_EXT = {
    ".exe", ".dll", ".bat", ".cmd", ".com", ".scr", ".msi", ".ps1", ".vbs", ".vbe", ".js", ".mjs",
    ".jse", ".wsf", ".jar", ".sh", ".php", ".phtml", ".html", ".htm", ".xhtml", ".svg", ".svgz",
    ".hta", ".cpl", ".reg", ".lnk", ".app", ".apk", ".pif", ".py", ".pl", ".cgi", ".asp", ".aspx", ".jsp",
}
TEXT_TYPES = {
    "paragraph", "heading_1", "heading_2", "heading_3", "bulleted_list", "numbered_list",
    "to_do", "toggle", "quote", "callout",
}
MAX_DOC_BYTES = 10 * 1024 * 1024
MAX_PAGE_NESTING = 100


class PageNode:
    def __init__(self, key: str, title: str):
        self.key = key
        self.title = title
        self.kind = "page"
        self.doc: Doc | None = None
        self.src_dir = posixpath.dirname(key)
        self.table = None
        self.parent: "PageNode | None" = None
        self.children: list[PageNode] = []
        self.rows: list[PageNode] = []
        self.row_values: list[str] | None = None
        self.props_def: list[dict] | None = None
        self.properties: dict = {}
        self.icon: str | None = None
        self.id = None
        self.linked: set[int] = set()
        self.synthetic = False


def _decode(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-16") if data[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig",):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _nfc(value: str) -> str:
    return unicodedata.normalize("NFC", value)


class NotionImporter:
    def __init__(self, cur, workspace_id: str, user_id, fileset: FileSet, display_name: str):
        self.cur = cur
        self.workspace_id = workspace_id
        self.user_id = user_id
        self.fileset = fileset
        self.display_name = display_name
        self.links = Links()
        self.warnings = Warnings()
        self.stored: list[Path] = []
        self.nodes: dict[str, PageNode] = {}
        self.by_path: dict[str, PageNode] = {}
        self.by_hash: dict[str, PageNode] = {}
        self.extra: list[PageNode] = []        # nodos sintéticos (tablas en línea, filas sin documento)
        self.attachments: dict[str, tuple[str, str] | None] = {}
        self.lower_files = {path.lower(): path for path in fileset.files}
        self.by_basename: dict[str, list[str]] = defaultdict(list)
        for path in fileset.files:
            self.by_basename[posixpath.basename(path).lower()].append(path)
        self.counts = {"pages": 0, "databases": 0, "rows": 0, "files": 0}
        self.formats: set[str] = set()
        self.pdf_strict = fileset.kind == "pdf"

    # --- fase 0: lectura ------------------------------------------------------------------
    def node_for(self, key: str, title: str) -> PageNode:
        node = self.nodes.get(key)
        if node is None:
            node = PageNode(key, title)
            self.nodes[key] = node
            match = HASH_RE.search(posixpath.basename(key))
            if match:
                self.by_hash.setdefault(match.group(1).lower(), node)
        return node

    def read_text(self, vpath: str) -> str | None:
        disk = self.fileset.files[vpath]
        if disk.stat().st_size > MAX_DOC_BYTES:
            self.warnings.add(f"«{posixpath.basename(vpath)}» se omitió: supera {MAX_DOC_BYTES // (1024 * 1024)} MB")
            return None
        return _decode(disk.read_bytes()).replace("\x00", "")

    def load(self) -> None:
        docs: dict[str, tuple[str, str]] = {}
        csvs: dict[str, tuple[str, bool]] = {}
        pdfs: list[str] = []
        for vpath in sorted(self.fileset.files):
            folder, base = posixpath.split(vpath)
            stem, ext = posixpath.splitext(base)
            ext = ext.lower()
            if ext in DOC_EXT:
                key = posixpath.join(folder, stem)
                fmt = DOC_EXT[ext]
                if key not in docs or (fmt == "md" and docs[key][0] != "md"):
                    docs[key] = (fmt, vpath)
            elif ext == ".csv":
                is_all = stem.endswith("_all")
                key = posixpath.join(folder, stem[:-4] if is_all else stem)
                if key not in csvs or (csvs[key][1] and not is_all):
                    csvs[key] = (vpath, is_all)
            elif ext == ".pdf":
                pdfs.append(vpath)

        for key, (fmt, vpath) in docs.items():
            text = self.read_text(vpath)
            if text is None:
                continue
            folder = posixpath.dirname(vpath)
            if fmt == "md":
                doc = parse_markdown(text, folder, self.links, self.warnings)
            else:
                doc = parse_html(text, folder, self.links, self.warnings)
            self.formats.add(fmt)
            node = self.node_for(key, doc.title or clean_title(posixpath.basename(key)))
            if doc.title:
                node.title = doc.title
            node.doc = doc
            node.icon = doc.icon
            self.by_path[vpath] = node
            self.by_path[key] = node

        for key, (vpath, _) in csvs.items():
            text = self.read_text(vpath)
            if text is None:
                continue
            self.formats.add("csv")
            node = self.node_for(key, clean_title(posixpath.basename(key)))
            node.table = parse_csv(text, posixpath.dirname(vpath))
            node.kind = "database"
            self.by_path[vpath] = node
            self.by_path[key] = node

        referenced = self.referenced_files()
        for vpath in pdfs:
            if vpath in referenced:
                continue  # adjunto de una página Markdown/HTML
            folder, base = posixpath.split(vpath)
            stem = posixpath.splitext(base)[0]
            try:
                parts = parse_pdf(self.fileset.files[vpath], clean_title(stem), self.warnings)
            except PdfProblem as problem:
                if self.pdf_strict:
                    fail(str(problem), 422)
                self.warnings.add(f"«{base}»: {problem}")
                continue
            self.formats.add("pdf")
            key = posixpath.join(folder, stem)
            node = self.node_for(key, parts[0].title)
            node.doc = parts[0]
            node.title = parts[0].title
            self.by_path[vpath] = node
            for index, extra in enumerate(parts[1:], start=2):
                sibling = PageNode(f"{key}#parte{index}", extra.title)
                sibling.doc = extra
                sibling.synthetic = True
                sibling.parent_hint = key
                self.extra.append(sibling)

        if not self.nodes:
            fail("No se encontraron páginas de Notion (.md, .html, .csv o .pdf) en el archivo", 400)
        if len(self.nodes) > MAX_PAGES:
            fail(f"La exportación tiene demasiadas páginas (máximo {MAX_PAGES})", 400)

    def walk_blocks(self, blocks: list[B]):
        for block in blocks:
            yield block
            yield from self.walk_blocks(block.children)

    def referenced_files(self) -> set[str]:
        refs = set()
        for node in self.nodes.values():
            if node.doc is None:
                continue
            for block in self.walk_blocks(node.doc.blocks + node.doc.prop_blocks):
                if block.type in ("image", "ref") and block.src:
                    path = self.resolve_file(block.src_dir, block.src)
                    if path:
                        refs.add(path)
        for src_dir, href, _ in self.links.items:
            path = self.resolve_file(src_dir, href)
            if path:
                refs.add(path)
        return refs

    # --- resolución de rutas --------------------------------------------------------------
    @staticmethod
    def resolve_path(src_dir: str, href: str) -> str | None:
        href = href.strip().strip("<>")
        href = href.split("#", 1)[0].split("?", 1)[0]
        if not href or re.match(r"^[a-z][a-z0-9+.-]*:", href, re.I):
            return None
        path = _nfc(unquote(href)).replace("\\", "/")
        if path.startswith("/") or "\x00" in path:
            return None
        joined = posixpath.normpath(posixpath.join(src_dir, path))
        if joined == ".." or joined.startswith("../"):
            return None
        return joined

    def resolve_node(self, src_dir: str, href: str) -> PageNode | None:
        path = self.resolve_path(src_dir, href)
        if path:
            node = self.by_path.get(path) or self.by_path.get(posixpath.splitext(path)[0])
            if node is not None:
                return node
            if path.lower().endswith((".md", ".html", ".htm", ".csv", ".markdown")):
                hashes = ANY_HASH_RE.findall(posixpath.basename(path))
                if hashes:
                    return self.by_hash.get(hashes[-1].lower())
        return None

    def resolve_file(self, src_dir: str, href: str) -> str | None:
        path = self.resolve_path(src_dir, href)
        if not path:
            return None
        ext = posixpath.splitext(path)[1].lower()
        if ext in DOC_EXT or ext == ".csv":
            return None
        if path in self.fileset.files:
            return path
        lowered = self.lower_files.get(path.lower())
        if lowered:
            return lowered
        candidates = self.by_basename.get(posixpath.basename(path).lower(), [])
        return candidates[0] if len(candidates) == 1 else None

    # --- fase 1: árbol --------------------------------------------------------------------
    def folder_parent(self, node: PageNode) -> PageNode | None:
        folder = posixpath.dirname(node.key)
        while folder and folder != ".":
            candidate = self.nodes.get(folder)
            if candidate is not None and candidate is not node:
                return candidate
            folder = posixpath.dirname(folder)
        return None

    @staticmethod
    def is_ancestor(candidate: PageNode, node: PageNode) -> bool:
        current = node
        while current is not None:
            if current is candidate:
                return True
            current = current.parent
        return False

    def structure(self) -> None:
        for node in self.nodes.values():
            node.parent = self.folder_parent(node)
        for extra in self.extra:
            extra.parent = self.nodes[extra.parent_hint].parent

        # Tablas: HTML de colección a página completa → la propia página es la base de datos;
        # tablas dentro de una página → base de datos en línea hija (bloque de subpágina).
        for node in list(self.nodes.values()):
            if node.doc is None:
                continue
            if node.doc.is_database and node.table is None:
                table_block = next(b for b in node.doc.blocks if b.type == "table")
                node.doc.blocks.remove(table_block)
                node.table = table_block.table
                node.kind = "database"
            counter = 0
            for block in list(self.walk_blocks(node.doc.blocks)):
                if block.type != "table" or block.table is None:
                    continue
                counter += 1
                title = block.table.title or f"{node.title} – tabla {counter}"
                child = PageNode(f"{node.key}#tabla{counter}", title[:MAX_TITLE])
                child.kind = "database"
                child.table = block.table
                child.synthetic = True
                child.parent = node
                self.extra.append(child)
                block.type, block.node, block.table = "node", child, None

        databases = [n for n in list(self.nodes.values()) + self.extra if n.kind == "database" and n.table is not None]
        for database in databases:
            self.assign_rows(database)

        everything = list(self.nodes.values()) + self.extra
        if len(everything) > MAX_PAGES:
            fail(f"La exportación tiene demasiadas páginas (máximo {MAX_PAGES})", 400)
        for node in everything:
            if node.parent is not None and node.kind != "row":
                node.parent.children.append(node)
        for node in everything:
            node.children.sort(key=lambda n: (n.title.casefold(), n.key))
        self.roots = sorted(
            [n for n in everything if n.parent is None], key=lambda n: (n.title.casefold(), n.key)
        )
        for node in everything:
            if node.doc is None:
                continue
            if node.kind == "row" and node.doc.prop_pairs:
                continue  # «Clave: valor» de una fila → propiedades, no párrafos
            node.doc.blocks = node.doc.prop_blocks + node.doc.blocks

    def assign_rows(self, database: PageNode) -> None:
        table = database.table
        pool = [
            n for n in self.nodes.values()
            if n.parent is database and n.kind == "page" and n.doc is not None
        ]
        by_title: dict[str, list[PageNode]] = defaultdict(list)
        for candidate in sorted(pool, key=lambda n: n.key):
            by_title[candidate.title.strip().casefold()].append(candidate)
        claimed: set[int] = set()
        rows: list[PageNode] = []
        for index, values in enumerate(table.rows):
            target = None
            ref = table.refs[index] if index < len(table.refs) else None
            if ref:
                found = self.resolve_node(*ref)
                if (found is not None and found.doc is not None and found.kind == "page"
                        and id(found) not in claimed and not self.is_ancestor(found, database)):
                    target = found
            title = (values[0] if values else "").strip()
            if target is None:
                for candidate in by_title.get(title.casefold(), []):
                    if id(candidate) not in claimed:
                        target = candidate
                        break
            if target is None:
                target = PageNode(f"{database.key}#fila{index + 1}", title or "Sin título")
                target.synthetic = True
                self.extra.append(target)
            claimed.add(id(target))
            target.parent = database
            target.kind = "row"
            target.row_values = values
            if title:
                target.title = title
            rows.append(target)
        for candidate in sorted(pool, key=lambda n: (n.title.casefold(), n.key)):
            if id(candidate) not in claimed:
                candidate.kind = "row"
                rows.append(candidate)
        database.rows = rows

        header = table.header or ["Nombre"]
        names = {name.strip().casefold(): i for i, name in enumerate(header) if name.strip()}
        raw_rows = []
        for row in rows:
            if row.row_values is not None:
                raw_rows.append(row.row_values)
                continue
            values = [""] * len(header)
            values[0] = row.title
            for key, value in (row.doc.prop_pairs if row.doc else []):
                index = names.get(key.strip().casefold())
                if index:
                    values[index] = value
            raw_rows.append(values)
        props_def, typed = build_database(header, raw_rows)
        database.props_def = props_def
        for row, (title, values) in zip(rows, typed):
            if title:
                row.title = title
            row.properties = values

    # --- fase 2: páginas ------------------------------------------------------------------
    def create_pages(self) -> None:
        stamp = datetime.now().strftime("%d/%m/%Y %H:%M")
        title = f"Importado de Notion – {self.display_name or stamp}"[:MAX_TITLE]
        position = next_page_position(self.cur, self.workspace_id, None)
        container = insert_page(self.cur, self.workspace_id, None, "page", title, "📥", self.user_id, position)
        self.container = PageNode("#container", title)
        self.container.id = container["id"]
        self.container.icon = "📥"
        self.container.children = self.roots
        stack = [(child, self.container, index + 1, 1) for index, child in enumerate(self.roots)]
        stack.reverse()
        while stack:
            node, parent, position, depth = stack.pop()
            if depth > MAX_PAGE_NESTING:
                fail("La exportación tiene demasiados niveles de páginas anidadas", 400)
            self.create_page(node, parent, position)
            children = node.rows + node.children if node.kind == "database" else node.children
            for index, child in reversed(list(enumerate(children))):
                stack.append((child, node, index + 1, depth + 1))

    def create_page(self, node: PageNode, parent: PageNode, position: float) -> None:
        title = (node.title or "").strip()[:MAX_TITLE]
        icon = (node.icon or "")[:32] or None
        if node.kind == "row":
            props_def = parent.props_def or []
            try:
                properties = clean_row_properties(props_def, node.properties)
            except HTTPException:
                properties = {}
                self.warnings.add(f"Fila «{title}»: algunas propiedades no se pudieron importar")
            self.cur.execute(
                """
                INSERT INTO pages (workspace_id, parent_id, kind, title, icon, position, properties,
                                   created_by, created_at, updated_at)
                VALUES (%s, %s, 'row', %s, %s, %s, %s, %s, clock_timestamp(), clock_timestamp())
                RETURNING id
                """,
                (self.workspace_id, parent.id, title, icon, position, Jsonb(properties), self.user_id),
            )
            node.id = self.cur.fetchone()["id"]
            self.counts["rows"] += 1
            return
        page = insert_page(self.cur, self.workspace_id, parent.id, node.kind, title, icon, self.user_id, position)
        node.id = page["id"]
        node.icon = page["icon"]
        if node.kind == "database":
            props_def = node.props_def or [{"id": "title", "name": "Nombre", "type": "title"}]
            props, views = clean_database_definition(props_def, default_database_views(props_def))
            self.cur.execute(
                "UPDATE databases SET props_def = %s, views = %s WHERE page_id = %s",
                (Jsonb(props), Jsonb(views), node.id),
            )
            self.counts["databases"] += 1
        else:
            self.counts["pages"] += 1

    # --- fase 3: bloques ------------------------------------------------------------------
    def write_content(self) -> None:
        notice = (
            f"Importado desde «{text_escape(self.display_name)}» el {datetime.now().strftime('%d/%m/%Y %H:%M')}. "
            "Para deshacer la importación, envía esta página a la papelera."
        )
        self.write_page(self.container, [B("callout", notice, {"icon": "📥"})])
        stack = list(self.roots)
        while stack:
            node = stack.pop()
            self.write_page(node, node.doc.blocks if node.doc else [])
            stack.extend(node.rows)
            stack.extend(node.children)

    def write_page(self, node: PageNode, blocks: list[B]) -> None:
        positions: dict = defaultdict(float)
        state = {"count": 0, "full": False, "deep": False}

        def emit(btype, content, props, parent):
            if state["count"] >= MAX_BLOCKS_PER_PAGE:
                if not state["full"]:
                    state["full"] = True
                    self.warnings.add(f"«{node.title}»: se importaron solo los primeros {MAX_BLOCKS_PER_PAGE} bloques")
                return None
            if btype != "code" and len(content) > MAX_CONTENT:
                content = content[:MAX_CONTENT]
                self.warnings.add(f"«{node.title}»: un bloque muy largo se recortó")
            elif btype == "code" and len(content) > MAX_CONTENT:
                content = content[:MAX_CONTENT]
                self.warnings.add(f"«{node.title}»: un bloque de código muy largo se recortó")
            try:
                content, props = clean_block(btype, content, props)
            except HTTPException:
                # Datos que el editor no admitiría (URL no permitida, props enormes…): texto plano.
                original = btype
                btype = "paragraph"
                content, props = clean_block("paragraph", content if original in TEXT_TYPES else "", {})
                self.warnings.add(f"«{node.title}»: un bloque no válido se convirtió en texto")
            positions[parent] += 1
            row = insert_block(self.cur, node.id, parent, btype, content, props, positions[parent])
            state["count"] += 1
            return row["id"]

        def walk(items: list[B], parent, depth: int):
            for block in items:
                if state["full"]:
                    return
                block_id = None
                for btype, content, props in self.materialize(block, node):
                    block_id = emit(btype, content, props, parent)
                if not block.children:
                    continue
                if block_id is None or depth + 1 >= MAX_DEPTH:
                    if block_id is not None and not state["deep"]:
                        state["deep"] = True
                        self.warnings.add(f"«{node.title}»: la anidación se limitó a {MAX_DEPTH} niveles")
                    walk(block.children, parent, depth)
                else:
                    walk(block.children, block_id, depth + 1)

        walk(blocks, None, 0)
        if node.kind != "database":
            for child in node.children:
                if id(child) not in node.linked and child.id:
                    emit(*self.child_page_block(child), None)

    def child_page_block(self, target: PageNode):
        return "child_page", "", {
            "page_id": str(target.id), "title": target.title[:MAX_TITLE],
            "icon": target.icon or DEFAULT_ICONS.get(target.kind), "kind": target.kind,
        }

    def mention(self, target: PageNode) -> str:
        page_id = str(target.id)
        label = f"{target.icon or DEFAULT_ICONS.get(target.kind, '📄')} {target.title or 'Sin título'}"
        return f'<a class="mention" data-page-id="{page_id}" href="#/p/{page_id}">{html.escape(label, quote=False)}</a>'

    def resolve_tokens(self, content: str) -> str:
        def replace(match: re.Match) -> str:
            src_dir, href, label = self.links.items[int(match.group(1))]
            target = self.resolve_node(src_dir, href)
            if target is not None and target.id and target.kind != "row":
                return self.mention(target)
            if target is None and not self.resolve_file(src_dir, href):
                self.warnings.add(f"Enlace interno sin destino en el archivo: {unquote(href)[:120]}")
            return label
        return LINK_TOKEN_RE.sub(replace, content)

    def materialize(self, block: B, node: PageNode) -> list[tuple[str, str, dict]]:
        kind = block.type
        if kind in TEXT_TYPES:
            return [(kind, self.resolve_tokens(block.content), dict(block.props))]
        if kind == "code":
            return [("code", block.content, dict(block.props))]
        if kind == "divider":
            return [("divider", "", {})]
        if kind == "bookmark":
            return [("bookmark", "", {"url": str(block.props.get("url", ""))[:2000]})]
        if kind == "image":
            return self.image_block(block)
        if kind == "ref":
            return self.ref_block(block, node)
        if kind == "node":
            target = block.node
            if target is not None and target.id:
                node.linked.add(id(target))
                return [self.child_page_block(target)]
            return []
        return [("paragraph", self.resolve_tokens(block.content), {})]

    def missing(self, what: str, name: str) -> list[tuple[str, str, dict]]:
        self.warnings.add(f"{what} no encontrado en el archivo: {name[:120]}")
        return [("paragraph", f"⚠️ {text_escape(what)} no disponible: {text_escape(name[:200])}", {})]

    def image_block(self, block: B):
        src = block.src.strip()
        caption = (block.label or "")[:500]
        if src.lower().startswith(("http://", "https://")):
            return [("image", "", {"url": src[:2000], "caption": caption})]
        if not src or re.match(r"^[a-z][a-z0-9+.-]*:", src, re.I):
            self.warnings.add("Se omitió una imagen incrustada o con una URL no permitida")
            return []
        path = self.resolve_file(block.src_dir, src)
        if not path:
            return self.missing("Imagen", unquote(posixpath.basename(src)))
        stored = self.store_attachment(path)
        if stored is None:
            return [("paragraph", f"⚠️ Archivo omitido: {text_escape(posixpath.basename(path))}", {})]
        url, name = stored
        if posixpath.splitext(path)[1].lower() in IMAGE_EXT:
            return [("image", "", {"url": url, "caption": caption})]
        return [("file", "", {"url": url, "name": name})]

    def ref_block(self, block: B, node: PageNode):
        src = block.src.strip()
        label = self.resolve_tokens(block.label) if block.label else text_escape(src)
        low = src.lower()
        if low.startswith(("http://", "https://")):
            return [("bookmark", "", {"url": src[:2000]})]
        if low.startswith("mailto:"):
            return [("paragraph", f'<a href="{html.escape(src)}">{label}</a>', {})]
        target = self.resolve_node(block.src_dir, src)
        if target is not None and target.id:
            if target.kind == "row":
                return [("paragraph", label, {})]
            if target.parent is node and id(target) not in node.linked:
                node.linked.add(id(target))
                return [self.child_page_block(target)]
            return [("paragraph", self.mention(target), {})]
        path = self.resolve_file(block.src_dir, src)
        if path:
            stored = self.store_attachment(path)
            if stored is None:
                return [("paragraph", f"⚠️ Archivo omitido: {text_escape(posixpath.basename(path))}", {})]
            url, name = stored
            return [("file", "", {"url": url, "name": name})]
        if re.match(r"^[a-z][a-z0-9+.-]*:", low) or src.startswith("#"):
            return [("paragraph", label, {})]
        self.warnings.add(f"Enlace interno sin destino en el archivo: {unquote(src)[:120]}")
        return [("paragraph", label, {})]

    def store_attachment(self, vpath: str):
        if vpath in self.attachments:
            return self.attachments[vpath]
        name = posixpath.basename(vpath)
        ext = posixpath.splitext(name)[1].lower()
        result = None
        disk = self.fileset.files[vpath]
        if ext in DANGEROUS_EXT:
            self.warnings.add(f"Archivo omitido por seguridad (tipo no permitido): {name[:120]}")
        elif disk.stat().st_size > MAX_UPLOAD_BYTES:
            self.warnings.add(f"Archivo omitido: «{name[:120]}» supera {MAX_UPLOAD_BYTES // (1024 * 1024)} MB")
        else:
            safe = re.sub(r"[^A-Za-z0-9._-]", "_", name)[-80:] or "archivo"
            stored = f"{uuid.uuid4().hex}_{safe}"
            UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
            dest = UPLOAD_DIR / stored
            self.stored.append(dest)
            shutil.copyfile(disk, dest)
            self.counts["files"] += 1
            result = (f"/api/files/{stored}", name[:200])
        self.attachments[vpath] = result
        return result

    def discard_files(self) -> None:
        for path in self.stored:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        self.stored.clear()

    # --- orquestación ---------------------------------------------------------------------
    def run(self) -> dict:
        self.load()
        self.structure()
        self.create_pages()
        self.write_content()
        referenced = self.referenced_files()
        attachments = [
            p for p in self.fileset.files
            if posixpath.splitext(p)[1].lower() not in DOC_EXT
            and posixpath.splitext(p)[1].lower() not in (".csv", ".pdf")
            and p not in referenced
        ]
        if attachments:
            self.warnings.add(f"{len(attachments)} archivo(s) del ZIP no estaban enlazados desde ninguna página y se ignoraron")
        return {
            "root_id": str(self.container.id),
            "root_title": self.container.title,
            "pages": self.counts["pages"],
            "databases": self.counts["databases"],
            "rows": self.counts["rows"],
            "files": self.counts["files"],
            "formats": sorted(self.formats),
            "warning_count": self.warnings.total,
            "warnings": self.warnings.items,
        }
