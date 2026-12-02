"""Recepción del archivo subido y extracción segura del ZIP de Notion a un directorio temporal.

Nunca se usa el nombre de las entradas para escribir en disco: cada entrada se guarda como un
número dentro del directorio temporal y se recuerda su ruta virtual (POSIX, NFC) para resolver
enlaces. Se rechaza cualquier ruta con «..», absoluta, con NUL, enlaces simbólicos y ZIP cifrados.
"""

import re
import stat
import unicodedata
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from .model import fail

MAX_ENTRIES = 5000
MAX_TOTAL_BYTES = 1024 * 1024 * 1024
MAX_RATIO = 200          # descomprimido/comprimido, para entradas > 1 MB y para el total
MAX_NESTED_DEPTH = 3     # el ZIP subido es el nivel 1
CHUNK = 1024 * 1024

TEXT_FORMATS = {".md": "md", ".markdown": "md", ".csv": "csv", ".html": "html", ".htm": "html"}


@dataclass
class FileSet:
    root: Path
    files: dict[str, Path] = field(default_factory=dict)   # ruta virtual → archivo temporal
    entries: int = 0
    total: int = 0
    counter: int = 0
    kind: str = ""          # zip | md | html | csv | pdf

    def new_path(self) -> Path:
        self.counter += 1
        return self.root / f"f{self.counter}"


def save_upload(source, dest: Path, limit: int) -> int:
    """Copia el archivo subido a disco por trozos; corta en cuanto supera el límite."""
    size = 0
    with dest.open("wb") as out:
        while chunk := source.read(CHUNK):
            size += len(chunk)
            if size > limit:
                fail(f"El archivo supera el máximo de importación ({limit // (1024 * 1024)} MB)", 413)
            out.write(chunk)
    if size == 0:
        fail("El archivo está vacío", 400)
    return size


def safe_display_name(filename: str | None) -> str:
    name = (filename or "").replace("\\", "/").split("/")[-1]
    name = "".join(ch for ch in name if ch.isprintable() and ch != "\x00").strip()
    return unicodedata.normalize("NFC", name)[:120] or "archivo"


def detect_format(path: Path, filename: str) -> str:
    """Formato por contenido (firma) y extensión; nunca por el Content-Type del cliente."""
    with path.open("rb") as handle:
        head = handle.read(8192)
    ext = Path(filename).suffix.lower()
    if head.startswith((b"PK\x03\x04", b"PK\x05\x06")):
        return "zip"
    if b"%PDF-" in head[:1024]:
        return "pdf"
    if ext == ".zip":
        fail("El archivo .zip está dañado o no es un ZIP válido", 400)
    if ext == ".pdf":
        fail("El archivo .pdf no es un PDF válido", 400)
    if ext in TEXT_FORMATS:
        if b"\x00" in head:
            fail(f"El archivo {ext} no parece de texto", 400)
        return TEXT_FORMATS[ext]
    fail("Formato no soportado: sube un .zip exportado de Notion o un archivo .md, .csv, .html o .pdf", 415)


def collect(path: Path, filename: str, workdir: Path) -> FileSet:
    fileset = FileSet(root=workdir)
    kind = detect_format(path, filename)
    fileset.kind = kind
    if kind == "zip":
        _extract_zip(path, path.stat().st_size, 1, fileset)
        if not fileset.files:
            fail("El ZIP no contiene archivos importables", 400)
    else:
        name = safe_display_name(filename)
        if not Path(name).suffix:
            name += {"md": ".md", "csv": ".csv", "html": ".html", "pdf": ".pdf"}[kind]
        fileset.files[name] = path
        fileset.entries = 1
        fileset.total = path.stat().st_size
    return fileset


def _entry_parts(info: zipfile.ZipInfo) -> list[str] | None:
    name = info.filename
    if "\x00" in name:
        fail("El ZIP contiene nombres de archivo no válidos", 400)
    norm = name.replace("\\", "/")
    if norm.startswith("/") or re.match(r"^[A-Za-z]:", norm):
        fail("El ZIP contiene rutas absolutas", 400)
    raw_parts = norm.split("/")
    if any(part == ".." for part in raw_parts):
        fail("El ZIP contiene rutas no permitidas («..»)", 400)
    if stat.S_ISLNK(info.external_attr >> 16):
        fail("El ZIP contiene enlaces simbólicos, que no se admiten", 400)
    if info.flag_bits & 0x1:
        fail("El ZIP está cifrado con contraseña", 400)
    if info.is_dir():
        return None
    parts = [unicodedata.normalize("NFC", p) for p in raw_parts if p not in ("", ".")]
    if not parts or parts[0] == "__MACOSX" or any(p.startswith(".") for p in parts):
        return None
    return parts


def _extract_zip(zpath: Path, archive_size: int, depth: int, fileset: FileSet) -> None:
    try:
        archive = zipfile.ZipFile(zpath)
    except (zipfile.BadZipFile, OSError):
        fail("El archivo ZIP está dañado o no es válido", 400)
    with archive:
        plan: list[tuple[zipfile.ZipInfo, list[str]]] = []
        declared = 0
        for info in archive.infolist():
            fileset.entries += 1
            if fileset.entries > MAX_ENTRIES:
                fail(f"El ZIP tiene demasiados archivos (máximo {MAX_ENTRIES})", 400)
            parts = _entry_parts(info)
            if parts is None:
                continue
            declared += info.file_size
            if fileset.total + declared > MAX_TOTAL_BYTES:
                fail("El contenido descomprimido supera 1 GB", 400)
            if info.file_size > CHUNK and info.file_size > MAX_RATIO * max(info.compress_size, 1):
                fail("El ZIP tiene una tasa de compresión sospechosa (posible bomba ZIP)", 400)
            plan.append((info, parts))
        if declared > CHUNK and declared > MAX_RATIO * max(archive_size, 1):
            fail("El ZIP tiene una tasa de compresión sospechosa (posible bomba ZIP)", 400)

        for info, parts in plan:
            vpath = "/".join(parts)
            nested = len(parts) == 1 and vpath.lower().endswith(".zip")
            if not nested and vpath in fileset.files:
                continue
            target = fileset.new_path()
            written = 0
            try:
                with archive.open(info) as src, target.open("wb") as out:
                    while chunk := src.read(CHUNK):
                        written += len(chunk)
                        fileset.total += len(chunk)
                        if written > info.file_size or fileset.total > MAX_TOTAL_BYTES:
                            fail("El contenido descomprimido supera los límites permitidos", 400)
                        out.write(chunk)
            except (zipfile.BadZipFile, EOFError, OSError, RuntimeError, NotImplementedError):
                fail("El archivo ZIP está dañado o usa una compresión no soportada", 400)
            if nested:
                # Exportaciones grandes de Notion: «Export-…-Part-N.zip» en la raíz → mismo árbol.
                if depth >= MAX_NESTED_DEPTH:
                    fail(f"El ZIP tiene demasiados niveles de ZIP anidados (máximo {MAX_NESTED_DEPTH})", 400)
                _extract_zip(target, written, depth + 1, fileset)
                target.unlink(missing_ok=True)
                continue
            fileset.files[vpath] = target
