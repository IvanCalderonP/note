"""HTML exportado por Notion → bloques intermedios.

Se construye un árbol ligero con `html.parser` (sin ejecutar nada: script/style/iframe… se
descartan enteros) y se recorre reconociendo las clases que usa la exportación de Notion.
"""

import re
from html.parser import HTMLParser

from ..sanitizer import COLOR_NAMES
from .markdown import link_html, split_emoji
from .model import B, Doc, Links, TableData, Warnings, code_language, fail, text_escape

VOID = {"br", "img", "hr", "meta", "link", "input", "col", "area", "base", "embed", "source", "wbr", "param", "track"}
SKIP = {"script", "style", "noscript", "template", "iframe", "object", "svg", "math", "head", "title", "canvas"}
MAX_NODES = 300_000
COLOR_ALIASES = {"teal": "green", "grey": "gray"}
BLOCKISH = {
    "p", "div", "ul", "ol", "li", "h1", "h2", "h3", "h4", "h5", "h6", "figure", "table", "pre",
    "blockquote", "hr", "details", "summary", "section", "article", "header", "nav", "img",
}


class Node:
    __slots__ = ("tag", "attrs", "children", "parent")

    def __init__(self, tag: str, attrs: dict, parent=None):
        self.tag = tag
        self.attrs = attrs
        self.children: list = []
        self.parent = parent

    @property
    def classes(self) -> set[str]:
        return set((self.attrs.get("class") or "").split())

    def elements(self):
        return [c for c in self.children if isinstance(c, Node)]

    def find(self, pred, deep=True):
        for child in self.children:
            if isinstance(child, Node):
                if pred(child):
                    return child
                if deep:
                    found = child.find(pred)
                    if found is not None:
                        return found
        return None

    def find_all(self, pred):
        out = []
        for child in self.children:
            if isinstance(child, Node):
                if pred(child):
                    out.append(child)
                out.extend(child.find_all(pred))
        return out

    def text(self) -> str:
        parts = []
        for child in self.children:
            if isinstance(child, str):
                parts.append(child)
            elif child.tag == "br":
                parts.append("\n")
            else:
                parts.append(child.text())
        return "".join(parts)


class _Builder(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("#root", {})
        self.current = self.root
        self.skip = 0
        self.count = 0

    def _new(self, tag, attrs):
        self.count += 1
        if self.count > MAX_NODES:
            fail("El HTML es demasiado grande o complejo para importarlo", 400)
        return Node(tag, {k: (v or "") for k, v in attrs}, self.current)

    def handle_starttag(self, tag, attrs):
        if self.skip or tag in SKIP:
            if tag in SKIP and tag not in VOID:
                self.skip += 1
            return
        if tag in ("li", "p") and self.current.tag == tag:
            self.current = self.current.parent or self.root
        node = self._new(tag, attrs)
        self.current.children.append(node)
        if tag not in VOID:
            self.current = node

    def handle_startendtag(self, tag, attrs):
        if self.skip or tag in SKIP:
            return
        self.current.children.append(self._new(tag, attrs))

    def handle_endtag(self, tag):
        if tag in SKIP:
            self.skip = max(0, self.skip - 1)
            return
        if self.skip or tag in VOID:
            return
        node = self.current
        while node is not None and node.tag != tag:
            node = node.parent
        if node is not None and node is not self.root:
            self.current = node.parent or self.root

    def handle_data(self, data):
        if not self.skip and data:
            self.current.children.append(data.replace("\x00", ""))


def parse_dom(text: str) -> Node:
    builder = _Builder()
    builder.feed(text)
    builder.close()
    return builder.root


def notion_color(cls: str):
    """«highlight-red» / «block-color-blue_background» → ("c"|"bg", nombre) o None."""
    match = re.fullmatch(r"(?:highlight|block-color|select-value-color)-([a-z]+?)(_background)?", cls)
    if not match:
        return None
    name = COLOR_ALIASES.get(match.group(1), match.group(1))
    if name not in COLOR_NAMES:
        return None
    return ("bg" if match.group(2) else "c", name)


def block_colors(node: Node) -> dict:
    props = {}
    for cls in node.classes:
        color = notion_color(cls)
        if color:
            props["bg" if color[0] == "bg" else "color"] = color[1]
    return props


def cell_text(node: Node) -> str:
    """Valor de una celda de colección o de una propiedad: selecciones, casillas y fechas."""
    selected = node.find_all(lambda n: "selected-value" in n.classes)
    if selected:
        return ", ".join(s.text().strip() for s in selected if s.text().strip())
    box = node.find(lambda n: "checkbox" in n.classes)
    if box is not None:
        return "Yes" if "checkbox-on" in box.classes else "No"
    text = re.sub(r"\s+", " ", node.text()).strip()
    return text[1:] if text.startswith("@") else text


class HtmlConverter:
    def __init__(self, src_dir: str, links: Links, warnings: Warnings):
        self.src_dir = src_dir
        self.links = links
        self.warnings = warnings

    # --- texto en línea -------------------------------------------------------------------
    def inline(self, node: Node, skip_blocks: bool = False) -> str:
        out = []
        for child in node.children:
            if isinstance(child, str):
                out.append(text_escape(re.sub(r"[ \t\r\n]+", " ", child)))
                continue
            if skip_blocks and self._is_nested_block(child):
                continue
            out.append(self.inline_element(child))
        return "".join(out)

    def inline_element(self, el: Node) -> str:
        tag = el.tag
        inner = lambda: self.inline(el)  # noqa: E731
        if tag == "br":
            return "<br>"
        if tag in ("b", "strong"):
            return f"<b>{inner()}</b>"
        if tag in ("i", "em"):
            return f"<i>{inner()}</i>"
        if tag in ("s", "del", "strike"):
            return f"<s>{inner()}</s>"
        if tag == "u":
            return f"<u>{inner()}</u>"
        if tag == "code":
            return f"<code>{text_escape(el.text())}</code>"
        if tag == "img":
            return text_escape(el.attrs.get("alt", "")) if len(el.attrs.get("alt", "")) <= 8 else ""
        if tag == "time":
            text = el.text().strip()
            return text_escape(text[1:] if text.startswith("@") else text)
        if tag == "a":
            href = el.attrs.get("href", "")
            label = inner()
            if not href or "user" in el.classes:
                return label
            return link_html(href, label, self.src_dir, self.links)
        if tag in ("mark", "span"):
            classes = []
            for cls in el.classes:
                color = notion_color(cls)
                if color:
                    classes.append(f"{color[0]}-{color[1]}")
            body = inner()
            if "border-bottom:0.05em solid" in el.attrs.get("style", "").replace(" ", ""):
                body = f"<u>{body}</u>"
            return f'<span class="{" ".join(classes)}">{body}</span>' if classes else body
        if tag in ("ul", "ol", "table", "pre", "figure", "details"):
            return text_escape(re.sub(r"\s+", " ", el.text()).strip())
        return inner()

    @staticmethod
    def _is_nested_block(el: Node) -> bool:
        return el.tag in ("ul", "ol", "details", "figure", "pre", "blockquote", "table", "p", "hr",
                          "h1", "h2", "h3", "h4", "h5", "h6") or (el.tag == "div" and "indented" in el.classes)

    # --- documento --------------------------------------------------------------------------
    def convert(self, text: str) -> Doc:
        dom = parse_dom(text.lstrip("\ufeff"))
        doc = Doc(fmt="html")
        article = dom.find(lambda n: n.tag == "article") or dom.find(lambda n: n.tag == "body") or dom
        header = article.find(lambda n: n.tag == "header", deep=False)
        title_el = article.find(lambda n: n.tag == "h1" and "page-title" in n.classes)
        if title_el is not None:
            doc.title = re.sub(r"\s+", " ", title_el.text()).strip()
        icon_el = article.find(lambda n: "page-header-icon" in n.classes)
        if icon_el is not None:
            icon = re.sub(r"\s+", "", icon_el.text())
            if icon and len(icon) <= 8:
                doc.icon = icon
        props_table = article.find(lambda n: n.tag == "table" and "properties" in n.classes)
        if props_table is not None:
            for row in props_table.find_all(lambda n: n.tag == "tr"):
                th = row.find(lambda n: n.tag == "th")
                td = row.find(lambda n: n.tag == "td")
                if th is not None and td is not None:
                    key = re.sub(r"\s+", " ", th.text()).strip()
                    if key:
                        doc.prop_pairs.append((key[:80], cell_text(td)))
            doc.prop_blocks = [
                B("paragraph", f"<b>{text_escape(k)}</b>: {text_escape(v)}") for k, v in doc.prop_pairs
            ]
        body = article.find(lambda n: "page-body" in n.classes)
        if body is not None:
            doc.blocks = self.children(body)
        else:
            nodes = Node("#body", {})
            nodes.children = [c for c in article.children if c is not header and c is not title_el]
            doc.blocks = self.children(nodes)
            tables = [b for b in doc.blocks if b.type == "table"]
            if len(tables) == 1 and tables[0].props.get("collection"):
                doc.is_database = True
        return doc

    def children(self, node: Node) -> list[B]:
        out: list[B] = []
        pending_text: list[str] = []

        def flush():
            content = "".join(pending_text).strip()
            pending_text.clear()
            if content:
                out.append(B("paragraph", content))

        for child in node.children:
            if isinstance(child, str):
                if child.strip():
                    pending_text.append(text_escape(re.sub(r"\s+", " ", child)))
                continue
            if child.tag not in BLOCKISH and child.tag not in ("a",):
                pending_text.append(self.inline_element(child))
                continue
            flush()
            if child.tag == "div" and "indented" in child.classes and out:
                out[-1].children.extend(self.children(child))
                continue
            out.extend(self.block(child))
        flush()
        return out

    def block(self, el: Node) -> list[B]:
        tag, classes = el.tag, el.classes
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            if "collection-title" in classes or "page-title" in classes:
                return []
            level = min(int(tag[1]), 3)
            return [B(f"heading_{level}", self.inline(el), block_colors(el))]
        if tag == "p":
            content = self.inline(el).strip()
            if not content:
                return []
            return [B("paragraph", content, block_colors(el))]
        if tag in ("ul", "ol"):
            return self.list_items(el)
        if tag == "details":
            return [self.toggle(el, block_colors(el))]
        if tag == "blockquote":
            nested = [c for c in el.elements() if self._is_nested_block(c)]
            block = B("quote", self.inline(el, skip_blocks=True).strip(), block_colors(el))
            for child in nested:
                block.children.extend(self.block(child))
            return [block]
        if tag == "hr":
            return [B("divider")]
        if tag == "pre":
            code = el.find(lambda n: n.tag == "code")
            lang = ""
            for cls in (code.classes if code is not None else classes):
                if cls.startswith("language-"):
                    lang = cls[9:]
            return [B("code", (code or el).text().strip("\n"), {"language": code_language(lang)})]
        if tag == "img":
            return [B("image", src=el.attrs.get("src", ""), label=el.attrs.get("alt", ""), src_dir=self.src_dir)]
        if tag == "figure":
            return self.figure(el)
        if tag == "table":
            if "properties" in classes:
                return []
            return [self.table(el)]
        if tag == "div" and "collection-content" in classes:
            title_el = el.find(lambda n: "collection-title" in n.classes)
            table_el = el.find(lambda n: n.tag == "table")
            if table_el is None:
                return []
            block = self.table(table_el, collection=True)
            if block.table is not None and title_el is not None:
                block.table.title = re.sub(r"\s+", " ", title_el.text()).strip()
            return [block]
        if tag in ("nav", "header", "summary"):
            return []
        if tag == "a":
            href = el.attrs.get("href", "")
            return [B("ref", src=href, label=self.inline(el), src_dir=self.src_dir)] if href else []
        if tag == "li":
            return [B("bulleted_list", self.inline(el, skip_blocks=True).strip())]
        return self.children(el)

    def list_items(self, el: Node) -> list[B]:
        classes = el.classes
        out = []
        for li in el.elements():
            if li.tag != "li":
                out.extend(self.block(li))
                continue
            details = li.find(lambda n: n.tag == "details", deep=False)
            box = li.find(lambda n: "checkbox" in n.classes)
            colors = block_colors(li)
            if details is not None:
                out.append(self.toggle(details, colors))
                continue
            if "to-do-list" in classes or box is not None:
                text_el = li.find(lambda n: n.tag == "span" and any(c.startswith("to-do-children") for c in n.classes))
                content = self.inline(text_el) if text_el is not None else self.inline(li, skip_blocks=True)
                block = B("to_do", content.strip(), {**colors, "checked": box is not None and "checkbox-on" in box.classes})
            else:
                kind = "numbered_list" if el.tag == "ol" else "bulleted_list"
                block = B(kind, self.inline(li, skip_blocks=True).strip(), colors)
            for child in li.elements():
                if self._is_nested_block(child):
                    if child.tag == "div":
                        block.children.extend(self.children(child))
                    else:
                        block.children.extend(self.block(child))
            out.append(block)
        return out

    def toggle(self, details: Node, colors: dict) -> B:
        summary = details.find(lambda n: n.tag == "summary", deep=False)
        block = B("toggle", self.inline(summary).strip() if summary is not None else "", {**colors, "open": False})
        rest = Node("#toggle", {})
        rest.children = [c for c in details.children if c is not summary]
        block.children = self.children(rest)
        return block

    def figure(self, el: Node) -> list[B]:
        classes = el.classes
        caption_el = el.find(lambda n: n.tag == "figcaption")
        caption = re.sub(r"\s+", " ", caption_el.text()).strip() if caption_el is not None else ""
        if "callout" in classes:
            icon_el = el.find(lambda n: "icon" in n.classes)
            icon = None
            if icon_el is not None:
                icon, _ = split_emoji(icon_el.text().strip())
                if icon is None and icon_el.tag == "img":
                    icon, _ = split_emoji(icon_el.attrs.get("alt", ""))
            divs = el.elements()
            body = divs[-1] if divs else el
            if icon_el is not None and body.find(lambda n: n is icon_el) is not None:
                body = el
            blocks = self.children(body)
            content = ""
            if blocks and blocks[0].type == "paragraph":
                first = blocks.pop(0)
                content = first.content
                blocks = first.children + blocks
            if icon is None and content:
                icon, rest = split_emoji(content)
                content = rest if icon else content
            return [B("callout", content, {**block_colors(el), "icon": icon or "💡"}, blocks)]
        if "link-to-page" in classes:
            anchor = el.find(lambda n: n.tag == "a")
            if anchor is not None and anchor.attrs.get("href"):
                return [B("ref", src=anchor.attrs["href"], label=self.inline(anchor), src_dir=self.src_dir)]
            return []
        img = el.find(lambda n: n.tag == "img")
        if img is not None and "callout" not in classes:
            parent_link = el.find(lambda n: n.tag == "a" and n.find(lambda m: m is img) is not None)
            src = img.attrs.get("src") or (parent_link.attrs.get("href") if parent_link is not None else "")
            return [B("image", src=src, label=caption, src_dir=self.src_dir)]
        bookmark = el.find(lambda n: n.tag == "a" and "bookmark" in n.classes)
        if bookmark is not None and bookmark.attrs.get("href", "").lower().startswith(("http://", "https://")):
            return [B("bookmark", props={"url": bookmark.attrs["href"]})]
        table_el = el.find(lambda n: n.tag == "table")
        if table_el is not None:
            return [self.table(table_el)]
        source = el.find(lambda n: n.tag == "a" and n.attrs.get("href"))
        if source is not None:
            href = source.attrs["href"]
            if href.lower().startswith(("http://", "https://")):
                return [B("bookmark", props={"url": href})]
            return [B("ref", src=href, label=self.inline(source) or text_escape(caption), src_dir=self.src_dir)]
        return self.children(el)

    def table(self, el: Node, collection: bool = False) -> B:
        collection = collection or "collection-content" in el.classes
        rows_el = el.find_all(lambda n: n.tag == "tr")
        thead = el.find(lambda n: n.tag == "thead")
        header: list[str] = []
        body_rows = []
        for tr in rows_el:
            cells = [c for c in tr.elements() if c.tag in ("td", "th")]
            in_head = thead is not None and thead.find(lambda n: n is tr) is not None
            if in_head and not header:
                header = [re.sub(r"\s+", " ", c.text()).strip() for c in cells]
            elif not in_head:
                body_rows.append(cells)
        if not header and body_rows and all(c.tag == "th" for c in body_rows[0]) and len(body_rows) > 0:
            header = [re.sub(r"\s+", " ", c.text()).strip() for c in body_rows.pop(0)]
        if not header:
            # Sin encabezado no hay columnas con nombre: se conserva como texto, fila a fila.
            return B("paragraph", "<br>".join(
                text_escape(" | ".join(cell_text(c) for c in cells)) for cells in body_rows
            ))
        rows, refs = [], []
        for cells in body_rows:
            values = [cell_text(c) for c in cells]
            values = (values + [""] * len(header))[: len(header)]
            anchor = cells[0].find(lambda n: n.tag == "a" and n.attrs.get("href")) if cells else None
            refs.append((self.src_dir, anchor.attrs["href"]) if anchor is not None else None)
            rows.append(values)
        block = B("table", table=TableData(header=header, rows=rows, refs=refs, src_dir=self.src_dir))
        if collection:
            block.props["collection"] = True
        return block


def parse_html(text: str, src_dir: str, links: Links, warnings: Warnings) -> Doc:
    return HtmlConverter(src_dir, links, warnings).convert(text)
