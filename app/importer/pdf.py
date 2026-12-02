"""PDF exportado por Notion → títulos, párrafos y listas (sin imágenes, tablas ni formato fino).

Solo se extrae texto con pypdf (`visitor_text`: posición, tamaño y nombre de fuente de cada fragmento): nunca
se renderiza ni se ejecuta contenido activo (JavaScript, formularios, adjuntos incrustados) del PDF.

Heurísticas (todas lineales en el nº de líneas):
  - Cuerpo = tamaño de fuente más frecuente (ponderado por caracteres). Título = línea (o grupo de ≤ 3 líneas
    contiguas) con tamaño ≥ 1.15× el cuerpo, o toda en negrita, corta (≤ 100 caracteres, ≤ 2 líneas, sin punto
    final) y del tamaño del cuerpo. Los 3 tamaños mayores distintos → heading_1/2/3; más niveles → heading_3.
  - Sin información tipográfica utilizable (un solo tamaño y nada en negrita, o sin tamaños) → respaldo: línea
    corta, aislada y toda en mayúsculas = título (heading_2).
  - Párrafos: líneas unidas mientras el salto vertical no supere el interlineado típico; guiones de fin de línea
    deshechos solo si la siguiente empieza en minúscula; viñetas y numeración → listas (una sola sangría de anidado).
  - Se descartan los números de página y las líneas repetidas de cabecera/pie.
"""

import logging
import re
import statistics
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from .model import MAX_BLOCKS_PER_PAGE, MAX_CONTENT, B, Doc, Warnings, fail, text_escape

MAX_PDF_PAGES = 300
MAX_PDF_CHARS = 2_000_000
HEADING_RATIO = 1.15            # tamaño mínimo (× cuerpo) para ser título por tamaño
MAX_SIZE_HEADING_CHARS = 200    # un grupo "grande" más largo es un párrafo destacado, no un título
MAX_BOLD_HEADING_CHARS = 100
MARGIN_ZONE = 0.12              # fracción superior/inferior de la página donde se buscan cabeceras y pies

BULLET_RE = re.compile(r"^[•◦▪●·‣∙■□○–*-]\s+(\S.*)$")
BULLET_GLYPH_RE = re.compile(r"^[•◦▪●·‣∙■□○]\s*(\S.*)$")
NUMBERED_RE = re.compile(r"^(?:\d{1,3}[.)]|[a-zA-Z]\))\s+(\S.*)$")
END_RE = re.compile(r"[.!?:;…»\"”)\]]$")
PAGE_NUMBER_RE = re.compile(
    r"^(?:(?:page|p[aá]g(?:ina|\.)?)\s*)?[-–]?\s*\d{1,4}\s*[-–]?(?:\s*(?:/|de|of)\s*\d{1,4})?$", re.I)
BOLD_RE = re.compile(r"bold|black|heavy|demi|semibold", re.I)
CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\u200b\ufeff]")
HYPHEN_END_RE = re.compile(r"[^\W\d_]-$")

logging.getLogger("pypdf").setLevel(logging.ERROR)


class PdfProblem(Exception):
    pass


@dataclass
class Line:
    page: int
    text: str
    size: float = 0.0      # 0 = desconocido
    bold: float = 0.0      # fracción de caracteres en fuente negrita
    x: float | None = None
    y: float | None = None
    margin: bool = False   # en la zona superior/inferior de la página
    level: int = 0         # 1-3 si es título (asignado al final)
    kind: str = ""         # "", "size", "bold"


def _clean(text: str) -> str:
    text = CONTROL_RE.sub("", text.replace("\xa0", " "))
    return re.sub(r"[ \t]+", " ", text).strip()


def _norm(text: str) -> str:
    return re.sub(r"[\W_]+", "", text.casefold())


def _font_is_bold(font) -> bool:
    try:
        if font is None:
            return False
        name = str(font.get("/BaseFont") or "")
        if BOLD_RE.search(name):
            return True
        descriptor = font.get("/FontDescriptor")
        if descriptor is not None:
            descriptor = descriptor.get_object()
            if BOLD_RE.search(str(descriptor.get("/FontName") or "")):
                return True
            if int(descriptor.get("/Flags") or 0) & 0x40000:  # ForceBold
                return True
    except Exception:
        pass
    return False


class _PageLines:
    """Recoge los fragmentos de una página con el visitor de pypdf y los agrupa en líneas."""

    def __init__(self, page_no: int, height: float, bottom: float):
        self.page_no = page_no
        self.height = height
        self.bottom = bottom
        self.lines: list[Line] = []
        self._frags: list[tuple[str, float, bool, float | None, float | None]] = []
        self._bold_cache: dict[str, bool] = {}
        self.chars = 0

    def visit(self, text, cm, tm, font, font_size):
        if not text or not text.strip("\n"):
            return
        size, x, y = 0.0, None, None
        try:
            a = tm[0] * cm[0] + tm[1] * cm[2]
            b = tm[0] * cm[1] + tm[1] * cm[3]
            c = tm[2] * cm[0] + tm[3] * cm[2]
            d = tm[2] * cm[1] + tm[3] * cm[3]
            scale = abs(a * d - b * c) ** 0.5
            size = abs(float(font_size or 0)) * scale
            x = tm[4] * cm[0] + tm[5] * cm[2] + cm[4]
            y = tm[4] * cm[1] + tm[5] * cm[3] + cm[5]
            if not (abs(x) < 1e7 and abs(y) < 1e7 and 0 < size < 1000):
                size, x, y = 0.0, None, None
        except Exception:
            size, x, y = 0.0, None, None
        key = str(font.get("/BaseFont")) if font is not None and hasattr(font, "get") else ""
        bold = self._bold_cache.get(key)
        if bold is None:
            bold = self._bold_cache[key] = _font_is_bold(font)
        parts = text.split("\n")
        for index, part in enumerate(parts):
            if index:
                # Salto de línea dentro del fragmento: nueva línea justo debajo (posición estimada).
                if y is not None:
                    y -= (size or 12.0) * 1.2
                self._frags.append(("\n", size, bold, x, y))
            if part:
                self._frags.append((part, size, bold, x, y))

    def build(self) -> list[Line]:
        current: dict | None = None
        out: list[dict] = []
        for text, size, bold, x, y in self._frags:
            if text == "\n":
                current = None
                continue
            if current is not None:
                if y is None or current["y"] is None:
                    same = False
                else:
                    same = abs(y - current["y"]) <= 0.5 * min(size or current["size0"], current["size0"]) + 0.01
                if same:
                    prev_text = current["parts"][-1]
                    if prev_text and not prev_text[-1].isspace() and not text[0].isspace():
                        current["parts"].append(" ")
                    current["parts"].append(text)
                    self._count(current, text, size, bold)
                    continue
            current = {"parts": [text], "x": x, "y": y, "size0": size or 12.0, "sizes": Counter(), "bold": 0, "chars": 0}
            self._count(current, text, size, bold)
            out.append(current)
        lines = []
        for item in out:
            text = _clean("".join(item["parts"]))
            if not text:
                continue
            chars = max(item["chars"], 1)
            size = 0.0
            if item["sizes"]:
                size = item["sizes"].most_common(1)[0][0]
            line = Line(self.page_no, text, size, item["bold"] / chars, item["x"], item["y"])
            if line.y is not None and self.height > 0:
                rel = (line.y - self.bottom) / self.height
                line.margin = rel >= 1 - MARGIN_ZONE or rel <= MARGIN_ZONE
            lines.append(line)
        return lines

    @staticmethod
    def _count(current, text, size, bold):
        n = len(text.strip())
        if n and size:
            current["sizes"][round(size * 2) / 2] += n
        current["chars"] += n
        if bold:
            current["bold"] += n


def _plain_lines(page_no: int, text: str) -> list[Line]:
    return [Line(page_no, clean) for clean in (_clean(t) for t in text.split("\n")) if clean]


def _drop_furniture(lines: list[Line], pages_with_text: int) -> list[Line]:
    """Quita números de página y cabeceras/pies repetidos en más de la mitad de las páginas."""
    pages_by_key: dict[str, set[int]] = {}
    for line in lines:
        if line.margin or line.y is None:
            key = re.sub(r"\d+", "#", _norm_keep(line.text))
            pages_by_key.setdefault(key, set()).add(line.page)
    kept = []
    for line in lines:
        if PAGE_NUMBER_RE.match(line.text) and (line.margin and line.y is not None):
            continue
        if line.margin and line.y is not None and pages_with_text >= 2:
            key = re.sub(r"\d+", "#", _norm_keep(line.text))
            if len(pages_by_key.get(key, ())) > pages_with_text / 2:
                continue
        kept.append(line)
    return kept


def _norm_keep(text: str) -> str:
    return re.sub(r"\s+", " ", text.casefold()).strip()


def _body_size(lines: list[Line]) -> float:
    weights: Counter = Counter()
    for line in lines:
        if line.size:
            weights[line.size] += len(line.text)
    return weights.most_common(1)[0][0] if weights else 0.0


def _mark_headings(lines: list[Line], body: float) -> bool:
    """Marca candidatos y asigna niveles. Devuelve True si el PDF tiene información tipográfica utilizable."""
    sizes = {line.size for line in lines if line.size}
    bold_chars = sum(line.bold * len(line.text) for line in lines)
    usable = bool(body) and (len(sizes) >= 2 or bold_chars > 0)
    if not usable:
        return False
    body_bold = sum(
        line.bold * len(line.text) for line in lines if line.size and abs(line.size - body) < 0.6
    ) / max(sum(len(line.text) for line in lines if line.size and abs(line.size - body) < 0.6), 1)
    allow_bold = body_bold < 0.4

    for line in lines:
        letters = sum(ch.isalpha() for ch in line.text)
        if letters < 2 or BULLET_GLYPH_RE.match(line.text):
            continue
        if line.size >= body * HEADING_RATIO:
            line.kind = "size"
        elif allow_bold and line.bold >= 0.9 and line.size and abs(line.size - body) < 0.6 and len(line.text) <= MAX_BOLD_HEADING_CHARS:
            line.kind = "bold"

    # Valida grupos de líneas contiguas del mismo tipo/tamaño (un título puede ocupar varias líneas).
    index = 0
    valid_sizes: set[float] = set()
    groups: list[list[Line]] = []
    while index < len(lines):
        line = lines[index]
        if not line.kind:
            index += 1
            continue
        group = [line]
        index += 1
        while (index < len(lines) and lines[index].kind == line.kind and lines[index].page == line.page
               and lines[index].size == line.size and group[-1].y is not None and lines[index].y is not None
               and 0 < group[-1].y - lines[index].y <= 1.6 * line.size):
            group.append(lines[index])
            index += 1
        text = " ".join(item.text for item in group)
        if line.kind == "bold":
            ok = len(group) <= 2 and len(text) <= MAX_BOLD_HEADING_CHARS and not re.search(r"[.;,]$", text)
        else:
            ok = len(group) <= 3 and len(text) <= MAX_SIZE_HEADING_CHARS and not (len(text) > 60 and text.endswith("."))
        if ok:
            groups.append(group)
            if line.kind == "size":
                valid_sizes.add(line.size)
        else:
            for item in group:
                item.kind = ""

    # Niveles: tamaños distintos (agrupando los casi iguales) de mayor a menor.
    levels: dict[float, int] = {}
    cluster_top: float | None = None
    rank = 0
    for size in sorted(valid_sizes, reverse=True):
        if cluster_top is None or cluster_top / size >= 1.06:
            rank += 1
            cluster_top = size
        levels[size] = min(rank, 3)
    bold_level = min(rank + 1, 3)
    for group in groups:
        level = levels.get(group[0].size, 3) if group[0].kind == "size" else bold_level
        for item in group:
            item.level = level
    return True


def _is_caps_title(text: str) -> bool:
    letters = [ch for ch in text if ch.isalpha()]
    return len(letters) >= 3 and len(text) <= 80 and text.upper() == text and not END_RE.search(text)


def _leading(lines: list[Line], body: float) -> float | None:
    gaps = []
    for prev, line in zip(lines, lines[1:]):
        if (prev.page == line.page and prev.y is not None and line.y is not None and not prev.level and not line.level
                and prev.size and line.size and (not body or (abs(prev.size - body) < 0.6 and abs(line.size - body) < 0.6))):
            gap = prev.y - line.y
            if 0 < gap < 3 * (line.size or 12):
                gaps.append(gap)
    if len(gaps) < 3:
        return None
    gaps.sort()
    lead = gaps[len(gaps) // 4]
    ref = body or statistics.median(line.size for line in lines if line.size)
    return min(lead, 1.25 * ref) if lead > 1.6 * ref else lead


def _join(parts: list[str]) -> str:
    out = ""
    for text in parts:
        if not out:
            out = text
        elif out.endswith("\u00ad"):
            out = out[:-1] + text
        elif HYPHEN_END_RE.search(out):
            # «informa-» + «ción» → «información»; «socio-» + «Económico» conserva el guion (compuesto).
            out = (out[:-1] + text) if text[:1].islower() else (out + text)
        else:
            out += " " + text
    return out.replace("\u00ad", "")


def _build_blocks(lines: list[Line], body: float, use_caps: bool, title_keys: set[str]) -> list[B]:
    lead = _leading(lines, body)
    page_longest: dict[int, int] = {}
    for line in lines:
        page_longest[line.page] = max(page_longest.get(line.page, 0), len(line.text))

    blocks: list[B] = []
    par: list[str] = []
    item: dict | None = None  # {"block": B, "parts": [...], "x": float|None, "size": float}
    last_top: B | None = None
    base_x: float | None = None
    state = {"title_done": False}

    def flush():
        nonlocal par, item
        if par:
            blocks.append(B("paragraph", text_escape(_join(par)[:MAX_CONTENT])))
            par = []
        if item:
            item["block"].content = text_escape(_join(item["parts"])[:MAX_CONTENT])
            item = None

    def end_list():
        nonlocal last_top, base_x
        last_top = None
        base_x = None

    i = 0
    prev: Line | None = None
    force_break = True
    while i < len(lines):
        line = lines[i]
        if line.level:
            group = [line]
            i += 1
            while i < len(lines) and lines[i].level == line.level and lines[i].kind == line.kind and lines[i].page == line.page \
                    and lines[i].size == line.size and group[-1].y is not None and lines[i].y is not None \
                    and 0 < group[-1].y - lines[i].y <= 1.6 * line.size and len(group) < 3:
                group.append(lines[i])
                i += 1
            flush()
            end_list()
            text = _join([g.text for g in group])
            first_heading = not state["title_done"]
            state["title_done"] = True
            if first_heading and line.page == 0 and _norm(text) in title_keys:
                pass  # duplica el título de la página importada
            else:
                blocks.append(B(f"heading_{line.level}", text_escape(text[:MAX_CONTENT])))
            prev, force_break = group[-1], True
            continue
        i += 1
        text = line.text
        has_geom = prev is not None and prev.y is not None and line.y is not None and prev.page == line.page
        brk = force_break or prev is None
        if not brk and prev is not None:
            if prev.page != line.page:
                brk = bool(END_RE.search(prev.text)) or not line.text[:1].islower() or item is not None
            elif has_geom:
                gap = prev.y - line.y
                ref = line.size or body or 12.0
                scaled = lead * ref / body if lead and body else lead  # el interlineado crece con el tamaño
                limit = max(scaled * 1.3, scaled + 0.3 * ref) if scaled else ref * 1.9
                brk = gap <= 0 or gap > limit \
                    or (prev.size and line.size and max(prev.size, line.size) / min(prev.size, line.size) > 1.1)
        force_break = False

        bullet = BULLET_RE.match(text)
        numbered = None if bullet else NUMBERED_RE.match(text)
        if bullet or numbered:
            flush()
            kind = "bulleted_list" if bullet else "numbered_list"
            content = (bullet or numbered).group(1)
            block = B(kind, "")
            nested = (last_top is not None and line.x is not None and base_x is not None
                      and line.x - base_x >= 0.9 * (line.size or body or 12.0)
                      and last_top.type in ("bulleted_list", "numbered_list"))
            if nested:
                last_top.children.append(block)
            else:
                blocks.append(block)
                last_top = block
                base_x = line.x
            item = {"block": block, "parts": [content], "x": line.x}
        elif item is not None and not brk and has_geom and line.x is not None and item["x"] is not None \
                and line.x >= item["x"] + 0.5 * (line.size or body or 12.0):
            item["parts"].append(text)  # continuación con sangría francesa
        else:
            if item is not None or brk:
                flush()
            if not par:
                end_list()
                # Título de respaldo (solo sin información tipográfica): línea corta, aislada y en mayúsculas.
                if use_caps and _is_caps_title(text):
                    blocks.append(B("heading_2", text_escape(text)))
                    prev, force_break = line, True
                    continue
            par.append(text)
        # Sin geometría (o con una sola línea) se mantiene el corte clásico por fin de frase en línea corta.
        if (lead is None or not has_geom) and END_RE.search(text) and len(text) < 0.8 * page_longest.get(line.page, 0) and not item:
            flush()
            force_break = True
        prev = line
    flush()
    return blocks


def _block_weight(block: B) -> int:
    return 1 + sum(_block_weight(child) for child in block.children)


def _chunks(blocks: list[B], limit: int) -> list[list[B]]:
    parts: list[list[B]] = []
    current: list[B] = []
    count = 0
    for block in blocks:
        weight = _block_weight(block)
        if current and count + weight > limit:
            parts.append(current)
            current, count = [], 0
        current.append(block)
        count += weight
    if current or not parts:
        parts.append(current)
    return parts


def parse_pdf(path: Path, fallback_title: str, warnings: Warnings) -> list[Doc]:
    """Devuelve una o varias páginas (si supera el máximo de bloques). Lanza PdfProblem si no sirve."""
    try:
        from pypdf import PdfReader
    except ImportError:  # pragma: no cover - dependencia declarada en requirements.txt
        fail("La importación de PDF no está disponible en este servidor", 500)
    all_lines: list[Line] = []
    pages_with_text = 0
    bad_pages = 0
    try:
        reader = PdfReader(str(path), strict=False)
        if reader.is_encrypted:
            try:
                if not reader.decrypt(""):
                    raise PdfProblem("El PDF está protegido con contraseña")
            except PdfProblem:
                raise
            except Exception:
                raise PdfProblem("El PDF está cifrado y no se puede leer")
        total = len(reader.pages)
        if total > MAX_PDF_PAGES:
            raise PdfProblem(f"El PDF tiene {total} páginas; el máximo es {MAX_PDF_PAGES}")
        title = fallback_title
        try:
            meta_title = reader.metadata.title if reader.metadata else None
            if isinstance(meta_title, str) and meta_title.strip() and len(meta_title.strip()) <= 200:
                title = meta_title.strip()
        except Exception:
            pass
        size = 0
        for number in range(total):
            try:
                page = reader.pages[number]
                try:
                    box = page.mediabox
                    height, bottom = float(box.height), float(box.bottom)
                except Exception:
                    height, bottom = 0.0, 0.0
                collector = _PageLines(number, height, bottom)
                text = page.extract_text(visitor_text=collector.visit) or ""
                lines = collector.build() or _plain_lines(number, text.replace("\x00", ""))
            except Exception:
                bad_pages += 1
                warnings.add(f"«{fallback_title}»: no se pudo leer el texto de la página {number + 1} del PDF")
                continue
            size += sum(len(line.text) for line in lines)
            if size > MAX_PDF_CHARS:
                warnings.add(f"«{fallback_title}»: el texto del PDF se recortó a {MAX_PDF_CHARS:,} caracteres")
                break
            if lines:
                pages_with_text += 1
                all_lines.extend(lines)
    except PdfProblem:
        raise
    except Exception:
        raise PdfProblem("El PDF está dañado o no se puede leer")
    if not all_lines:
        if bad_pages and bad_pages >= len(reader.pages):
            raise PdfProblem("El PDF está dañado o no se puede leer")
        raise PdfProblem("El PDF no contiene texto extraíble (¿es un documento escaneado o solo imágenes?)")

    all_lines = _drop_furniture(all_lines, pages_with_text)
    body = _body_size(all_lines)
    usable = _mark_headings(all_lines, body)
    title_keys = {_norm(title), _norm(fallback_title)} - {""}
    content = _build_blocks(all_lines, body, not usable, title_keys)
    if not content:
        raise PdfProblem("El PDF no contiene texto extraíble (¿es un documento escaneado o solo imágenes?)")

    notice = B("callout", text_escape(
        "Importado desde PDF: se conserva el texto y los títulos detectados; imágenes, tablas y formato fino se pierden."
    ), {"icon": "ℹ️"})
    docs = []
    for part, chunk in enumerate(_chunks(content, MAX_BLOCKS_PER_PAGE - 10), start=1):
        blocks = ([notice] if part == 1 else []) + chunk
        docs.append(Doc(title=title if part == 1 else f"{title} (parte {part})", blocks=blocks, fmt="pdf"))
    warnings.add(f"«{fallback_title}»: del PDF solo se conservan el texto, los títulos y las listas detectados; se pierden imágenes, tablas y formato fino")
    return docs
