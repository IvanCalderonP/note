"""Markdown exportado por Notion → bloques intermedios.

No se interpreta HTML crudo: solo se reconocen `<aside>` (aviso), `<details><summary>` (alternar),
`<img>` sueltos y `<br>`; cualquier otra etiqueta queda como texto escapado.
"""

import re
import textwrap

from .model import B, Doc, Links, TableData, Warnings, code_language, text_escape

FENCE_RE = re.compile(r"^(`{3,}|~{3,})\s*([^`\s]*)")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
TODO_RE = re.compile(r"^[-*+]\s+\[([ xX])\](?:\s+(.*))?$")
BULLET_RE = re.compile(r"^[-*+]\s+(.*)$")
NUMBER_RE = re.compile(r"^\d{1,9}[.)]\s+(.*)$")
DIVIDER_RE = re.compile(r"^(?:-\s*){3,}$|^(?:\*\s*){3,}$|^(?:_\s*){3,}$")
_TARGET = r"<?([^()\s<>]*(?:\([^()\s]*\)[^()\s<>]*)*)>?(?:\s+\"[^\"]*\")?"
IMAGE_RE = re.compile(r"^!\[([^\]]*)\]\(\s*" + _TARGET + r"\s*\)$")
LINK_LINE_RE = re.compile(r"^\[((?:[^\[\]]|\[[^\[\]]*\])+)\]\(\s*" + _TARGET + r"\s*\)$")
INLINE_LINK_RE = re.compile(r"(!?)\[((?:[^\[\]]|\[[^\[\]]*\])*)\]\(\s*" + _TARGET + r"\s*\)")
URL_LINE_RE = re.compile(r"^<?(https?://[^\s<>]+?)>?$")
IMG_TAG_RE = re.compile(r"^<img\b[^>]*?\bsrc=\"([^\"]*)\"[^>]*?/?>$", re.I)
TABLE_SEP_RE = re.compile(r"^\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?$")
PROP_RE = re.compile(r"^([^\s:*#>`\[\]|<-][^:*#`\[\]|<>]{0,59}?):\s+(\S.*)$")
EMOJI_RE = re.compile(
    "^((?:[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\u2300-\u23FF\u2190-\u21FF\u3030\u303D"
    "\u3297\u3299\u00A9\u00AE\u203C\u2049\u2122\u2139][\uFE0F\u200D\U0001F3FB-\U0001F3FF"
    "\U0001F000-\U0001FAFF\u2600-\u27BF]*)+)\\s*"
)
SAFE_HREF = ("http://", "https://", "mailto:")


def split_emoji(text: str) -> tuple[str | None, str]:
    match = EMOJI_RE.match(text)
    if not match:
        return None, text
    return match.group(1)[:8], text[match.end():]


def link_html(href: str, label_html: str, src_dir: str, links: Links) -> str:
    href = href.strip()
    low = href.lower()
    if low.startswith(SAFE_HREF):
        return f'<a href="{text_escape(href).replace(chr(34), "&quot;")}">{label_html}</a>'
    if not href or href.startswith("#") or re.match(r"^[a-z][a-z0-9+.-]*:", low):
        return label_html  # ancla, javascript:, data:… → solo el texto
    return links.token(src_dir, href, label_html)


def md_inline(text: str, src_dir: str, links: Links) -> str:
    store: list[str] = []

    def keep(value: str) -> str:
        store.append(value)
        return f"\ue100{len(store) - 1}\ue101"

    text = re.sub(r"\\([\\`*_{}\[\]()#+\-.!~|<>])", lambda m: keep(text_escape(m.group(1))), text)
    text = re.sub(r"(`+)(.+?)\1", lambda m: keep(f"<code>{text_escape(m.group(2))}</code>"), text)
    text = re.sub(r"<br\s*/?>", lambda m: keep("<br>"), text, flags=re.I)

    def link(match: re.Match) -> str:
        label = md_inline(match.group(2), src_dir, links)
        if match.group(1):  # imagen en mitad del texto: se conserva su texto alternativo
            return keep(label)
        return keep(link_html(match.group(3), label, src_dir, links))

    text = INLINE_LINK_RE.sub(link, text)
    text = re.sub(r"<(https?://[^\s<>]+)>", lambda m: keep(link_html(m.group(1), text_escape(m.group(1)), src_dir, links)), text)
    text = text_escape(text)
    text = re.sub(r"\*\*\*(?=\S)(.+?)(?<=\S)\*\*\*", r"<b><i>\1</i></b>", text)
    text = re.sub(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"(?<!\w)__(?=\S)(.+?)(?<=\S)__(?!\w)", r"<b>\1</b>", text)
    text = re.sub(r"~~(?=\S)(.+?)(?<=\S)~~", r"<s>\1</s>", text)
    text = re.sub(r"(?<![*\w])\*(?=[^\s*])(.+?)(?<=[^\s*])\*(?![*\w])", r"<i>\1</i>", text)
    text = re.sub(r"(?<![_\w])_(?=[^\s_])(.+?)(?<=[^\s_])_(?![_\w])", r"<i>\1</i>", text)
    for _ in range(10):
        new = re.sub("\ue100(\\d+)\ue101", lambda m: store[int(m.group(1))], text)
        if new == text:
            break
        text = new
    return text


def md_plain(text: str) -> str:
    """Texto plano de una celda o título: etiquetas de enlace, sin marcas de formato."""
    text = INLINE_LINK_RE.sub(lambda m: m.group(2), text)
    text = re.sub(r"<br\s*/?>", " ", text, flags=re.I)
    text = re.sub(r"\\([\\`*_{}\[\]()#+\-.!~|<>])", r"\1", text)
    text = re.sub(r"(\*\*|__|~~|`)", "", text)
    return text.strip()


def _first_href(text: str):
    match = INLINE_LINK_RE.search(text)
    return match.group(3) if match and not match.group(1) else None


def _split_row(line: str) -> list[str]:
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|") and not line.endswith("\\|"):
        line = line[:-1]
    return [cell.strip().replace("\\|", "|") for cell in re.split(r"(?<!\\)\|", line)]


def parse_table(lines: list[str], src_dir: str) -> TableData:
    header = [md_plain(c) for c in _split_row(lines[0])]
    rows, refs = [], []
    for line in lines[2:]:
        cells = _split_row(line)
        cells = (cells + [""] * len(header))[: len(header)]
        href = _first_href(cells[0]) if cells else None
        refs.append((src_dir, href) if href else None)
        rows.append([md_plain(c) for c in cells])
    return TableData(header=header, rows=rows, refs=refs, src_dir=src_dir)


def _collect_html(lines: list[str], start: int, tag: str) -> tuple[str, int]:
    depth = 0
    open_re = re.compile(rf"<{tag}\b", re.I)
    close_re = re.compile(rf"</{tag}\s*>", re.I)
    end = start
    for end in range(start, len(lines)):
        depth += len(open_re.findall(lines[end])) - len(close_re.findall(lines[end]))
        if depth <= 0:
            break
    chunk = "\n".join(lines[start:end + 1])
    chunk = re.sub(rf"^\s*<{tag}\b[^>]*>", "", chunk, count=1, flags=re.I)
    chunk = re.sub(rf"</{tag}\s*>\s*$", "", chunk, count=1, flags=re.I)
    return textwrap.dedent(chunk), end + 1


def _is_block_start(line: str, next_line: str | None) -> bool:
    return bool(
        FENCE_RE.match(line) or HEADING_RE.match(line) or TODO_RE.match(line) or BULLET_RE.match(line)
        or NUMBER_RE.match(line) or DIVIDER_RE.match(line) or line.startswith(">")
        or IMAGE_RE.match(line) or LINK_LINE_RE.match(line) or line.lower().startswith(("<aside", "<details"))
        or (line.startswith("|") and next_line is not None and TABLE_SEP_RE.match(next_line.strip()))
    )


class MarkdownParser:
    def __init__(self, src_dir: str, links: Links, warnings: Warnings):
        self.src_dir = src_dir
        self.links = links
        self.warnings = warnings

    def inline(self, text: str) -> str:
        return md_inline(text, self.src_dir, self.links)

    def parse(self, text: str) -> Doc:
        text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "").lstrip("\ufeff")
        lines = text.split("\n")
        doc = Doc(fmt="md")
        i = 0
        while i < len(lines) and not lines[i].strip():
            i += 1
        if i < len(lines) and re.match(r"^#\s+\S", lines[i].strip()):
            doc.title = md_plain(lines[i].strip()[1:].strip())
            i += 1
        j = i
        while j < len(lines) and not lines[j].strip():
            j += 1
        k = j
        pairs = []
        while k < len(lines) and lines[k].strip() and (m := PROP_RE.match(lines[k].strip())):
            pairs.append((m.group(1).strip(), m.group(2).strip()))
            k += 1
        if pairs and (k == len(lines) or not lines[k].strip()):
            doc.prop_pairs = [(key, md_plain(value)) for key, value in pairs]
            doc.prop_blocks = [B("paragraph", self.inline(lines[n].strip())) for n in range(j, k)]
            i = k
        doc.blocks = self.blocks(lines[i:])
        return doc

    def blocks(self, lines: list[str]) -> list[B]:
        out: list[B] = []
        stack: list[tuple[int, B]] = []
        n = len(lines)

        def place(block: B, indent: int):
            while stack and stack[-1][0] >= indent:
                stack.pop()
            (stack[-1][1].children if stack else out).append(block)
            stack.append((indent, block))

        i = 0
        while i < n:
            raw = lines[i].expandtabs(4)
            if not raw.strip():
                i += 1
                continue
            indent = len(raw) - len(raw.lstrip(" "))
            line = raw.strip()
            nxt = lines[i + 1] if i + 1 < n else None
            low = line.lower()

            if m := FENCE_RE.match(line):
                fence = m.group(1)
                body = []
                i += 1
                while i < n:
                    r = lines[i].expandtabs(4)
                    stripped = r.strip()
                    if stripped.startswith(fence) and not stripped.strip(fence[0]):
                        i += 1
                        break
                    body.append(r[indent:] if not r[:indent].strip() else r.lstrip())
                    i += 1
                place(B("code", "\n".join(body), {"language": code_language(m.group(2))}), indent)
                continue
            if low.startswith("<aside"):
                inner, i = _collect_html(lines, i, "aside")
                place(self.callout(inner), indent)
                continue
            if low.startswith("<details"):
                inner, i = _collect_html(lines, i, "details")
                place(self.toggle(inner), indent)
                continue
            if line.startswith("|") and nxt is not None and TABLE_SEP_RE.match(nxt.strip()):
                table_lines = []
                while i < n and lines[i].strip().startswith("|"):
                    table_lines.append(lines[i])
                    i += 1
                place(B("table", table=parse_table(table_lines, self.src_dir)), indent)
                continue
            if line.startswith(">"):
                parts = []
                while i < n and lines[i].strip().startswith(">"):
                    parts.append(self.inline(re.sub(r"^>\s?", "", lines[i].strip())))
                    i += 1
                place(B("quote", "<br>".join(parts)), indent)
                continue
            i += 1
            if m := HEADING_RE.match(line):
                place(B(f"heading_{min(len(m.group(1)), 3)}", self.inline(m.group(2))), indent)
            elif DIVIDER_RE.match(line):
                place(B("divider"), indent)
            elif m := TODO_RE.match(line):
                place(B("to_do", self.inline(m.group(2) or ""), {"checked": m.group(1) != " "}), indent)
            elif m := BULLET_RE.match(line):
                place(B("bulleted_list", self.inline(m.group(1))), indent)
            elif m := NUMBER_RE.match(line):
                place(B("numbered_list", self.inline(m.group(1))), indent)
            elif m := IMAGE_RE.match(line):
                place(B("image", src=m.group(2), label=md_plain(m.group(1)), src_dir=self.src_dir), indent)
            elif m := IMG_TAG_RE.match(line):
                place(B("image", src=m.group(1), src_dir=self.src_dir), indent)
            elif m := LINK_LINE_RE.match(line):
                place(B("ref", src=m.group(2), label=self.inline(m.group(1)), src_dir=self.src_dir), indent)
            elif m := URL_LINE_RE.match(line):
                place(B("bookmark", props={"url": m.group(1)}), indent)
            elif re.fullmatch(r"</?[a-zA-Z][^>]*>", line):
                continue  # etiqueta HTML suelta (p. ej. un </aside> huérfano): se ignora
            else:
                parts = [self.inline(line)]
                while i < n:
                    r = lines[i].expandtabs(4)
                    if not r.strip() or len(r) - len(r.lstrip(" ")) != indent:
                        break
                    if _is_block_start(r.strip(), lines[i + 1] if i + 1 < n else None):
                        break
                    parts.append(self.inline(r.strip()))
                    i += 1
                place(B("paragraph", "<br>".join(parts)), indent)
        return out

    def callout(self, inner: str) -> B:
        icon = None
        inner = inner.strip("\n")
        img = re.match(r"^\s*<img\b[^>]*>\s*", inner, re.I)
        if img:
            alt = re.search(r'alt="([^"]*)"', img.group(0))
            icon, _ = split_emoji(alt.group(1)) if alt else (None, "")
            inner = inner[img.end():]
        stripped = inner.lstrip()
        if icon is None:
            icon, rest = split_emoji(stripped)
            if icon:
                inner = rest
        children = self.blocks(inner.split("\n"))
        content = ""
        if children and children[0].type == "paragraph":
            first = children.pop(0)
            content = first.content
            children = first.children + children
        return B("callout", content, {"icon": icon or "💡"}, children)

    def toggle(self, inner: str) -> B:
        summary = ""
        match = re.search(r"<summary\b[^>]*>(.*?)</summary>", inner, re.S | re.I)
        if match:
            summary = re.sub(r"<[^>]+>", "", match.group(1)).strip()
            inner = inner[: match.start()] + inner[match.end():]
        children = self.blocks(textwrap.dedent(inner).split("\n"))
        return B("toggle", self.inline(summary), {"open": False}, children)


def parse_markdown(text: str, src_dir: str, links: Links, warnings: Warnings) -> Doc:
    return MarkdownParser(src_dir, links, warnings).parse(text)
