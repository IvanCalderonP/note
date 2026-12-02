import html
import re
from html.parser import HTMLParser

ALLOWED_TAGS = {"b", "i", "u", "s", "code", "mark", "a", "br", "span"}
ALIASES = {"strong": "b", "em": "i", "strike": "s", "del": "s"}
SAFE_SCHEMES = ("http://", "https://", "mailto:")
# Colores de texto (c-*) y de fondo (bg-*): únicas clases permitidas en <span>.
COLOR_NAMES = ("gray", "brown", "orange", "yellow", "green", "blue", "purple", "pink", "red")
TEXT_COLOR_CLASSES = frozenset(f"c-{name}" for name in COLOR_NAMES)
BG_COLOR_CLASSES = frozenset(f"bg-{name}" for name in COLOR_NAMES)
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)


def _span_classes(value: str | None) -> str:
    """Como mucho un color de texto y uno de fondo de la lista blanca; el resto se descarta."""
    text = bg = None
    for token in (value or "").split():
        if text is None and token in TEXT_COLOR_CLASSES:
            text = token
        elif bg is None and token in BG_COLOR_CLASSES:
            bg = token
    return " ".join(c for c in (text, bg) if c)


def _mention_tag(attrs: dict) -> str | None:
    """<a class="mention"> solo con data-page-id UUID y href exactamente «#/p/<ese uuid>»."""
    page_id = (attrs.get("data-page-id") or "").strip()
    if not UUID_RE.fullmatch(page_id):
        return None
    page_id = page_id.lower()
    if (attrs.get("href") or "").strip().lower() != f"#/p/{page_id}":
        return None
    return f'<a class="mention" data-page-id="{page_id}" href="#/p/{page_id}">'


class _HtmlSanitizer(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.stack: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
            return
        if self.skip:
            return
        tag = ALIASES.get(tag, tag)
        if tag not in ALLOWED_TAGS:
            return
        if tag == "br":
            self.out.append("<br>")
            return
        if tag == "a":
            values = dict(attrs)
            if "mention" in (values.get("class") or "").split():
                mention = _mention_tag(values)
                if mention is None:
                    return
                self.out.append(mention)
                self.stack.append(tag)
                return
            href = (values.get("href") or "").strip()
            if not href.lower().startswith(SAFE_SCHEMES):
                return
            self.out.append(
                f'<a href="{html.escape(href, quote=True)}" target="_blank" rel="noopener noreferrer">'
            )
        elif tag == "span":
            classes = _span_classes(dict(attrs).get("class"))
            self.out.append(f'<span class="{classes}">' if classes else "<span>")
        else:
            self.out.append(f"<{tag}>")
        self.stack.append(tag)

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip = max(0, self.skip - 1)
            return
        if self.skip:
            return
        tag = ALIASES.get(tag, tag)
        if tag in self.stack:
            while self.stack:
                closed = self.stack.pop()
                self.out.append(f"</{closed}>")
                if closed == tag:
                    break

    def handle_data(self, data):
        if not self.skip:
            self.out.append(html.escape(data, quote=False))


def sanitize_html(value: str) -> str:
    parser = _HtmlSanitizer()
    parser.feed(value or "")
    parser.close()
    while parser.stack:
        parser.out.append(f"</{parser.stack.pop()}>")
    return "".join(parser.out)


def html_to_text(value: str) -> str:
    text = re.sub(r"<br\s*/?>", "\n", value or "")
    text = re.sub(r"<[^>]+>", "", text)
    return html.unescape(text)


_MENTION_RE = re.compile(
    r'<a class="mention" data-page-id="([0-9a-f-]{36})" href="#/p/[0-9a-f-]{36}">(.*?)</a>', re.S
)
_LEADING_ICON_RE = re.compile(r"^\s*[^\w\s]+\s+(?=\S)")


def _mention_markdown(match: re.Match) -> str:
    # El texto guardado es «icono título»: en Markdown queda [título](#/p/uuid).
    label = re.sub(r"<[^>]+>", "", match.group(2))
    label = _LEADING_ICON_RE.sub("", label).strip() or "Página"
    label = label.replace("[", "\\[").replace("]", "\\]")
    return f"[{label}](#/p/{match.group(1)})"


def html_to_markdown(value: str) -> str:
    text = re.sub(r"<br\s*/?>", "\n", value or "")
    text = _MENTION_RE.sub(_mention_markdown, text)
    text = re.sub(r'<a href="([^"]+)"[^>]*>(.*?)</a>', r"[\2](\1)", text, flags=re.S)
    text = re.sub(r"<b>(.*?)</b>", r"**\1**", text, flags=re.S)
    text = re.sub(r"<i>(.*?)</i>", r"*\1*", text, flags=re.S)
    text = re.sub(r"<s>(.*?)</s>", r"~~\1~~", text, flags=re.S)
    text = re.sub(r"<code>(.*?)</code>", r"`\1`", text, flags=re.S)
    text = re.sub(r"<[^>]+>", "", text)
    return html.unescape(text)
