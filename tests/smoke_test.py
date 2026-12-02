"""Pruebas de extremo a extremo de la API y del WebSocket. Solo usa la biblioteca estándar.

Uso:
    python tests/smoke_test.py                 (apunta a http://localhost:8100)
    BASE_URL=http://localhost:8000 python tests/smoke_test.py
"""

import base64
import csv
import http.client
import http.cookiejar
import io
import json
import os
import re
import socket
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
import zlib
from urllib.parse import urlsplit

BASE = os.getenv("BASE_URL", "http://localhost:8100").rstrip("/")
results: list[tuple[str, bool]] = []


def check(name: str, condition, detail=""):
    results.append((name, bool(condition)))
    status = "PASS" if condition else "FAIL"
    suffix = "" if condition else f"  -> {detail}"
    print(f"{status} {name}{suffix}")


class Client:
    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    def call(self, method, path, body=None, raw=None, headers=None):
        data = None
        hdrs = dict(headers or {})
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        elif raw is not None:
            data = raw
        request = urllib.request.Request(BASE + path, data=data, method=method, headers=hdrs)
        try:
            with self.opener.open(request, timeout=30) as response:
                return response.status, response.read(), response.headers
        except urllib.error.HTTPError as err:
            return err.code, err.read(), err.headers

    def j(self, method, path, body=None):
        status, payload, _ = self.call(method, path, body)
        try:
            return status, json.loads(payload.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return status, payload


class MiniWebSocket:
    """Cliente WebSocket mínimo (RFC 6455) para no depender de librerías externas."""

    def __init__(self, path, cookie=None, client_id=None, origin=None):
        parts = urlsplit(BASE)
        host, port = parts.hostname, parts.port or 80
        self.closed_code = None
        self.status = None
        self.sock = socket.create_connection((host, port), timeout=10)
        key = base64.b64encode(os.urandom(16)).decode()
        if client_id:
            path += f"?client={client_id}"
        lines = [
            f"GET {path} HTTP/1.1", f"Host: {host}:{port}", "Upgrade: websocket", "Connection: Upgrade",
            f"Sec-WebSocket-Key: {key}", "Sec-WebSocket-Version: 13",
        ]
        if cookie:
            lines.append(f"Cookie: notion_session={cookie}")
        if origin:
            lines.append(f"Origin: {origin}")
        self.sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(1)
            if not chunk:
                break
            head += chunk
        self.status = int(head.split(b" ", 2)[1]) if head else 0
        self.buffer = b""

    @property
    def ok(self):
        return self.status == 101

    def _read(self, n):
        while len(self.buffer) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("cerrado")
            self.buffer += chunk
        data, self.buffer = self.buffer[:n], self.buffer[n:]
        return data

    def _send_frame(self, opcode, payload: bytes):
        header = bytes([0x80 | opcode])
        length = len(payload)
        if length < 126:
            header += bytes([0x80 | length])
        elif length < 65536:
            header += bytes([0x80 | 126]) + struct.pack("!H", length)
        else:
            header += bytes([0x80 | 127]) + struct.pack("!Q", length)
        mask = os.urandom(4)
        self.sock.sendall(header + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    def send(self, message):
        self._send_frame(0x1, json.dumps(message).encode())

    def send_raw(self, text: str):
        self._send_frame(0x1, text.encode())

    def recv(self, timeout=5.0):
        """Devuelve el siguiente mensaje JSON, o None si vence el plazo o se cierra."""
        self.sock.settimeout(timeout)
        try:
            while True:
                b1, b2 = self._read(2)
                opcode, length = b1 & 0x0F, b2 & 0x7F
                if length == 126:
                    length = struct.unpack("!H", self._read(2))[0]
                elif length == 127:
                    length = struct.unpack("!Q", self._read(8))[0]
                payload = self._read(length)
                if opcode == 0x8:
                    self.closed_code = struct.unpack("!H", payload[:2])[0] if len(payload) >= 2 else 1005
                    return None
                if opcode == 0x9:
                    self._send_frame(0xA, payload)
                    continue
                if opcode == 0x1:
                    return json.loads(payload.decode())
        except (socket.timeout, TimeoutError, ConnectionError, OSError):
            return None

    def wait_for(self, predicate, timeout=5.0):
        deadline = time.monotonic() + timeout
        while (left := deadline - time.monotonic()) > 0:
            message = self.recv(left)
            if message is None:
                return None
            if predicate(message):
                return message
        return None

    def close(self):
        try:
            self._send_frame(0x8, struct.pack("!H", 1000))
            self.sock.close()
        except OSError:
            pass


def session_cookie(client):
    return next((c.value for c in client.jar if c.name == "notion_session"), None)


def upload_body(filename: str, content: bytes):
    boundary = "----pytest" + uuid.uuid4().hex
    head = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        "Content-Type: text/plain\r\n\r\n"
    ).encode("utf-8")
    tail = f"\r\n--{boundary}--\r\n".encode("utf-8")
    return head + content + tail, {"Content-Type": f"multipart/form-data; boundary={boundary}"}


# --- Utilidades para la importación desde Notion ---------------------------------------------
def tiny_png(rgb=(46, 170, 220)) -> bytes:
    raw = b"".join(b"\x00" + bytes(rgb) * 8 for _ in range(8))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 8, 8, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def make_pdf(pages, title=None) -> bytes:
    """PDF mínimo escrito a mano (Helvetica, una línea por elemento; lista vacía = página sin texto)."""
    esc = lambda t: t.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")  # noqa: E731
    objects = [(1, b"<< /Type /Catalog /Pages 2 0 R >>"), None,
               (3, b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")]
    kids, next_id = [], 4
    for lines in pages:
        if lines:
            stream = "BT /F1 12 Tf 72 740 Td 16 TL\n" + "".join(f"({esc(l)}) Tj T*\n" if l else "T*\n" for l in lines) + "ET"
        else:
            stream = "0 0 1 rg 72 72 200 200 re f"
        data = stream.encode("cp1252")
        objects.append((next_id, f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> /Contents {next_id + 1} 0 R >>".encode()))
        objects.append((next_id + 1, b"<< /Length %d >>\nstream\n" % len(data) + data + b"\nendstream"))
        kids.append(f"{next_id} 0 R")
        next_id += 2
    objects[1] = (2, f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(pages)} >>".encode())
    info = None
    if title:
        info = next_id
        objects.append((info, f"<< /Title ({esc(title)}) >>".encode("cp1252")))
    out, offsets = bytearray(b"%PDF-1.4\n"), {}
    for oid, body in objects:
        offsets[oid] = len(out)
        out += f"{oid} 0 obj\n".encode() + body + b"\nendobj\n"
    xref, size = len(out), max(offsets) + 1
    out += f"xref\n0 {size}\n0000000000 65535 f \n".encode()
    out += "".join(f"{offsets[o]:010d} 00000 n \n" for o in range(1, size)).encode()
    trailer = f"<< /Size {size} /Root 1 0 R" + (f" /Info {info} 0 R" if info else "") + " >>"
    out += f"trailer\n{trailer}\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def make_pdf_layout(pages, title=None) -> bytes:
    """PDF mínimo con fuentes y posiciones: cada página es una lista de (fuente, tamaño, x, y, texto).
    F1 = Helvetica, F2 = Helvetica-Bold; una página que es str se usa tal cual como flujo de contenido."""
    esc = lambda t: t.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")  # noqa: E731
    objects = [(1, b"<< /Type /Catalog /Pages 2 0 R >>"), None,
               (3, b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"),
               (4, b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")]
    kids, next_id = [], 5
    for items in pages:
        stream = items if isinstance(items, str) else "".join(
            f"BT /{f} {size} Tf {x} {y} Td ({esc(t)}) Tj ET\n" for f, size, x, y, t in items)
        data = stream.encode("cp1252")
        objects.append((next_id, f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents {next_id + 1} 0 R >>".encode()))
        objects.append((next_id + 1, b"<< /Length %d >>\nstream\n" % len(data) + data + b"\nendstream"))
        kids.append(f"{next_id} 0 R")
        next_id += 2
    objects[1] = (2, f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(pages)} >>".encode())
    info = None
    if title:
        info = next_id
        objects.append((info, f"<< /Title ({esc(title)}) >>".encode("cp1252")))
    out, offsets = bytearray(b"%PDF-1.4\n"), {}
    for oid, body in objects:
        offsets[oid] = len(out)
        out += f"{oid} 0 obj\n".encode() + body + b"\nendobj\n"
    xref, size = len(out), max(offsets) + 1
    out += f"xref\n0 {size}\n0000000000 65535 f \n".encode()
    out += "".join(f"{offsets[o]:010d} 00000 n \n" for o in range(1, size)).encode()
    trailer = f"<< /Size {size} /Root 1 0 R" + (f" /Info {info} 0 R" if info else "") + " >>"
    out += f"trailer\n{trailer}\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


class PdfFlow:
    """Coloca líneas de arriba abajo (interlineado 1.3×tamaño) para construir páginas de prueba."""

    def __init__(self):
        self.y, self.items = 740.0, []

    def line(self, text, size=11, bold=False, x=72):
        self.items.append(("F2" if bold else "F1", size, x, round(self.y, 1), text))
        self.y -= size * 1.3

    def gap(self, points):
        self.y -= points

    def heading(self, text, size):
        self.gap(10)
        self.line(text, size, bold=True)
        self.gap(6)

    def para(self, lines, size=11):
        for text in lines:
            self.line(text, size)
        self.gap(size * 0.9)

    def footer(self, text):
        self.items.append(("F1", 9, 290, 40, text))


def zip_bytes(entries, compression=zipfile.ZIP_DEFLATED) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", compression) as archive:
        for name, content in entries:
            if isinstance(name, zipfile.ZipInfo):
                archive.writestr(name, content)
            else:
                archive.writestr(name, content)
    return data.getvalue()


def notion_markdown_zip(tag: str) -> bytes:
    """Exportación «Markdown y CSV» con la estructura real de Notion."""
    h = lambda c: c * 32  # noqa: E731
    root, sub, db = f"Raiz {tag} {h('1')}", f"Sub página {h('2')}", f"Tareas {h('3')}"
    q = lambda s: urllib.parse.quote(s)  # noqa: E731
    root_md = f"""# Raiz {tag}

Texto **negrita**, *cursiva*, ~~tachado~~ y `código` con [web](https://example.com) y [malo](javascript:alert(1)).

<aside>
🚀 Aviso con icono

</aside>

- Uno
    - Dos
        - Tres
- [x] Tarea hecha
- [ ] Tarea pendiente

<details>
<summary>Más</summary>

Dentro del alternar

</details>

```py
print("hola")
```

> Cita

---

| Fruta | Cantidad |
| --- | --- |
| Manzana | 3 |
| Pera | 4 |

Ver [Sub página]({q(root)}/{q(sub)}.md) aquí y [roto](Nada%20{h('f')}.md).

[Sub página]({q(root)}/{q(sub)}.md)

[Tareas]({q(root)}/{q(db)}.csv)
"""
    sub_md = f"# Sub página\n\n![foto.png]({q(sub)}/foto.png)\n\nVolver a [Raiz]({q('../' + root)}.md).\n"
    buf = io.StringIO()
    csv.writer(buf).writerows([
        ["Nombre", "Estado", "Etiquetas", "Fecha", "Hecho", "Horas", "Web"],
        ["Diseñar", "En curso", "A, B", "January 5, 2024", "Yes", "3.5", "https://example.com/a"],
        ["Probar", "Hecho", "B", "2024-02-10", "No", "2", "https://example.com/b"],
        ["Publicar", "En curso", "A", "", "No", "1", ""],
    ])
    return zip_bytes([
        (f"{root}.md", root_md),
        (f"{root}/{sub}.md", sub_md),
        (f"{root}/{sub}/foto.png", tiny_png()),
        (f"{root}/{db}.csv", "\ufeff" + buf.getvalue()),
        (f"{root}/{db}_all.csv", "\ufeff" + buf.getvalue()),
        (f"{root}/{db}/Diseñar {h('4')}.md", "# Diseñar\n\nEstado: En curso\nHoras: 3.5\n\nContenido de la fila.\n"),
        ("__MACOSX/._x", b"x"),
    ])


def notion_html(title, body, icon="", header_extra="") -> str:
    icon_html = f'<div class="page-header-icon"><span class="icon">{icon}</span></div>' if icon else ""
    return (f'<html><head><meta charset="utf-8"><title>{title}</title><style>p{{}}</style></head><body>'
            f'<article class="page sans"><header>{icon_html}<h1 class="page-title">{title}</h1>{header_extra}</header>'
            f'{body}</article></body></html>')


def import_file(client, ws, filename, content: bytes):
    body, headers = upload_body(filename, content)
    status, payload, _ = client.call("POST", f"/api/workspaces/{ws}/import", raw=body, headers=headers)
    try:
        return status, json.loads(payload.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return status, payload


def run_import_tests(owner, ws, run):
    """Importación desde Notion: formatos, árbol, tipos, seguridad, permisos y deshacer."""
    def pages_of(ws_id):
        return owner.j("GET", f"/api/workspaces/{ws_id}/pages")[1]

    def blocks_of(page_id):
        return owner.j("GET", f"/api/pages/{page_id}")[1]

    # Markdown suelto
    md = f"# Nota {run}\n\nHola **mundo** y [enlace](https://example.com).\n\n- uno\n    - dos\n\n## Sección\n".encode()
    status, res = import_file(owner, ws, f"nota {run}.md", md)
    check("importar .md suelto crea contenedora y página", status == 201 and res.get("pages") == 1 and res["root_title"].startswith("Importado de Notion – "), (status, res))
    sidebar = pages_of(ws)
    note = next((p for p in sidebar if p["title"] == f"Nota {run}"), None)
    check("la página importada cuelga de la contenedora", note is not None and note["parent_id"] == res.get("root_id"), note)
    data = blocks_of(note["id"]) if note else {"blocks": []}
    by_text = {b["content"]: b for b in data["blocks"]}
    dos = by_text.get("dos")
    uno = by_text.get("uno")
    check("Markdown: negrita, enlace seguro, título y lista anidada",
          any("<b>mundo</b>" in b["content"] and 'href="https://example.com"' in b["content"] for b in data["blocks"])
          and any(b["type"] == "heading_2" for b in data["blocks"])
          and dos is not None and uno is not None and dos["parent_block_id"] == uno["id"], data["blocks"])

    # HTML suelto
    page_html = notion_html(f"Web {run}", '<div class="page-body"><h2 class="block-color-red">Rojo</h2>'
                            '<p>Texto <mark class="highlight-blue_background">azul</mark><script>alert(1)</script>'
                            '<a href="javascript:alert(1)">x</a></p><hr/></div>', icon="🌐")
    status, res = import_file(owner, ws, f"web {run}.html", page_html.encode())
    web = next((p for p in pages_of(ws) if p["title"] == f"Web {run}"), None)
    blocks = blocks_of(web["id"])["blocks"] if web else []
    check("importar .html suelto: icono, título con color, resaltado y sin script",
          status == 201 and web is not None and web["icon"] == "🌐"
          and any(b["type"] == "heading_2" and b["props"].get("color") == "red" for b in blocks)
          and any('<span class="bg-blue">azul</span>' in b["content"] for b in blocks)
          and not any("script" in b["content"] or "javascript" in b["content"] for b in blocks)
          and any(b["type"] == "divider" for b in blocks), (status, res, blocks))

    # CSV suelto → base de datos con tipos inferidos
    csv_text = "Nombre,Edad,Activo,Equipo,Alta\nAna,30,Yes,Rojo,2024-01-02\nLuis,41,No,Rojo,\"March 3, 2024\"\nEva,25,Yes,Azul,\n"
    status, res = import_file(owner, ws, f"gente {run}.csv", csv_text.encode())
    db = next((p for p in pages_of(ws) if p["title"] == f"gente {run}" and p["kind"] == "database"), None)
    rows = owner.j("GET", f"/api/databases/{db['id']}/rows")[1] if db else {}
    types = {p["name"]: p["type"] for p in rows.get("database", {}).get("props_def", [])}
    check("importar .csv: base de datos con tipos inferidos",
          status == 201 and res.get("databases") == 1 and res.get("rows") == 3
          and types == {"Nombre": "title", "Edad": "number", "Activo": "checkbox", "Equipo": "select", "Alta": "date"}, (status, res, types))
    ana = next((r for r in rows.get("rows", []) if r["title"] == "Ana"), {})
    props = {p["name"]: p["id"] for p in rows.get("database", {}).get("props_def", [])}
    check("importar .csv: filas con propiedades tipadas y vista de tabla",
          ana.get("properties", {}).get(props.get("Edad")) == 30.0 and ana["properties"].get(props.get("Activo")) is True
          and ana["properties"].get(props.get("Alta")) == "2024-01-02"
          and rows["database"]["views"][0]["type"] == "table" and [r["title"] for r in rows["rows"]] == ["Ana", "Luis", "Eva"],
          ana)

    # PDF con texto de varias páginas
    pdf = make_pdf([["INFORME", "", f"Primer parrafo {run} del documento."], ["Segunda pagina con texto."]], title=f"Informe {run}")
    status, res = import_file(owner, ws, "informe.pdf", pdf)
    report = next((p for p in pages_of(ws) if p["title"] == f"Informe {run}"), None)
    text = " ".join(b["content"] for b in blocks_of(report["id"])["blocks"]) if report else ""
    check("importar .pdf: página con el texto de todas las páginas y aviso de pérdida de formato",
          status == 201 and f"Primer parrafo {run}" in text and "Segunda pagina" in text
          and any("PDF" in w for w in res.get("warnings", [])), (status, res, text[:300]))
    # PDF con jerarquía tipográfica: títulos por tamaño/negrita, listas, párrafos, sin pies ni números de página
    pdf_title = f"Informe tipografico {run}"
    pages = []
    for number in (1, 2):
        flow = PdfFlow()
        if number == 1:
            flow.line(pdf_title, 24, bold=True)
            flow.gap(8)
            flow.para(["Resumen del trimestre con las principales conclusiones del equipo de analisis y las decisiones",
                       "tomadas. La informa-", "cion relevante se detalla en las siguientes secciones."])
            flow.heading("1. Resultados", 18)
            flow.para(["Los resultados fueron positivos en todas las areas y se mantuvo el control de los costes del", "periodo completo."])
            flow.heading("Ventas por region", 14)
            for text in ("• Norte: crecimiento", "• Sur: recuperacion"):
                flow.line(text)
            flow.items.append(("F1", 11, 90, round(flow.y, 1), "• Subitem anidado"))
            flow.y -= 14.3
            flow.gap(10)
            flow.para(["Cierra el apartado un parrafo de transicion."])
        else:
            flow.heading("2. Proximos pasos", 18)
            for text in ("1. Definir el presupuesto", "2. Contratar dos analistas", "3) Revisar los objetivos"):
                flow.line(text)
            flow.gap(10)
            flow.heading("Riesgos", 14)
            flow.para(["Los riesgos principales son la dependencia de un unico proveedor y la rotacion del equipo", "durante el cuarto trimestre."])
        flow.footer(f"Confidencial {run} - pagina {number}")
        pages.append(flow.items)
    status, res = import_file(owner, ws, "tipografico.pdf", make_pdf_layout(pages, title=pdf_title))
    report = next((p for p in pages_of(ws) if p["title"] == pdf_title), None)
    blocks = blocks_of(report["id"])["blocks"] if report else []
    kinds = [(b["type"], re.sub("<[^>]+>", "", b["content"])) for b in blocks if b.get("parent_block_id") is None]
    expected = [("callout", None), ("paragraph", None), ("heading_2", "1. Resultados"), ("paragraph", None),
                ("heading_3", "Ventas por region"), ("bulleted_list", "Norte: crecimiento"), ("bulleted_list", "Sur: recuperacion"),
                ("paragraph", "Cierra el apartado un parrafo de transicion."), ("heading_2", "2. Proximos pasos"),
                ("numbered_list", "Definir el presupuesto"), ("numbered_list", "Contratar dos analistas"),
                ("numbered_list", "Revisar los objetivos"), ("heading_3", "Riesgos"), ("paragraph", None)]
    check("PDF tipográfico: títulos por tamaño/negrita (H2/H3), listas y párrafos; el título de la página no se duplica",
          status == 201 and len(kinds) == len(expected)
          and all(k == e[0] and (e[1] is None or t == e[1]) for (k, t), e in zip(kinds, expected)), (status, kinds))
    joined = " ".join(t for _, t in kinds)
    check("PDF tipográfico: guion de fin de línea deshecho, sin pie de página ni números de página",
          "La información relevante" not in joined and "La informacion relevante se detalla" in joined
          and "Confidencial" not in joined and "pagina 1" not in joined and not re.search(r"(^| )[12]( |$)", joined.replace("1. ", "").replace("2. ", "").replace("3) ", "")),
          joined)
    nested = [b for b in blocks if b["type"] == "bulleted_list" and b["content"].startswith("Subitem")]
    sur = next((b for b in blocks if b["content"] == "Sur: recuperacion"), None)
    check("PDF tipográfico: la viñeta con sangría clara se anida bajo la anterior",
          len(nested) == 1 and sur is not None and nested[0]["parent_block_id"] == sur["id"], nested)
    check("PDF tipográfico: el aviso inicial describe títulos detectados",
          bool(blocks) and blocks[0]["type"] == "callout" and "títulos detectados" in blocks[0]["content"], blocks[:1])

    # Cuatro tamaños: el mayor → H1; solo en negrita (mismo tamaño) y sin información tipográfica
    flow = PdfFlow()
    flow.heading(f"Mayor {run}", 30)
    flow.heading("Segundo", 24)
    flow.heading("Tercero", 18)
    flow.heading("Cuarto", 14.5)
    flow.para(["Texto de cuerpo normal que ocupa una linea completa para fijar el tamano mas frecuente del documento.",
               "Y una segunda linea de cuerpo para reforzar la moda de tamanos del texto."])
    status, res = import_file(owner, ws, "niveles.pdf", make_pdf_layout([flow.items], title=f"Niveles {run}"))
    levels = [b["type"] for b in blocks_of(next(p for p in pages_of(ws) if p["title"] == f"Niveles {run}")["id"])["blocks"]] if status == 201 else []
    check("PDF con 4 tamaños: H1, H2, H3 y el cuarto nivel también H3, texto en párrafo",
          levels == ["callout", "heading_1", "heading_2", "heading_3", "heading_3", "paragraph"], (status, levels))
    flow = PdfFlow()
    flow.line(f"Manual {run}", 11, bold=True)
    flow.gap(8)
    flow.para(["Este manual explica como usar el producto paso a paso para cualquier persona que lo reciba por primera", "vez en su puesto."])
    flow.line("Instalacion", 11, bold=True)
    flow.gap(8)
    flow.para(["Descargue el paquete y ejecute el instalador siguiendo las instrucciones que aparecen en pantalla durante", "todo el proceso."])
    flow.line("Esta es una linea en negrita que acaba en punto, por lo que no es un titulo.", 11, bold=True)
    status, res = import_file(owner, ws, "negrita.pdf", make_pdf_layout([flow.items], title=f"Negrita {run}"))
    kinds = [b["type"] for b in blocks_of(next(p for p in pages_of(ws) if p["title"] == f"Negrita {run}")["id"])["blocks"]] if status == 201 else []
    check("PDF solo con negrita (mismo tamaño): líneas cortas en negrita = título; con punto final = párrafo",
          kinds == ["callout", "heading_1", "paragraph", "heading_1", "paragraph", "paragraph"], (status, kinds))
    plain = PdfFlow()
    plain.line("RESUMEN EJECUTIVO")
    plain.gap(8)
    plain.para(["Un parrafo normal que explica algo de interes para el lector del documento actual en dos lineas", "de texto seguido."])
    status, res = import_file(owner, ws, "sin-fuentes.pdf", make_pdf_layout([plain.items], title=f"Plano {run}"))
    kinds = [b["type"] for b in blocks_of(next(p for p in pages_of(ws) if p["title"] == f"Plano {run}")["id"])["blocks"]] if status == 201 else []
    check("PDF sin variedad tipográfica: respaldo de mayúsculas aisladas = título (comportamiento anterior)",
          kinds == ["callout", "heading_2", "paragraph"], (status, kinds))

    status, res = import_file(owner, ws, "escaneado.pdf", make_pdf([[]]))
    check("PDF sin texto extraíble → 422 con mensaje claro", status == 422 and "texto" in str(res.get("detail", "")), (status, res))
    status, res = import_file(owner, ws, "roto.pdf", b"%PDF-1.4\n%%basura sin objetos\n")
    check("PDF dañado → error sin traza", status in (400, 422) and "Traceback" not in str(res) and "PDF" in str(res.get("detail", "")), (status, res))

    # ZIP «Markdown y CSV» con estructura real
    before = len(pages_of(ws))
    status, res = import_file(owner, ws, f"Export-{run}.zip", notion_markdown_zip(run))
    check("importar ZIP Markdown y CSV", status == 201 and res.get("databases") == 2 and res.get("files") == 1, (status, res))
    sidebar = pages_of(ws)
    by_title = {p["title"]: p for p in sidebar}
    root = by_title.get(f"Raiz {run}")
    sub = by_title.get("Sub página")
    tasks = [p for p in sidebar if p["title"] == "Tareas" and p["kind"] == "database" and p["parent_id"] == (root or {}).get("id")]
    check("ZIP: árbol reconstruido por carpetas (contenedora → raíz → subpágina/base de datos), _all.csv ignorado",
          root is not None and root["parent_id"] == res.get("root_id") and sub is not None and sub["parent_id"] == root["id"]
          and len(tasks) == 1, (root, sub, tasks))
    rblocks = blocks_of(root["id"])["blocks"] if root else []
    kinds = [b["type"] for b in rblocks]
    tres = next((b for b in rblocks if b["content"] == "Tres"), None)
    dos = next((b for b in rblocks if b["content"] == "Dos"), None)
    uno = next((b for b in rblocks if b["content"] == "Uno"), None)
    toggle = next((b for b in rblocks if b["type"] == "toggle"), None)
    check("ZIP: aviso con icono, tareas, alternar con hijos, código con lenguaje, cita y divisor",
          any(b["type"] == "callout" and b["props"].get("icon") == "🚀" for b in rblocks)
          and any(b["type"] == "to_do" and b["props"].get("checked") is True for b in rblocks)
          and toggle is not None and toggle["props"].get("open") is False
          and any(b["parent_block_id"] == toggle["id"] and "Dentro del alternar" in b["content"] for b in rblocks)
          and any(b["type"] == "code" and b["props"].get("language") == "python" for b in rblocks)
          and "quote" in kinds and "divider" in kinds, kinds)
    check("ZIP: lista anidada en 3 niveles con parent_block_id",
          None not in (uno, dos, tres) and dos["parent_block_id"] == uno["id"] and tres["parent_block_id"] == dos["id"], (uno, dos, tres))
    check("ZIP: enlace interno → mención con el UUID nuevo; javascript: descartado",
          sub is not None and any(f'class="mention" data-page-id="{sub["id"]}" href="#/p/{sub["id"]}"' in b["content"] for b in rblocks)
          and not any("javascript" in b["content"] for b in rblocks)
          and any("Nada" in w or "sin destino" in w for w in res.get("warnings", [])), [b["content"] for b in rblocks][:5])
    child_targets = {b["props"].get("page_id") for b in rblocks if b["type"] == "child_page"}
    inline_db = next((p for p in sidebar if p["parent_id"] == (root or {}).get("id") and p["title"].endswith("tabla 1")), None)
    check("ZIP: subpáginas y tabla Markdown como bloques de subpágina (tabla → base de datos en línea)",
          sub is not None and sub["id"] in child_targets and tasks and tasks[0]["id"] in child_targets
          and inline_db is not None and inline_db["kind"] == "database" and inline_db["id"] in child_targets, child_targets)
    sblocks = blocks_of(sub["id"])["blocks"] if sub else []
    image = next((b for b in sblocks if b["type"] == "image"), None)
    status_img, img_bytes, img_headers = owner.call("GET", image["props"]["url"]) if image else (0, b"", {})
    check("ZIP: imagen copiada a uploads y servida como imagen",
          image is not None and image["props"]["url"].startswith("/api/files/") and status_img == 200
          and img_bytes.startswith(b"\x89PNG") and "image/png" in (img_headers.get("Content-Type") or ""), (image, status_img))
    trows = owner.j("GET", f"/api/databases/{tasks[0]['id']}/rows")[1] if tasks else {}
    tdef = {p["name"]: p for p in trows.get("database", {}).get("props_def", [])}
    check("ZIP: tipos inferidos del CSV (select, multi_select, date, checkbox, number, url)",
          {n: p["type"] for n, p in tdef.items()} == {"Nombre": "title", "Estado": "select", "Etiquetas": "multi_select",
                                                      "Fecha": "date", "Hecho": "checkbox", "Horas": "number", "Web": "url"}, tdef)
    disenar = next((r for r in trows.get("rows", []) if r["title"] == "Diseñar"), {})
    opt = lambda name, value: next((o["id"] for o in tdef[name].get("options", []) if o["name"] == value), None)  # noqa: E731
    check("ZIP: filas con propiedades (opciones, fecha, casilla, número)",
          len(trows.get("rows", [])) == 3 and disenar.get("properties", {}).get(tdef["Estado"]["id"]) == opt("Estado", "En curso")
          and sorted(disenar["properties"].get(tdef["Etiquetas"]["id"], [])) == sorted([opt("Etiquetas", "A"), opt("Etiquetas", "B")])
          and disenar["properties"].get(tdef["Fecha"]["id"]) == "2024-01-05" and disenar["properties"].get(tdef["Hecho"]["id"]) is True
          and disenar["properties"].get(tdef["Horas"]["id"]) == 3.5, disenar)
    row_blocks = blocks_of(disenar["id"])["blocks"] if disenar.get("id") else []
    check("ZIP: el .md de la fila pasa a sus bloques y «Clave: valor» no se duplica como texto",
          any("Contenido de la fila" in b["content"] for b in row_blocks) and not any("Estado:" in b["content"] for b in row_blocks), row_blocks)

    # ZIP HTML con base de datos de colección + ZIP anidado «Part-N»
    beta, inv = f"Beta {'5' * 32}", f"Inventario {'6' * 32}"
    html_zip = zip_bytes([
        (f"{beta}.html", notion_html(f"Beta {run}", f'<div class="page-body"><p>Ver <a href="{urllib.parse.quote(beta)}/{urllib.parse.quote(inv)}.html">Inventario</a></p>'
                                     '<ul class="to-do-list"><li><div class="checkbox checkbox-on"></div> <span class="to-do-children-checked">Hecho</span></li></ul></div>')),
        (f"{beta}/{inv}.html", notion_html("Inventario", '<table class="collection-content"><thead><tr><th>Nombre</th><th>Stock</th></tr></thead>'
                                           f'<tbody><tr><td><a href="{urllib.parse.quote("Inventario " + "6" * 32)}/Teclado%20{"7" * 32}.html">Teclado</a></td><td>12</td></tr>'
                                           '<tr><td>Ratón</td><td>3</td></tr></tbody></table>')),
        (f"{beta}/{inv}/Teclado {'7' * 32}.html", notion_html("Teclado", '<div class="page-body"><p>Mecánico</p></div>',
                                                               header_extra='<table class="properties"><tr><th>Stock</th><td>12</td></tr></table>')),
    ])
    nested = zip_bytes([("Export-x-Part-1.zip", html_zip)], zipfile.ZIP_STORED)
    status, res = import_file(owner, ws, "html-parts.zip", nested)
    sidebar = pages_of(ws)
    beta_page = next((p for p in sidebar if p["title"] == f"Beta {run}"), None)
    inv_db = next((p for p in sidebar if p["kind"] == "database" and p["parent_id"] == (beta_page or {}).get("id")), None)
    irows = owner.j("GET", f"/api/databases/{inv_db['id']}/rows")[1] if inv_db else {}
    teclado = next((r for r in irows.get("rows", []) if r["title"] == "Teclado"), {})
    check("ZIP anidado (Part-N) con HTML: tabla de colección → base de datos con filas tipadas",
          status == 201 and inv_db is not None and len(irows.get("rows", [])) == 2
          and any(p["type"] == "number" for p in irows["database"]["props_def"]), (status, res, irows))
    check("HTML: la fila enlazada conserva su contenido; to-do marcado",
          teclado.get("id") and any("Mecánico" in b["content"] for b in blocks_of(teclado["id"])["blocks"])
          and any(b["type"] == "to_do" and b["props"].get("checked") for b in blocks_of(beta_page["id"])["blocks"]), teclado)

    # Seguridad: rechazos sin crear nada
    count = len(pages_of(ws))
    status, res = import_file(owner, ws, "malo.zip", zip_bytes([("../evil.md", "# x"), ("ok.md", "# ok")]))
    check("ZIP con «..» rechazado (400)", status == 400 and ".." in str(res.get("detail", "")), (status, res))
    status, res = import_file(owner, ws, "abs.zip", zip_bytes([("/etc/evil.md", "# x")]))
    check("ZIP con ruta absoluta rechazado (400)", status == 400, (status, res))
    link = zipfile.ZipInfo("enlace.md")
    link.external_attr = (0o120777 << 16)
    status, res = import_file(owner, ws, "symlink.zip", zip_bytes([(link, "/etc/passwd")]))
    check("ZIP con enlace simbólico rechazado (400)", status == 400, (status, res))
    many = zip_bytes([(f"p{i}.md", "") for i in range(5001)], zipfile.ZIP_STORED)
    status, res = import_file(owner, ws, "muchas.zip", many)
    check("ZIP con más de 5000 entradas rechazado", status == 400 and "demasiados" in str(res.get("detail", "")), (status, res))
    bomb = zip_bytes([("bomba.md", b"0" * (30 * 1024 * 1024))])
    status, res = import_file(owner, ws, "bomba.zip", bomb)
    check("ZIP con tasa de compresión sospechosa rechazado", status == 400 and "compresión" in str(res.get("detail", "")), (status, res))
    deep = zip_bytes([("a.zip", zip_bytes([("b.zip", zip_bytes([("c.zip", zip_bytes([("x.md", "# x")]))]))]))])
    status, res = import_file(owner, ws, "profundo.zip", deep)
    check("ZIP anidado más de 3 niveles rechazado", status == 400 and "anidados" in str(res.get("detail", "")), (status, res))
    status, res = import_file(owner, ws, "programa.exe", b"MZ\x90\x00binario")
    status2, res2 = import_file(owner, ws, "datos.txt", b"hola")
    check("archivo no soportado → 415", status == 415 and status2 == 415, (status, res, status2))
    status, res = import_file(owner, ws, "falso.zip", b"esto no es un zip")
    check("ZIP inválido → 400 con mensaje en español", status == 400 and "ZIP" in str(res.get("detail", "")), (status, res))
    check("los rechazos no crean páginas", len(pages_of(ws)) == count, (count, len(pages_of(ws))))
    # Fallo a mitad de la escritura (más de 100 niveles de páginas): rollback completo, sin contenedora.
    chain, folder = [], ""
    for level in range(105):
        name = f"N{level} {format(level, 'x') * 32}"[:36] if level < 16 else f"N{level} {'a' * 32}"
        chain.append((f"{folder}{name}.md", f"# Nivel {level} {run}\n"))
        folder += f"{name}/"
    status, res = import_file(owner, ws, f"anidado-{run}.zip", zip_bytes(chain))
    after = pages_of(ws)
    check("error a mitad de la importación → rollback completo (sin contenedora ni páginas)",
          status == 400 and len(after) == count and not any(p["title"].startswith(f"Nivel 0 {run}") for p in after),
          (status, res, len(after), count))

    parts = urlsplit(BASE)
    conn = http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=10)
    conn.putrequest("POST", f"/api/workspaces/{ws}/import")
    conn.putheader("Content-Length", str(10 * 1024 * 1024 * 1024))
    conn.putheader("Content-Type", "multipart/form-data; boundary=x")
    conn.endheaders()
    big = conn.getresponse()
    check("Content-Length por encima de MAX_IMPORT_MB → 413 sin leer el cuerpo", big.status == 413, big.status)
    conn.close()

    # Permisos
    viewer, stranger = Client(), Client()
    v_email = f"lector{run}@test.com"
    viewer.j("POST", "/api/auth/register", {"name": "Lector", "email": v_email, "password": "secreto123"})
    stranger.j("POST", "/api/auth/register", {"name": "Ajeno", "email": f"ajeno{run}@test.com", "password": "secreto123"})
    owner.j("POST", f"/api/workspaces/{ws}/members", {"email": v_email, "role": "viewer"})
    status, res = import_file(viewer, ws, "nota.md", b"# Lector")
    check("un lector no puede importar (403)", status == 403, (status, res))
    status, res = import_file(stranger, ws, "nota.md", b"# Ajeno")
    check("importar en un espacio ajeno → 404", status == 404, (status, res))
    status, res = import_file(Client(), ws, "nota.md", b"# Anon")
    check("importar sin sesión → 401", status == 401, status)

    # Deshacer: archivar la contenedora oculta todo lo importado
    status, res = import_file(owner, ws, f"Deshacer-{run}.zip", notion_markdown_zip(f"undo{run}"))
    imported_root = res.get("root_id")
    owner.j("POST", f"/api/pages/{imported_root}/archive")
    sidebar = pages_of(ws)
    trash = owner.j("GET", f"/api/workspaces/{ws}/trash")[1]
    check("archivar la contenedora oculta todo lo importado (y solo ella aparece en la papelera)",
          not any(p["title"] in (f"Raiz undo{run}",) or p["id"] == imported_root for p in sidebar)
          and any(t["id"] == imported_root for t in trash) and not any(t["title"] == f"Raiz undo{run}" for t in trash), len(sidebar))


def run_permission_tests(owner, run):
    """Permisos por página: herencia, ampliar/restringir, 404 uniforme, gestión, mover/duplicar,
    búsqueda sin fugas, comentarios, filas de base de datos, WebSocket y reset."""
    status, wsp = owner.j("POST", "/api/workspaces", {"name": f"Permisos {run}"})
    check("permisos: espacio de prueba propio", status == 201, (status, wsp))
    ws = wsp["id"]
    _, me = owner.j("GET", "/api/me")
    owner_id = me["user"]["id"]

    def user(name):
        client = Client()
        email = f"{name.lower()}{run}@perm.test"
        client.j("POST", "/api/auth/register", {"name": name, "email": email, "password": "secreto123"})
        _, info = client.j("GET", "/api/me")
        return client, info["user"]["id"], email

    editor, editor_id, editor_email = user("Edu")
    viewer, viewer_id, viewer_email = user("Vera")
    outsider, outsider_id, _ = user("Oscar")
    owner.j("POST", f"/api/workspaces/{ws}/members", {"email": editor_email, "role": "editor"})
    owner.j("POST", f"/api/workspaces/{ws}/members", {"email": viewer_email, "role": "viewer"})

    def page(title, parent=None, kind="page"):
        status, body = owner.j("POST", f"/api/workspaces/{ws}/pages", {"kind": kind, "title": title, "parent_id": parent})
        return body

    def block(pid, content, client=owner, btype="paragraph", props=None):
        return client.j("POST", f"/api/pages/{pid}/blocks", {"type": btype, "content": content, "props": props or {}})

    def put(pid, uid, level, client=owner):
        return client.j("PUT", f"/api/pages/{pid}/permissions/{uid}", {"level": level})

    def level_of(client, pid):
        status, body = client.j("GET", f"/api/pages/{pid}")
        return body.get("level") if status == 200 else status

    def sidebar(client):
        status, body = client.j("GET", f"/api/workspaces/{ws}/pages")
        return {p["id"]: p for p in body} if status == 200 else {}

    def search(client, term, **params):
        query = urllib.parse.urlencode({"q": term, **params})
        return client.j("GET", f"/api/workspaces/{ws}/search?{query}")

    tag = f"perm{run}"
    root = page(f"Raiz {tag}")
    child = page(f"Hijo {tag}", root["id"])
    grand = page(f"Nieto {tag}", child["id"])
    rb = block(root["id"], f"Contenido raiz zafiro{run}")[1]
    cb = block(child["id"], f"Contenido hijo rubi{run}")[1]
    block(grand["id"], f"Contenido nieto ambar{run}")
    block(root["id"], "", btype="child_page", props={"page_id": child["id"], "title": f"Hijo {tag}"})
    block(root["id"], f'Ver <a class="mention" data-page-id="{child["id"]}" href="#/p/{child["id"]}">📄 Hijo {tag}</a>')

    # --- Sin permisos de página: el rol del espacio manda ---------------------------------------
    status, data = editor.j("GET", f"/api/pages/{root['id']}")
    status2, vdata = viewer.j("GET", f"/api/pages/{root['id']}")
    check("permisos: sin filas, editor → edit y lector → comment (ve y comenta; can_write/can_comment/can_manage)",
          data.get("level") == "edit" and data.get("can_write") is True and data.get("can_manage") is False
          and vdata.get("level") == "comment" and vdata.get("can_write") is False and vdata.get("can_comment") is True,
          (data.get("level"), vdata.get("level")))
    status, odata = owner.j("GET", f"/api/pages/{root['id']}")
    check("permisos: el propietario tiene edit y can_manage", odata.get("level") == "edit" and odata.get("can_manage") is True, odata.get("level"))

    # --- Gestión: solo el propietario ----------------------------------------------------------
    status, body = put(root["id"], viewer_id, "comment", client=editor)
    status2, _ = put(root["id"], editor_id, "edit", client=viewer)
    check("permisos: solo el propietario gestiona permisos (403 a editor y lector)", status == 403 and status2 == 403, (status, status2))
    status, _ = put(root["id"], viewer_id, "edit", client=outsider)
    status2, _ = outsider.j("GET", f"/api/pages/{root['id']}/permissions")
    check("permisos: un no miembro recibe 404 al gestionar o consultar", status == 404 and status2 == 404, (status, status2))
    status, body = put(root["id"], owner_id, "none")
    check("permisos: no se puede restringir al propietario (400)", status == 400, (status, body))
    status, _ = put(root["id"], outsider_id, "view")
    status2, _ = put(root["id"], "no-es-uuid", "view")
    status3, _ = owner.j("PUT", f"/api/pages/{root['id']}/permissions/{viewer_id}", {"level": "admin"})
    check("permisos: destino no miembro → 404, UUID inválido → 404, nivel inválido → 422",
          status == 404 and status2 == 404 and status3 == 422, (status, status2, status3))
    status, perms = editor.j("GET", f"/api/pages/{root['id']}/permissions")
    check("permisos: un miembro ve solo su propio nivel (sin gestionar)",
          status == 200 and perms["can_manage"] is False and [m["user_id"] for m in perms["members"]] == [editor_id], perms)

    # --- Restringir a un editor y herencia ------------------------------------------------------
    status, perms = put(root["id"], editor_id, "view")
    entry = next((m for m in perms.get("members", []) if m["user_id"] == editor_id), {})
    check("permisos: PUT crea el nivel propio y lo devuelve con origen «own»",
          status == 200 and entry.get("level") == "view" and entry.get("source") == "own" and perms.get("restricted") is True, (status, entry))
    status, cperms = owner.j("GET", f"/api/pages/{grand['id']}/permissions")
    gentry = next((m for m in cperms.get("members", []) if m["user_id"] == editor_id), {})
    check("permisos: los descendientes heredan («heredado de» la raíz)",
          gentry.get("level") == "view" and gentry.get("source") == "inherited" and gentry["inherited_from"]["id"] == root["id"], gentry)
    status, _ = editor.j("PATCH", f"/api/blocks/{cb['id']}", {"content": "intento"})
    status2, _ = editor.j("POST", f"/api/workspaces/{ws}/pages", {"kind": "page", "title": "x", "parent_id": child["id"]})
    check("permisos: editor restringido a «Solo ver» no edita ni crea subpáginas en los hijos (403)",
          status == 403 and status2 == 403 and level_of(editor, grand["id"]) == "view", (status, status2))
    status, _ = editor.j("POST", f"/api/pages/{child['id']}/comments", {"body": "hola"})
    check("permisos: con «Solo ver» no se comenta (403)", status == 403, status)

    put(child["id"], editor_id, "edit")
    status, _ = editor.j("PATCH", f"/api/blocks/{cb['id']}", {"content": f"Contenido hijo rubi{run} editado"})
    check("permisos: el permiso propio del hijo gana a la herencia",
          status == 200 and level_of(editor, grand["id"]) == "edit" and level_of(editor, root["id"]) == "view", status)

    # --- Ampliar a un lector ----------------------------------------------------------------------
    put(grand["id"], viewer_id, "edit")
    status, vb = block(grand["id"], "Escrito por Vera", client=viewer)
    status2, vsub = viewer.j("POST", f"/api/workspaces/{ws}/pages", {"kind": "page", "title": f"Sub de Vera {tag}", "parent_id": grand["id"]})
    status3, _ = viewer.j("PATCH", f"/api/blocks/{cb['id']}", {"content": "no"})
    status4, _ = viewer.j("POST", f"/api/workspaces/{ws}/pages", {"kind": "page", "title": "raiz no"})
    check("permisos: ampliar a un lector con «Editar» en una subpágina (y sus descendientes), sin tocar el resto",
          status == 201 and status2 == 201 and level_of(viewer, vsub["id"]) == "edit" and status3 == 403 and status4 == 403,
          (status, status2, status3, status4))

    # --- Sin acceso: 404 uniforme en todas partes ------------------------------------------------
    put(root["id"], editor_id, "none")
    rid = root["id"]
    codes = [
        editor.j("GET", f"/api/pages/{rid}")[0],
        editor.j("GET", f"/api/pages/{rid}/comments")[0],
        editor.call("GET", f"/api/pages/{rid}/export")[0],
        editor.j("POST", f"/api/pages/{rid}/blocks", {"type": "paragraph", "content": "x"})[0],
        editor.j("PATCH", f"/api/blocks/{rb['id']}", {"content": "x"})[0],
        editor.j("POST", f"/api/pages/{rid}/favorite", {"value": True})[0],
        editor.j("POST", f"/api/pages/{rid}/duplicate")[0],
        editor.j("GET", f"/api/pages/{rid}/permissions")[0],
        search(editor, "zafiro", page_id=rid)[0],
    ]
    status, body = editor.j("GET", f"/api/pages/{rid}")
    check("permisos: «Sin acceso» → 404 en página, comentarios, exportar, bloques, favorito, duplicar, permisos y búsqueda acotada",
          all(code == 404 for code in codes) and body.get("detail") == "Página no encontrada", codes)
    side = sidebar(editor)
    check("permisos: la página sin acceso desaparece del listado y su hijo con acceso queda en «Compartido contigo»",
          rid not in side and side.get(child["id"], {}).get("shared") is True and side[child["id"]]["parent_id"] is None, side.get(child["id"]))
    status, cdata = editor.j("GET", f"/api/pages/{child['id']}")
    crumbs = cdata.get("breadcrumbs", [])
    check("permisos: breadcrumbs muestran «…» sin id ni título del antecesor sin acceso y sin parent_id",
          status == 200 and crumbs and crumbs[0]["id"] is None and crumbs[0]["title"] == "…" and cdata["page"]["parent_id"] is None
          and f"Raiz {tag}" not in json.dumps(cdata), crumbs)
    status, found = search(editor, f"zafiro{run}")
    status2, found2 = search(editor, f"Raiz {tag}")
    status3, found3 = search(editor, f"Nieto {tag}")
    path = (found3.get("pages") or [{}])[0].get("path", [])
    check("permisos: búsqueda sin fugas (ni contenido ni título; ruta con «…»)",
          not found.get("content") and all(p["id"] != rid for p in found2.get("pages", []))
          and path and path[0]["title"] == "…" and path[0]["id"] is None and f"Raiz {tag}" not in json.dumps(found3), (found.get("content"), path))
    status, recent = search(editor, "")
    check("permisos: recientes y favoritos no incluyen páginas sin acceso",
          all(p["id"] != rid for p in recent.get("recent", []) + recent.get("favorites", [])), recent.get("recent"))

    # Redacción en la página padre visible: subpágina y mención a una página sin acceso.
    put(child["id"], viewer_id, "none")
    status, vroot = viewer.j("GET", f"/api/pages/{rid}")
    cp = next((b for b in vroot.get("blocks", []) if b["type"] == "child_page"), {})
    mention = next((b for b in vroot.get("blocks", []) if 'class="mention"' in b["content"]), {})
    check("permisos: subpágina y mención a una página sin acceso no revelan su título",
          cp.get("props") == {"restricted": True} and f"Hijo {tag}" not in json.dumps(vroot), (cp, mention.get("content")))
    status, raw, _ = viewer.call("GET", f"/api/pages/{rid}/export")
    check("permisos: la exportación Markdown tampoco revela títulos sin acceso", status == 200 and f"Hijo {tag}" not in raw.decode(), raw[:300])
    status, gpage = viewer.j("GET", f"/api/pages/{grand['id']}")
    gcrumbs = gpage.get("breadcrumbs", [])
    check("permisos: lector con acceso al nieto ve la raíz y «…» en el hijo restringido",
          status == 200 and [c["title"] for c in gcrumbs] == [f"Raiz {tag}", "…"], gcrumbs)
    status, vfound = search(viewer, f"Nieto {tag}")
    vpath = (vfound.get("pages") or [{}])[0].get("path", [])
    check("permisos: ruta de búsqueda con antecesor intermedio oculto («Raíz / …»)",
          [c["title"] for c in vpath] == [f"Raiz {tag}", "…"], vpath)
    owner.j("DELETE", f"/api/pages/{child['id']}/permissions/{viewer_id}")

    # Papelera: solo lo visible.
    hidden = page(f"Oculta {tag}", rid)
    owner.j("POST", f"/api/pages/{hidden['id']}/archive")
    status, etrash = editor.j("GET", f"/api/workspaces/{ws}/trash")
    status2, otrash = owner.j("GET", f"/api/workspaces/{ws}/trash")
    check("permisos: la papelera solo muestra lo que el usuario puede ver",
          all(t["id"] != hidden["id"] for t in etrash) and any(t["id"] == hidden["id"] for t in otrash), etrash)
    status, _ = editor.j("POST", f"/api/pages/{hidden['id']}/restore")
    status2, _ = editor.j("DELETE", f"/api/pages/{hidden['id']}")
    check("permisos: restaurar/eliminar sin acceso → 404", status == 404 and status2 == 404, (status, status2))

    # WebSocket con «Sin acceso».
    sock = MiniWebSocket(f"/ws/pages/{rid}", session_cookie(editor))
    sock.recv(3)
    check("permisos: WebSocket rechazado con «Sin acceso» (4404)", sock.closed_code == 4404, sock.closed_code)
    sock.close()

    # DELETE vuelve a heredar.
    status, body = owner.j("DELETE", f"/api/pages/{child['id']}/permissions/{editor_id}")
    status2, _ = editor.j("GET", f"/api/pages/{child['id']}")
    check("permisos: DELETE quita el nivel propio y vuelve a heredar (aquí: sin acceso → 404)",
          status == 200 and status2 == 404 and child["id"] not in sidebar(editor), (status, status2))

    # --- Reset ----------------------------------------------------------------------------------
    put(rid, viewer_id, "comment")
    status, body = owner.j("POST", f"/api/pages/{rid}/permissions/reset")
    check("permisos: reset quita todas las filas propias de la página",
          status == 200 and body.get("own_permissions") == 0 and level_of(editor, rid) == "edit" and level_of(viewer, rid) == "comment",
          (status, body.get("own_permissions")))
    status, _ = editor.j("POST", f"/api/pages/{rid}/permissions/reset")
    check("permisos: reset solo para el propietario (403)", status == 403, status)

    # --- Comentarios: el lector del espacio comenta; «Solo ver» explícito se lo quita ------------
    status0, _ = viewer.j("POST", f"/api/pages/{rid}/comments", {"body": "lector sin permisos propios"})
    put(rid, viewer_id, "view")
    status, _ = viewer.j("POST", f"/api/pages/{rid}/comments", {"body": "lector"})
    put(rid, viewer_id, "comment")
    status2, vcomment = viewer.j("POST", f"/api/pages/{rid}/comments", {"body": "con comentar"})
    status3, vpage = viewer.j("GET", f"/api/pages/{rid}")
    status4, _ = viewer.j("PATCH", f"/api/blocks/{rb['id']}", {"content": "no"})
    check("permisos: el lector del espacio comenta por defecto (201) y con «Solo ver» explícito no (403)",
          status0 == 201 and status == 403, (status0, status))
    check("permisos: «Comentar» explícito comenta pero no edita bloques",
          status2 == 201 and vpage.get("can_comment") is True and vpage.get("can_write") is False and status4 == 403,
          (status2, status4))
    sock = MiniWebSocket(f"/ws/pages/{rid}", session_cookie(viewer))
    welcome = sock.wait_for(lambda m: m["type"] == "welcome")
    sock.send({"type": "lock", "block_id": rb["id"]})
    res1 = sock.wait_for(lambda m: m["type"] == "lock_result")
    sock.send({"type": "lock", "block_id": "title"})
    res2 = sock.wait_for(lambda m: m["type"] == "lock_result")
    check("permisos: con «Comentar» el socket conecta pero no bloquea bloques ni título",
          welcome and welcome.get("can_write") is False and welcome.get("level") == "comment" and res1 and not res1["ok"] and res2 and not res2["ok"],
          (welcome, res1, res2))
    sock.close()
    put(rid, viewer_id, "none")
    status, _ = viewer.j("DELETE", f"/api/comments/{vcomment['id']}")
    check("permisos: sin acceso no se puede borrar ni el comentario propio (404)", status == 404, status)
    owner.j("POST", f"/api/pages/{rid}/permissions/reset")

    # --- WebSocket: reevaluación en vivo al cambiar permisos ------------------------------------
    live = page(f"Vivo {tag}")
    lb = block(live["id"], "bloque vivo")[1]
    sock = MiniWebSocket(f"/ws/pages/{live['id']}", session_cookie(editor), client_id=f"edu-{run}")
    welcome = sock.wait_for(lambda m: m["type"] == "welcome")
    sock.send({"type": "lock", "block_id": lb["id"]})
    got = sock.wait_for(lambda m: m["type"] == "lock_result")
    put(live["id"], editor_id, "view")
    changed = sock.wait_for(lambda m: m["type"] == "permissions_changed")
    locks = sock.wait_for(lambda m: m["type"] == "locks" and not m["locks"], timeout=3)
    sock.send({"type": "lock", "block_id": lb["id"]})
    denied = sock.wait_for(lambda m: m["type"] == "lock_result")
    check("permisos: al pasar a «Solo ver» el socket recibe permissions_changed, suelta el bloqueo y no puede volver a bloquear",
          welcome and got and got["ok"] and changed and changed.get("level") == "view" and changed.get("can_write") is False
          and locks is not None and denied and denied["ok"] is False, (changed, denied))
    put(live["id"], editor_id, "none")
    gone = sock.wait_for(lambda m: m["type"] == "permissions_changed")
    sock.recv(3)
    check("permisos: al quitar el acceso el socket se cierra con 4404", gone and gone.get("level") == "none" and sock.closed_code == 4404,
          (gone, sock.closed_code))
    sock.close()
    # Los sockets de otras páginas del espacio reciben el aviso para recargar la barra lateral.
    other = page(f"Otra {tag}")
    sock = MiniWebSocket(f"/ws/pages/{other['id']}", session_cookie(editor))
    sock.wait_for(lambda m: m["type"] == "welcome")
    owner.j("DELETE", f"/api/pages/{live['id']}/permissions/{editor_id}")
    note = sock.wait_for(lambda m: m["type"] == "permissions_changed")
    check("permisos: el resto de sockets del usuario reciben permissions_changed (page_affected=false)",
          note and note.get("page_affected") is False, note)
    sock.close()

    # --- Filas de base de datos heredan de la base ---------------------------------------------
    db = page(f"Base {tag}", kind="database")
    status, row = owner.j("POST", f"/api/databases/{db['id']}/rows", {"title": "Fila 1"})
    put(db["id"], editor_id, "view")
    status1, _ = editor.j("PATCH", f"/api/rows/{row['id']}", {"title": "cambio"})
    status2, _ = editor.j("POST", f"/api/databases/{db['id']}/rows", {"title": "nueva"})
    status3, _ = editor.j("PATCH", f"/api/databases/{db['id']}", {"views": []})
    check("permisos: filas heredan de su base («Solo ver» → no se editan filas, ni se crean, ni la definición)",
          level_of(editor, row["id"]) == "view" and (status1, status2, status3) == (403, 403, 403), (status1, status2, status3))
    put(db["id"], editor_id, "none")
    status1, _ = editor.j("GET", f"/api/pages/{row['id']}")
    status2, _ = editor.j("GET", f"/api/databases/{db['id']}/rows")
    check("permisos: base sin acceso → sus filas y su listado dan 404", status1 == 404 and status2 == 404, (status1, status2))
    status, _ = put(row["id"], editor_id, "edit")
    check("permisos: no se asignan permisos propios a una fila (400)", status == 400, status)

    # --- Mover sin saltarse permisos -----------------------------------------------------------
    zone = page(f"Zona {tag}")
    loose = page(f"Suelta {tag}")
    put(zone["id"], viewer_id, "none")
    status, _ = editor.j("PATCH", f"/api/pages/{loose['id']}", {"parent_id": zone["id"]})
    check("permisos: mover a una zona restringida está permitido (reduce acceso) y hereda del nuevo padre",
          status == 200 and level_of(viewer, loose["id"]) == 404, status)
    status, body = editor.j("PATCH", f"/api/pages/{loose['id']}", {"parent_id": None})
    check("permisos: mover fuera ampliaría el acceso de otros → 403 para un editor", status == 403 and level_of(viewer, loose["id"]) == 404, (status, body))
    status, _ = owner.j("PATCH", f"/api/pages/{loose['id']}", {"parent_id": None})
    check("permisos: el propietario sí puede moverla", status == 200 and level_of(viewer, loose["id"]) == "comment", status)
    ro = page(f"SoloVer {tag}")
    put(ro["id"], editor_id, "view")
    status1, _ = editor.j("PATCH", f"/api/pages/{loose['id']}", {"parent_id": ro["id"]})
    status2, _ = editor.j("PATCH", f"/api/pages/{ro['id']}", {"parent_id": zone["id"]})
    status3, _ = viewer.j("PATCH", f"/api/pages/{loose['id']}", {"parent_id": None})
    check("permisos: mover exige editar origen y destino (403/403) y el lector no mueve",
          status1 == 403 and status2 == 403 and status3 == 403, (status1, status2, status3))
    put(zone["id"], editor_id, "none")
    status, _ = editor.j("PATCH", f"/api/pages/{loose['id']}", {"parent_id": zone["id"]})
    check("permisos: mover a una página sin acceso → 404", status == 404, status)

    # --- Duplicar sin saltarse permisos ---------------------------------------------------------
    secret = page(f"Secreta {tag}")
    block(secret["id"], f"dato secreto onix{run}")
    put(secret["id"], viewer_id, "none")
    status, copy = editor.j("POST", f"/api/pages/{secret['id']}/duplicate")
    status2, _ = viewer.j("GET", f"/api/pages/{copy.get('id')}")
    _, cperms = owner.j("GET", f"/api/pages/{copy.get('id')}/permissions")
    eperm = next((m for m in cperms.get("members", []) if m["user_id"] == editor_id), {})
    check("permisos: duplicar conserva las restricciones (la copia no es más visible) y no copia ampliaciones",
          status == 201 and status2 == 404 and eperm.get("source") == "workspace", (status, status2, eperm))
    status, vfound = search(viewer, f"onix{run}")
    check("permisos: la copia no permite extraer contenido por búsqueda", not vfound.get("content"), vfound.get("content"))
    put(secret["id"], editor_id, "view")
    status, _ = editor.j("POST", f"/api/pages/{secret['id']}/duplicate")
    status2, _ = viewer.j("POST", f"/api/pages/{root['id']}/duplicate")
    check("permisos: duplicar exige ver el origen y editar el destino (lector en raíz → 403)",
          status == 201 and status2 == 403, (status, status2))

    # --- Archivar con subpáginas sin edición ------------------------------------------------------
    parent = page(f"Padre {tag}")
    locked = page(f"Bloqueada {tag}", parent["id"])
    put(locked["id"], editor_id, "view")
    status, body = editor.j("POST", f"/api/pages/{parent['id']}/archive")
    status2, _ = owner.j("POST", f"/api/pages/{parent['id']}/archive")
    check("permisos: archivar exige edición en todo el subárbol (403); el propietario sí puede",
          status == 403 and status2 == 200, (status, body, status2))

    # --- Quitar del espacio borra sus permisos de página ----------------------------------------
    owner.j("DELETE", f"/api/workspaces/{ws}/members/{viewer_id}")
    owner.j("POST", f"/api/workspaces/{ws}/members", {"email": viewer_email, "role": "viewer"})
    check("permisos: al quitar y volver a añadir a un miembro no reaparecen sus permisos antiguos",
          level_of(viewer, zone["id"]) == "comment", level_of(viewer, zone["id"]))


def run_permission_audit_tests(owner, run):
    """Correcciones de la auditoría: papelera sin escritura, redacción por receptor en el WebSocket,
    búsqueda (índice y heading_path) sin títulos ocultos y recheck al aceptar una invitación."""
    status, wsp = owner.j("POST", "/api/workspaces", {"name": f"Auditoría {run}"})
    ws = wsp["id"]
    _, me = owner.j("GET", "/api/me")

    def user(name, role):
        client = Client()
        email = f"{name.lower()}{run}@audit.test"
        client.j("POST", "/api/auth/register", {"name": name, "email": email, "password": "secreto123"})
        _, info = client.j("GET", "/api/me")
        if role:
            owner.j("POST", f"/api/workspaces/{ws}/members", {"email": email, "role": role})
        return client, info["user"]["id"], email

    editor, editor_id, _ = user("Edgar", "editor")
    viewer, viewer_id, _ = user("Vilma", "viewer")

    def page(title, parent=None, kind="page"):
        return owner.j("POST", f"/api/workspaces/{ws}/pages", {"kind": kind, "title": title, "parent_id": parent})[1]

    def put(pid, uid, level):
        return owner.j("PUT", f"/api/pages/{pid}/permissions/{uid}", {"level": level})[0]

    tag = f"aud{run}"
    # --- 1. Papelera: ninguna escritura ---------------------------------------------------------
    trashp = page(f"Papelera {tag}")
    tchild = page(f"Hija archivada {tag}", trashp["id"])
    tblock = owner.j("POST", f"/api/pages/{trashp['id']}/blocks", {"type": "paragraph", "content": "antes"})[1]
    tdb = page(f"Base archivada {tag}", trashp["id"], kind="database")
    trow = owner.j("POST", f"/api/databases/{tdb['id']}/rows", {"title": "fila"})[1]
    other = page(f"Otra {tag}")
    owner.j("POST", f"/api/pages/{trashp['id']}/archive")
    status, data = owner.j("GET", f"/api/pages/{trashp['id']}")
    status_c, cdata = owner.j("GET", f"/api/pages/{tchild['id']}")
    check("papelera: GET responde en solo lectura (can_write/can_comment/can_manage False, can_restore True)",
          status == 200 and data["can_write"] is False and data["can_comment"] is False and data["can_manage"] is False
          and data.get("can_restore") is True and cdata["can_write"] is False, data)
    codes = {
        "crear bloque": owner.j("POST", f"/api/pages/{trashp['id']}/blocks", {"type": "paragraph", "content": "x"})[0],
        "editar bloque": owner.j("PATCH", f"/api/blocks/{tblock['id']}", {"content": "x"})[0],
        "mover bloque": owner.j("POST", f"/api/blocks/{tblock['id']}/move", {"parent_block_id": None, "after_id": None})[0],
        "borrar bloque": owner.j("DELETE", f"/api/blocks/{tblock['id']}")[0],
        "comentar": owner.j("POST", f"/api/pages/{trashp['id']}/comments", {"body": "x"})[0],
        "título": owner.j("PATCH", f"/api/pages/{trashp['id']}", {"title": "x"})[0],
        "subpágina": owner.j("POST", f"/api/workspaces/{ws}/pages", {"kind": "page", "title": "x", "parent_id": trashp["id"]})[0],
        "mover a destino archivado": owner.j("PATCH", f"/api/pages/{other['id']}", {"parent_id": trashp["id"]})[0],
        "crear fila": owner.j("POST", f"/api/databases/{tdb['id']}/rows", {"title": "x"})[0],
        "editar fila": owner.j("PATCH", f"/api/rows/{trow['id']}", {"title": "x"})[0],
        "definición": owner.j("PATCH", f"/api/databases/{tdb['id']}", {"views": []})[0],
        "permisos": owner.j("PUT", f"/api/pages/{trashp['id']}/permissions/{editor_id}", {"level": "view"})[0],
        "duplicar": owner.j("POST", f"/api/pages/{trashp['id']}/duplicate")[0],
        "hija: bloque": owner.j("POST", f"/api/pages/{tchild['id']}/blocks", {"type": "paragraph", "content": "x"})[0],
    }
    status, body = owner.j("POST", f"/api/pages/{trashp['id']}/blocks", {"type": "paragraph", "content": "x"})
    check("papelera: toda escritura en la página archivada o sus hijas → 409 «en la papelera»",
          all(code == 409 for code in codes.values()) and "papelera" in body.get("detail", ""), codes)
    sock = MiniWebSocket(f"/ws/pages/{trashp['id']}", session_cookie(owner))
    welcome = sock.wait_for(lambda m: m["type"] == "welcome")
    sock.send({"type": "lock", "block_id": tblock["id"]})
    res = sock.wait_for(lambda m: m["type"] == "lock_result")
    sock.close()
    check("papelera: el socket conecta en solo lectura y no bloquea", welcome and welcome["can_write"] is False and res and not res["ok"], (welcome, res))
    status, _ = owner.j("POST", f"/api/pages/{trashp['id']}/restore")
    status2, data = owner.j("GET", f"/api/pages/{trashp['id']}")
    status3, _ = owner.j("PATCH", f"/api/blocks/{tblock['id']}", {"content": "después"})
    check("papelera: restaurar sigue funcionando y devuelve la escritura", status == 200 and data["can_write"] is True and status3 == 200,
          (status, status3))
    gone = page(f"Para borrar {tag}")
    owner.j("POST", f"/api/pages/{gone['id']}/archive")
    status, _ = owner.j("DELETE", f"/api/pages/{gone['id']}")
    check("papelera: eliminar definitivamente sigue funcionando", status == 200, status)

    # --- 2. WebSocket: redacción por receptor ---------------------------------------------------
    room = page(f"Sala {tag}")
    secret = page(f"Secreto Titulado {tag}", room["id"])
    put(secret["id"], editor_id, "none")
    ed_ws = MiniWebSocket(f"/ws/pages/{room['id']}", session_cookie(editor))
    ow_ws = MiniWebSocket(f"/ws/pages/{room['id']}", session_cookie(owner))
    ed_ws.wait_for(lambda m: m["type"] == "welcome")
    ow_ws.wait_for(lambda m: m["type"] == "welcome")
    mention = f'Ver <a class="mention" data-page-id="{secret["id"]}" href="#/p/{secret["id"]}">📄 Secreto Titulado {tag}</a>'
    status, mblock = owner.j("POST", f"/api/pages/{room['id']}/blocks", {"type": "to_do", "content": mention, "props": {"checked": False}})
    got_e = ed_ws.wait_for(lambda m: m["type"] == "block_upsert" and m["block"]["id"] == mblock["id"])
    got_o = ow_ws.wait_for(lambda m: m["type"] == "block_upsert" and m["block"]["id"] == mblock["id"])
    check("WS: la mención a una página sin acceso llega redactada a ese receptor y completa al que tiene acceso",
          got_e and f"Secreto Titulado {tag}" not in json.dumps(got_e) and got_o and f"Secreto Titulado {tag}" in json.dumps(got_o),
          (got_e, got_o))
    status, cblock = owner.j("POST", f"/api/pages/{room['id']}/blocks",
                             {"type": "child_page", "props": {"page_id": secret["id"], "title": f"Secreto Titulado {tag}"}})
    got_e = ed_ws.wait_for(lambda m: m["type"] == "block_upsert" and m["block"]["id"] == cblock["id"])
    got_o = ow_ws.wait_for(lambda m: m["type"] == "block_upsert" and m["block"]["id"] == cblock["id"])
    check("WS: el bloque de subpágina oculta no revela título ni id al receptor sin acceso",
          got_e and got_e["block"]["props"] == {"restricted": True} and secret["id"] not in json.dumps(got_e)
          and got_o and got_o["block"]["props"].get("page_id") == secret["id"], (got_e, got_o))
    status, resp = editor.j("PATCH", f"/api/blocks/{mblock['id']}", {"props": {"checked": True}})
    check("REST: la respuesta al editar un bloque con mención oculta también va redactada",
          status == 200 and f"Secreto Titulado {tag}" not in json.dumps(resp), resp)
    ow_ws.send({"type": "lock", "block_id": mblock["id"]})
    ow_ws.wait_for(lambda m: m["type"] == "lock_result")
    ed_ws.send({"type": "lock", "block_id": mblock["id"]})
    denied = ed_ws.wait_for(lambda m: m["type"] == "lock_result")
    check("WS: lock_result con el estado del bloque va redactado", denied and not denied["ok"] and denied.get("block")
          and f"Secreto Titulado {tag}" not in json.dumps(denied), denied)
    ow_ws.send({"type": "unlock", "block_id": mblock["id"]})
    status, body = owner.j("DELETE", f"/api/blocks/{cblock['id']}")
    del_e = ed_ws.wait_for(lambda m: m["type"] == "block_delete" and m["block_id"] == cblock["id"])
    del_o = ow_ws.wait_for(lambda m: m["type"] == "block_delete" and m["block_id"] == cblock["id"])
    check("WS: block_delete no revela ids de subpáginas archivadas ocultas",
          del_e and del_e["archived_pages"] == [] and del_o and del_o["archived_pages"] == [secret["id"]], (del_e, del_o))
    ed_ws.close()
    ow_ws.close()
    owner.j("POST", f"/api/pages/{secret['id']}/restore")
    hidden_parent = page(f"Padre oculto {tag}")
    shown = page(f"Visible {tag}", hidden_parent["id"])
    put(hidden_parent["id"], editor_id, "none")
    put(shown["id"], editor_id, "edit")
    ed_ws = MiniWebSocket(f"/ws/pages/{shown['id']}", session_cookie(editor))
    ow_ws = MiniWebSocket(f"/ws/pages/{shown['id']}", session_cookie(owner))
    ed_ws.wait_for(lambda m: m["type"] == "welcome")
    ow_ws.wait_for(lambda m: m["type"] == "welcome")
    owner.j("PATCH", f"/api/pages/{shown['id']}", {"title": f"Visible renombrada {tag}"})
    up_e = ed_ws.wait_for(lambda m: m["type"] == "page_update")
    up_o = ow_ws.wait_for(lambda m: m["type"] == "page_update")
    check("WS: page_update no revela el id del padre oculto", up_e and up_e["page"]["parent_id"] is None
          and hidden_parent["id"] not in json.dumps(up_e) and up_o and up_o["page"]["parent_id"] == hidden_parent["id"], (up_e, up_o))
    status, resp = editor.j("PATCH", f"/api/pages/{shown['id']}", {"title": f"Visible por Edgar {tag}"})
    check("REST: la respuesta al editar la página no revela el padre oculto", status == 200 and resp["parent_id"] is None, resp)
    ed_ws.close()
    ow_ws.close()

    # --- 3. Búsqueda: índice de página y heading_path sin títulos ocultos ------------------------
    hmention = f'Ver <a class="mention" data-page-id="{secret["id"]}" href="#/p/{secret["id"]}">📄 Secreto Titulado {tag}</a>'
    head = owner.j("POST", f"/api/pages/{room['id']}/blocks", {"type": "heading_2", "content": f"Título {hmention}"})[1]
    owner.j("POST", f"/api/pages/{room['id']}/blocks", {"type": "paragraph", "content": f"cuerpo jade{run}", "after_id": head["id"]})
    query = urllib.parse.urlencode({"q": "", "page_id": room["id"]})
    status, outline = editor.j("GET", f"/api/workspaces/{ws}/search?{query}")
    status2, found = editor.j("GET", f"/api/workspaces/{ws}/search?q=jade{run}")
    status3, oowner = owner.j("GET", f"/api/workspaces/{ws}/search?q=jade{run}")
    check("búsqueda: el índice (outline) no expone títulos de páginas sin acceso",
          status == 200 and outline["mode"] == "outline" and outline["sections"] and f"Secreto Titulado {tag}" not in json.dumps(outline), outline)
    check("búsqueda: heading_path redactado para quien no tiene acceso (y completo para el propietario)",
          found.get("content") and found["content"][0]["heading_path"] and f"Secreto Titulado {tag}" not in json.dumps(found)
          and f"Secreto Titulado {tag}" in json.dumps(oowner), found.get("content"))

    # --- 4/5. Invitación que asciende: recheck inmediato del socket -----------------------------
    v_ws = MiniWebSocket(f"/ws/pages/{room['id']}", session_cookie(viewer))
    vw = v_ws.wait_for(lambda m: m["type"] == "welcome")
    status, link = owner.j("POST", f"/api/workspaces/{ws}/invite-link", {"role": "editor"})
    status, accepted = viewer.j("POST", f"/api/invites/{link['token']}/accept")
    changed = v_ws.wait_for(lambda m: m["type"] == "permissions_changed")
    v_ws.close()
    check("invitación: el lector (nivel base comment) asciende y su socket recibe permissions_changed con edit al momento",
          vw and vw.get("level") == "comment" and accepted["workspace"]["role"] == "editor"
          and changed and changed.get("level") == "edit" and changed.get("can_write") is True, (vw, changed))


def run_route_tests(pid: str, title: str):
    """Rutas limpias del SPA: /p/<slug>-<uuid32> y /papelera sirven index.html sin caché; /api, /static y /ws no."""
    anon = Client()
    hexid = pid.replace("-", "")

    def spa(path):
        status, raw, headers = anon.call("GET", path)
        return (status == 200 and "text/html" in (headers.get("Content-Type") or "")
                and "no-store" in (headers.get("Cache-Control") or "") and b'id="root"' in raw), (status, dict(headers or {}))

    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    for path in (f"/p/{slug}-{hexid}", f"/p/titulo-viejo-{hexid}", f"/p/{hexid}", f"/p/{uuid.uuid4().hex}", "/p/algo", "/papelera", "/"):
        ok, detail = spa(path)
        check(f"ruta SPA {path[:40]} → index.html (text/html, no-store)", ok, detail)
    status, raw, headers = anon.call("GET", "/")
    html = raw.decode("utf-8", "replace")
    check("index.html solo usa rutas absolutas /static/ (cargan desde /p/…)",
          not re.search(r'(?:src|href)="(?!/|https?:)', html) and '/static/js/app.js' in html, html[:300])
    status, raw, headers = anon.call("GET", "/api/inexistente")
    check("/api/inexistente sigue respondiendo 404 JSON",
          status == 404 and "application/json" in (headers.get("Content-Type") or ""), (status, raw[:80]))
    status, raw, headers = anon.call("GET", "/api/p/algo")
    check("/api/p/… no lo captura el SPA", status in (401, 404) and b'id="root"' not in raw, status)
    status, raw, headers = anon.call("GET", "/static/js/router.js")
    check("/static/js/router.js se sirve como JavaScript",
          status == 200 and "javascript" in (headers.get("Content-Type") or "") and b"export function pagePath" in raw, status)
    status, raw, headers = anon.call("GET", "/static/js/no-existe.js")
    check("/static/… inexistente sigue 404 (no index.html)", status == 404 and b'id="root"' not in raw, status)
    status, raw, headers = anon.call("GET", f"/ws/pages/{pid}")
    check("/ws/… no lo captura el SPA", b'id="root"' not in raw, status)
    status, _ = anon.j("GET", f"/api/pages/{pid}")
    check("la ruta limpia no da acceso: /api/pages sin sesión → 401", status == 401, status)


def main() -> int:
    run = uuid.uuid4().hex[:8]
    ana_email = f"ana{run}@test.com"
    luis_email = f"luis{run}@test.com"
    owner = Client()

    # --- Autenticación -------------------------------------------------------
    status, body = owner.j("POST", "/api/auth/register", {"name": "Ana", "email": ana_email, "password": "secreto123"})
    check("registro de usuario", status == 201, (status, body))

    status, body = Client().j("GET", "/api/me")
    check("API protegida sin sesión responde 401", status == 401, status)

    status, _ = Client().j("POST", "/api/auth/login", {"email": ana_email, "password": "mal-password"})
    check("login con contraseña incorrecta responde 401", status == 401, status)

    status, body = owner.j("GET", "/api/me")
    check("/api/me devuelve usuario y espacios", status == 200 and body["workspaces"], (status, body))
    ws = body["workspaces"][0]["id"]
    check("el primer espacio se crea con rol owner", body["workspaces"][0]["role"] == "owner")

    # --- Páginas y bloques ----------------------------------------------------
    status, page = owner.j("POST", f"/api/workspaces/{ws}/pages", {"kind": "page", "title": f"Proyecto {run}"})
    check("crear página", status == 201, (status, page))
    pid = page["id"]
    run_route_tests(pid, f"Proyecto {run}")

    status, p1 = owner.j("POST", f"/api/pages/{pid}/blocks", {"type": "paragraph", "content": "Hola <b>mundo</b>", "after_id": None})
    check("crear bloque párrafo", status == 201, (status, p1))
    status, h1 = owner.j("POST", f"/api/pages/{pid}/blocks", {"type": "heading_1", "content": "Título", "after_id": p1["id"]})
    status, t1 = owner.j("POST", f"/api/pages/{pid}/blocks", {"type": "to_do", "content": "Tarea", "props": {"checked": False}, "after_id": h1["id"]})
    check("crear título y tarea en orden", status == 201 and t1["position"] > h1["position"])

    xss = '<img src=x onerror=alert(1)><b onclick="x">ok</b><script>alert(1)</script><a href="javascript:alert(1)">mal</a>'
    status, updated = owner.j("PATCH", f"/api/blocks/{p1['id']}", {"content": xss})
    stored = updated.get("content", "") if isinstance(updated, dict) else ""
    check("sanitizador elimina onerror, script y javascript:", "onerror" not in stored and "<script" not in stored and "javascript:" not in stored, stored)
    check("sanitizador conserva el formato permitido", "<b>ok</b>" in stored, stored)

    status, moved = owner.j("POST", f"/api/blocks/{t1['id']}/move", {"parent_block_id": h1["id"], "after_id": None})
    check("indentar bloque dentro de otro", status == 200 and moved["parent_block_id"] == h1["id"], (status, moved))

    status, body = owner.j("POST", f"/api/blocks/{h1['id']}/move", {"parent_block_id": t1["id"], "after_id": None})
    check("no se puede mover un bloque dentro de sí mismo", status == 400, (status, body))

    status, bad = owner.j("POST", f"/api/pages/{pid}/blocks", {"type": "bookmark", "props": {"url": "javascript:alert(1)"}})
    check("URL javascript: rechazada en marcadores", status == 422, (status, bad))

    status, data = owner.j("GET", f"/api/pages/{pid}")
    check("obtener página con sus bloques", status == 200 and len(data["blocks"]) == 3, (status, len(data.get("blocks", []))))
    check("breadcrumbs y permisos de escritura", data.get("can_write") is True and data["breadcrumbs"] == [])

    status, raw, _ = owner.call("GET", f"/api/pages/{pid}/export")
    markdown = raw.decode("utf-8")
    check("exportar a Markdown", status == 200 and f"# Proyecto {run}" in markdown and "- [ ] Tarea" in markdown, (status, markdown))

    # Alternar con hijos: crear, anidar, mover dentro y exportar (en una página aparte).
    status, tpage = owner.j("POST", f"/api/workspaces/{ws}/pages", {"kind": "page", "title": f"Alternar {run}"})
    tid = tpage["id"]
    status, tg = owner.j("POST", f"/api/pages/{tid}/blocks", {"type": "toggle", "content": "Sección", "props": {"open": True}})
    check("crear alternar abierto", status == 201 and tg["props"].get("open") is True, (status, tg))
    status, c1 = owner.j("POST", f"/api/pages/{tid}/blocks", {"type": "paragraph", "content": "Hijo uno", "parent_block_id": tg["id"], "after_id": None})
    status2, c2 = owner.j("POST", f"/api/pages/{tid}/blocks", {"type": "toggle", "content": "Anidado", "props": {"open": True}, "parent_block_id": tg["id"], "after_id": c1["id"]})
    status3, c3 = owner.j("POST", f"/api/pages/{tid}/blocks", {"type": "bulleted_list", "content": "Nieto", "parent_block_id": c2["id"], "after_id": None})
    check(
        "crear hijos y alternar anidado con parent_block_id",
        (status, status2, status3) == (201, 201, 201) and c1["parent_block_id"] == tg["id"] and c3["parent_block_id"] == c2["id"],
        (status, status2, status3),
    )
    status, outside = owner.j("POST", f"/api/pages/{tid}/blocks", {"type": "paragraph", "content": "Fuera", "after_id": tg["id"]})
    status, moved = owner.j("POST", f"/api/blocks/{outside['id']}/move", {"parent_block_id": tg["id"], "after_id": c2["id"]})
    check("mover un bloque dentro de un alternar como último hijo", status == 200 and moved["parent_block_id"] == tg["id"] and moved["position"] > c2["position"], (status, moved))
    status, closed = owner.j("PATCH", f"/api/blocks/{tg['id']}", {"props": {"open": False}})
    check("abrir/cerrar alternar se guarda en props", status == 200 and closed["props"].get("open") is False, (status, closed))
    status, raw, _ = owner.call("GET", f"/api/pages/{tid}/export")
    md = raw.decode("utf-8")
    check(
        "la exportación incluye los hijos del alternar (anidados)",
        "- ▸ Sección" in md and "    Hijo uno" in md and "    - ▸ Anidado" in md and "        - Nieto" in md and "    Fuera" in md,
        md,
    )

    status, copy = owner.j("POST", f"/api/pages/{pid}/duplicate")
    check("duplicar página", status == 201 and copy["title"].endswith("(copia)"), (status, copy))
    status, copy_data = owner.j("GET", f"/api/pages/{copy['id']}")
    check("el duplicado conserva los bloques", status == 200 and len(copy_data["blocks"]) == 3)

    status, child = owner.j("POST", f"/api/workspaces/{ws}/pages", {"kind": "page", "parent_id": pid, "title": "Hija"})
    check("crear subpágina", status == 201, (status, child))
    status, body = owner.j("PATCH", f"/api/pages/{pid}", {"parent_id": child["id"]})
    check("no se puede mover una página dentro de su descendiente", status == 400, (status, body))
    status, body = owner.j("PATCH", f"/api/pages/{child['id']}", {"parent_id": None, "icon": "🚀", "cover": "cover-blue"})
    check("mover subpágina al nivel superior y cambiar icono/portada", status == 200 and body["parent_id"] is None and body["cover"] == "cover-blue", (status, body))

    status, body = owner.j("POST", f"/api/pages/{pid}/favorite", {"value": True})
    check("marcar como favorito", status == 200 and body["is_favorite"] is True)

    # --- Papelera ------------------------------------------------------------
    status, _ = owner.j("POST", f"/api/pages/{copy['id']}/archive")
    status_t, trash = owner.j("GET", f"/api/workspaces/{ws}/trash")
    check("archivar página la envía a la papelera", status == 200 and any(t["id"] == copy["id"] for t in trash))
    status, _ = owner.j("POST", f"/api/pages/{copy['id']}/restore")
    status_t, trash = owner.j("GET", f"/api/workspaces/{ws}/trash")
    check("restaurar desde la papelera", status == 200 and not any(t["id"] == copy["id"] for t in trash))
    owner.j("POST", f"/api/pages/{copy['id']}/archive")
    status, _ = owner.j("DELETE", f"/api/pages/{copy['id']}")
    status_g, _ = owner.j("GET", f"/api/pages/{copy['id']}")
    check("eliminar definitivamente desde la papelera", status == 200 and status_g == 404)

    # --- Búsqueda y comentarios ---------------------------------------------
    def search_ws(client, workspace, term, **params):
        query = urllib.parse.urlencode({"q": term, **params})
        status, body = client.j("GET", f"/api/workspaces/{workspace}/search?{query}")
        if not isinstance(body, dict):
            body = {}
        for key in ("pages", "sections", "content", "recent", "favorites"):
            body.setdefault(key, [])
        body.setdefault("totals", {})
        body.setdefault("has_more", {})
        body.setdefault("query", {})
        return status, body

    def seg_text(parts):
        return "".join(p["text"] for p in parts or [])

    def seg_hits(parts):
        return [p["text"] for p in parts or [] if p.get("hit")]

    status, results_search = search_ws(owner, ws, run)
    check("buscar páginas por título (contrato v2)",
          status == 200 and results_search.get("version") == 2 and any(r["id"] == pid for r in results_search["pages"]),
          (status, results_search))

    # --- Búsqueda en el contenido de los bloques -----------------------------
    tk = f"quimera{run}"
    owner_blocks = lambda page_id, kind, content, props=None, parent=None, after=None: owner.j(  # noqa: E731
        "POST", f"/api/pages/{page_id}/blocks",
        {"type": kind, "content": content, "props": props or {}, "parent_block_id": parent, "after_id": after})
    st, page_title_hit = owner.j("POST", f"/api/workspaces/{ws}/pages", {"kind": "page", "title": f"Mapa {tk} del título"})
    st, page_body = owner.j("POST", f"/api/workspaces/{ws}/pages", {"kind": "page", "title": f"Cuaderno {run}", "icon": "📓"})
    long_text = ("Texto de relleno para comprobar el recorte del fragmento alrededor de la coincidencia. " * 3
                 + f"Aquí está el CAFÉ de {tk} bien servido y caliente. " + "Más texto posterior sin interés alguno para la prueba. " * 3)
    st, long_block = owner_blocks(page_body["id"], "paragraph", f"<b>{long_text}</b>")
    owner_blocks(page_body["id"], "paragraph", f"Tom &amp; Jerry {tk}")
    owner_blocks(page_body["id"], "quote", f"Cita con ÁRBOL {tk}")
    owner_blocks(page_body["id"], "code", f"if a < b: print('{tk}code')")
    for kind, text in (("to_do", "tarea"), ("callout", "aviso")):
        owner_blocks(page_body["id"], kind, f"{text} {tk}")
    st, link_page = owner.j("POST", f"/api/workspaces/{ws}/pages", {"kind": "page", "title": f"Solo enlace {run}"})
    owner_blocks(link_page["id"], "paragraph", '<a href="https://ejemplo.com/zzhref-' + run + '">enlace visible</a> <b>negrita</b>')

    def find(term, **params):
        return search_ws(owner, ws, term, **params)

    def content_of(found, page_id):
        return [c for c in found["content"] if c["page_id"] == page_id]

    status, found = find(tk)
    page_ids = [r["id"] for r in found["pages"]]
    check("búsqueda: el título coincidente va en «pages» y el cuerpo en «content»",
          status == 200 and page_ids == [page_title_hit["id"]] and content_of(found, page_body["id"]), (status, page_ids))
    title_hit = found["pages"][0] if found["pages"] else {}
    check("búsqueda: resultado de página con id, kind, icon, parent_id, path, updated_at, is_favorite y title_segments",
          {"id", "kind", "title", "icon", "parent_id", "parent_title", "path", "updated_at", "is_favorite", "fuzzy", "match"} <= set(title_hit)
          and seg_text(title_hit.get("title_segments")) == title_hit.get("title") and seg_hits(title_hit.get("title_segments")) == [tk],
          title_hit)
    body_hits = content_of(found, page_body["id"])
    check("búsqueda: «content» trae block_id, página (título, icono, ruta) y fragmento con segmentos",
          len(body_hits) == 6 and all({"block_id", "page_title", "page_icon", "path", "snippet", "heading_path", "block_type"} <= set(c) for c in body_hits)
          and body_hits[0]["page_icon"] == "📓" and all(seg_hits(c["snippet"]["segments"]) for c in body_hits), body_hits[:1])
    check("búsqueda: totales por categoría", found["totals"].get("pages") == 1 and found["totals"].get("content") == 6
          and found["totals"].get("sections") == 0, found["totals"])
    status, found = find(f"café de {tk}")
    first = next((c for c in found["content"] if c["block_id"] == long_block.get("id")), {})
    snip = first.get("snippet", {})
    check("búsqueda: insensible a mayúsculas y acentos y apunta al bloque correcto",
          snip.get("match") == f"CAFÉ de {tk}" and f"CAFÉ de {tk}" in seg_hits(snip.get("segments")), first)
    segs = snip.get("segments") or []
    check("búsqueda: palabras cortas no se resaltan dentro de otras palabras («alrededor»)",
          not any(s["hit"] and i > 0 and segs[i - 1]["text"][-1:].isalpha() for i, s in enumerate(segs)), segs)
    total = len(snip.get("before", "")) + len(snip.get("match", "")) + len(snip.get("after", ""))
    check("búsqueda: fragmento de texto plano acotado alrededor de la coincidencia",
          snip.get("before", "").startswith("…") and snip.get("after", "").endswith("…") and 60 <= total <= 140
          and "<" not in snip.get("before", "") + snip.get("after", ""), (total, snip))
    status, found = find(f"CAFE DE {tk.upper()}")
    check("búsqueda: MAYÚSCULAS sin acento también coincide", content_of(found, page_body["id"]), found["content"])
    status, found = find(f"arbol {tk}")
    check("búsqueda: «arbol» encuentra «ÁRBOL»", content_of(found, page_body["id"]), found["content"])
    status, found = find(f"tom & jerry {tk}")
    check("búsqueda: las entidades HTML se buscan como texto (&amp; → &)",
          any(c["snippet"]["match"] == f"Tom & Jerry {tk}" for c in content_of(found, page_body["id"])), found["content"])
    status, found = find(f"a < b: print('{tk}code')")
    check("búsqueda: bloques de código se buscan en crudo", content_of(found, page_body["id"]), found["content"])

    status, found = find("enlace visible")
    check("búsqueda: el texto visible de un enlace es buscable", content_of(found, link_page["id"]), found)
    for noise in ("zzhref-" + run, "href", "strong", "https://ejemplo", "noopener", "_blank", "</b>"):
        status, found = find(noise)
        check(f"búsqueda: «{noise}» (atributo/etiqueta) no coincide con el HTML",
              status == 200 and not content_of(found, link_page["id"]) and all(r["id"] != link_page["id"] for r in found["pages"]), found)

    status, db_search = owner.j("POST", f"/api/workspaces/{ws}/pages", {"kind": "database", "title": f"Base {run}"})
    status, row_search = owner.j("POST", f"/api/databases/{db_search['id']}/rows", {"title": f"Fila {tk} única"})
    owner_blocks(row_search["id"], "paragraph", f"Detalle de la fila {tk}")
    status, found = find(f"fila {tk}")
    row_hit = next((r for r in found["pages"] if r["id"] == row_search["id"]), {})
    check("búsqueda: encuentra filas de bases de datos por título (con parent_title y ruta) y por contenido",
          row_hit.get("kind") == "row" and row_hit.get("parent_id") == db_search["id"] and row_hit.get("parent_title") == f"Base {run}"
          and [p["id"] for p in row_hit.get("path", [])] == [db_search["id"]] and content_of(found, row_search["id"]), row_hit)

    status, found = find("a")
    status2, found2 = find(" é ")
    status3, found3 = find("")
    check("búsqueda: menos de 2 caracteres no busca (modo recientes, sin resultados)",
          (status, status2, status3) == (200, 200, 200) and all(
              f["mode"] == "recent" and not (f["pages"] or f["sections"] or f["content"]) for f in (found, found2, found3))
          and found["query"]["too_short"] is True, (found["query"], found2["query"]))
    status, _ = find("x" * 101)
    check("búsqueda: q de más de 100 caracteres se rechaza", status == 422, status)
    status, found = find("x" * 100)
    check("búsqueda: q de 100 caracteres es válida", status == 200 and not (found["pages"] or found["sections"] or found["content"]), status)
    status, found = find("100%_")
    check("búsqueda: % y _ se tratan como texto literal (sin coincidencias comodín)",
          status == 200 and not (found["pages"] or found["sections"] or found["content"]), found)
    owner_blocks(link_page["id"], "paragraph", f"Descuento 50%_off{run} hoy")
    status, found = find(f"50%_off{run}")
    status2, found2 = find(f"50%off{run}")
    check("búsqueda: % y _ literales sí coinciden con su texto exacto",
          content_of(found, link_page["id"]) and not content_of(found2, link_page["id"]), (found["content"], found2["content"]))

    owner_blocks(link_page["id"], "paragraph", f"Cafe\u0301 descompuesto nfd{run} y uno&nbsp;dos{run}")
    status, found = find(f"CAFÉ descompuesto nfd{run}")
    status2, found2 = find(f"uno dos{run}")
    check("búsqueda: texto en NFD y &nbsp; también coinciden",
          content_of(found, link_page["id"]) and content_of(found2, link_page["id"]), (found["content"], found2["content"]))

    status, _ = owner.j("POST", f"/api/pages/{page_body['id']}/archive")
    status, found = find(tk)
    check("búsqueda: las páginas archivadas no aparecen", status == 200 and not content_of(found, page_body["id"]), found["content"])
    owner.j("POST", f"/api/pages/{page_body['id']}/restore")
    status, found = find(tk)
    check("búsqueda: tras restaurar vuelve a aparecer", content_of(found, page_body["id"]))

    # --- Búsqueda v2: secciones, operadores, relevancia, erratas, alcance y paginación ---
    sk = f"sec{run}"
    st, guide = owner.j("POST", f"/api/workspaces/{ws}/pages", {"kind": "page", "title": f"Guía {run}", "icon": "📘", "parent_id": pid})
    gid = guide["id"]
    st, g_h1 = owner_blocks(gid, "heading_1", f"Instalación {sk}")
    st, g_p = owner_blocks(gid, "paragraph", f"Pasos generales de la instalación {sk}", after=g_h1["id"])
    st, g_h2 = owner_blocks(gid, "heading_2", "Requisitos previos", after=g_p["id"])
    st, g_h3 = owner_blocks(gid, "heading_3", f"Docker <b>compose</b> {sk}", after=g_h2["id"])
    st, g_txt = owner_blocks(gid, "paragraph", f"El zorro rápido salta sobre el perro {sk}", after=g_h3["id"])
    st, g_tg = owner_blocks(gid, "toggle", f"Opciones avanzadas {sk}", {"open": False}, after=g_txt["id"])
    st, g_hidden = owner_blocks(gid, "heading_2", f"Opción secreta {sk}", None, g_tg["id"])
    st, g_h1b = owner_blocks(gid, "heading_1", "Uso diario", after=g_tg["id"])
    check("búsqueda v2: página de guía con títulos H1/H2/H3, alternar cerrado y título anidado",
          all(isinstance(b, dict) and b.get("id") for b in (g_h1, g_h2, g_h3, g_tg, g_hidden, g_h1b)) and g_hidden.get("parent_block_id") == g_tg["id"])

    status, found = find(f"docker compose {sk}")
    sec = next((s for s in found["sections"] if s["block_id"] == g_h3["id"]), {})
    check("búsqueda v2: una sección se encuentra por su título (nivel, página, block_id)",
          status == 200 and sec.get("level") == 3 and sec.get("kind") == "heading" and sec.get("page_id") == gid
          and sec.get("page_title") == f"Guía {run}" and sec.get("page_icon") == "📘" and sec.get("text") == f"Docker compose {sk}"
          and seg_hits(sec.get("text_segments")) == [f"Docker compose {sk}"], sec)
    check("búsqueda v2: ruta de la sección (página › secciones superiores) y de la página",
          [h["text"] for h in sec.get("heading_path", [])] == [f"Instalación {sk}", "Requisitos previos"]
          and [h["level"] for h in sec.get("heading_path", [])] == [1, 2] and [p["id"] for p in sec.get("path", [])] == [pid], sec)
    check("búsqueda v2: los títulos no se duplican en «content»", all(c["block_id"] != g_h3["id"] for c in found["content"]), found["content"])
    status, found = find(f"INSTALACION {sk}")
    check("búsqueda v2: secciones sin acentos/mayúsculas y orden sección exacta primero",
          [s["block_id"] for s in found["sections"]][:1] == [g_h1["id"]] and found["sections"][0]["match"] == "exact"
          and any(c["block_id"] == g_p["id"] for c in found["content"]), found["sections"])
    status, found = find(f"secreta {sk}")
    hidden = next((s for s in found["sections"] if s["block_id"] == g_hidden["id"]), {})
    check("búsqueda v2: título dentro de un alternar cerrado, con el alternar en su ruta",
          hidden.get("level") == 2 and [h.get("kind") for h in hidden.get("heading_path", [])][-1:] == ["toggle"], hidden)
    status, found = find(f"avanzadas {sk}")
    check("búsqueda v2: el texto de un alternar se busca como sección (kind toggle)",
          any(s["block_id"] == g_tg["id"] and s["kind"] == "toggle" and s["level"] is None for s in found["sections"]), found["sections"])
    status, found = find(f"perro {sk}")
    para = next((c for c in found["content"] if c["block_id"] == g_txt["id"]), {})
    check("búsqueda v2: el contenido indica su sección superior", [h["text"] for h in para.get("heading_path", [])][-1:] == [f"Docker compose {sk}"], para)

    status, found = find(f"perro zorro {sk}")
    status2, found2 = find(f"salta {sk} ZORRO rapido")
    status3, found3 = find(f"zorro inexistentezz {sk}")
    check("búsqueda v2: varias palabras = todas deben aparecer (AND), en cualquier orden",
          any(c["block_id"] == g_txt["id"] for c in found["content"]) and any(c["block_id"] == g_txt["id"] for c in found2["content"])
          and not found3["content"], (found3["content"],))
    hits = seg_hits(next((c for c in found2["content"] if c["block_id"] == g_txt["id"]), {}).get("snippet", {}).get("segments"))
    check("búsqueda v2: se resaltan todas las palabras buscadas", {"zorro rápido salta", sk} <= set(hits) or len(hits) >= 2, hits)
    status, found = find(f'"zorro rápido" {sk}')
    status2, found2 = find(f'"rápido zorro" {sk}')
    check("búsqueda v2: comillas = frase exacta",
          any(c["block_id"] == g_txt["id"] for c in found["content"]) and found["query"]["phrases"] == ["zorro rapido"]
          and not any(c["block_id"] == g_txt["id"] for c in found2["content"]), (found["query"], found2["content"]))
    status, found = find(f"#{sk}")
    check("búsqueda v2: prefijo # limita a secciones",
          found["query"].get("type") == "sections" and found["query"].get("operator") == "#" and len(found["sections"]) >= 4
          and not found["pages"] and not found["content"], found["query"])
    status, found = find(f"/guía {run}")
    check("búsqueda v2: prefijo / limita a páginas",
          found["query"].get("type") == "pages" and [p["id"] for p in found["pages"]] == [gid] and not found["sections"] and not found["content"], found)
    status, found = find(sk, type="content")
    check("búsqueda v2: filtro type=content", found["content"] and not found["pages"] and not found["sections"], found["query"])
    status, _ = find(sk, type="otro")
    check("búsqueda v2: type inválido se rechaza", status == 422, status)

    # Relevancia de títulos: exacto > empieza por > palabra empieza por > contiene (creados al revés de recencia).
    zk = f"zeta{run}"
    order = []
    for title in (zk, f"{zk} informe", f"Informe {zk}", f"Sub{zk}"):
        st, made = owner.j("POST", f"/api/workspaces/{ws}/pages", {"kind": "page", "title": title})
        order.append(made["id"])
        time.sleep(0.02)
    owner_blocks(order[3], "heading_2", f"Sección {zk}")
    owner_blocks(order[3], "paragraph", f"Contenido {zk}")
    status, found = find(zk)
    check("búsqueda v2: orden de títulos exacto > empieza por > palabra > contiene",
          [p["id"] for p in found["pages"]] == order and [p["match"] for p in found["pages"]] == ["exact", "prefix", "word_prefix", "contains"],
          [(p["title"], p["match"]) for p in found["pages"]])
    check("búsqueda v2: sección y contenido en sus categorías", len(found["sections"]) == 1 and len(found["content"]) == 1)
    bk = f"bitacora{run}"
    st, older = owner.j("POST", f"/api/workspaces/{ws}/pages", {"kind": "page", "title": f"Diario {bk} uno"})
    time.sleep(0.02)
    st, newer = owner.j("POST", f"/api/workspaces/{ws}/pages", {"kind": "page", "title": f"Diario {bk} dos"})
    status, found = find(bk)
    first_order = [p["id"] for p in found["pages"]]
    owner.j("POST", f"/api/pages/{older['id']}/favorite", {"value": True})
    status, found = find(bk)
    check("búsqueda v2: desempate por más reciente y favoritos primero",
          first_order == [newer["id"], older["id"]] and [p["id"] for p in found["pages"]] == [older["id"], newer["id"]]
          and found["pages"][0]["is_favorite"] is True, (first_order, found["pages"]))

    # Erratas en títulos (distancia ≤ 1 para términos de ≥ 4 letras).
    st, crono = owner.j("POST", f"/api/workspaces/{ws}/pages", {"kind": "page", "title": f"Cronograma {run}"})
    results_fuzzy = {}
    for typo in ("cronogrma", "cronogarma", "crnogrma", "kronograma", "cronogramas"):
        status, found = find(f"{typo} {run}")
        hit = next((p for p in found["pages"] if p["id"] == crono["id"]), {})
        results_fuzzy[typo] = hit.get("fuzzy")
    check("búsqueda v2: erratas en el título (inserción, borrado, transposición, sustitución) se marcan como aproximadas",
          results_fuzzy == {"cronogrma": True, "cronogarma": True, "crnogrma": None, "kronograma": True, "cronogramas": True}, results_fuzzy)
    status, found = find(f"cronograma {run}")
    check("búsqueda v2: coincidencia exacta no se marca como aproximada y va antes",
          found["pages"] and found["pages"][0]["id"] == crono["id"] and found["pages"][0]["fuzzy"] is False, found["pages"][:1])
    status, found = find(f"cxonograma {sk}")
    check("búsqueda v2: las erratas no se aplican a secciones ni contenido", not found["sections"] and not found["content"])
    status, found = find(f"crx {run}")
    check("búsqueda v2: términos de menos de 4 letras no usan tolerancia", all(p["id"] != crono["id"] for p in found["pages"]))

    # Sin consulta: recientes y favoritos.
    owner.j("PATCH", f"/api/pages/{gid}", {"title": f"Guía {run}"})
    status, found = find("")
    recent_ids = [p["id"] for p in found["recent"]]
    check("búsqueda v2: q vacío devuelve recientes (≤8, más reciente primero, con ruta) y favoritos (≤5)",
          status == 200 and found["mode"] == "recent" and 0 < len(found["recent"]) <= 8 and recent_ids[0] == gid
          and found["recent"][0]["path"][0]["id"] == pid and 0 < len(found["favorites"]) <= 5
          and all(f["is_favorite"] for f in found["favorites"]) and pid in [f["id"] for f in found["favorites"]], (recent_ids, found["favorites"]))
    updated = [p["updated_at"] for p in found["recent"]]
    check("búsqueda v2: recientes ordenados por updated_at", updated == sorted(updated, reverse=True), updated)

    # «En esta página» (page_id).
    st, other_page_same_ws = owner.j("POST", f"/api/workspaces/{ws}/pages", {"kind": "page", "title": f"Otra {run}"})
    owner_blocks(other_page_same_ws["id"], "heading_2", f"Instalación {sk} fuera")
    status, found = find(f"instalacion {sk}", page_id=gid)
    check("búsqueda v2: alcance «en esta página» limita secciones y contenido a esa página (sin páginas)",
          status == 200 and found["sections"] and all(s["page_id"] == gid for s in found["sections"] + found["content"])
          and not found["pages"] and found["query"]["page_id"] == gid, found)
    status, found = find(f"instalacion {sk}")
    check("búsqueda v2: sin alcance aparecen las dos páginas", {s["page_id"] for s in found["sections"]} == {gid, other_page_same_ws["id"]})
    status, found = find("", page_id=gid)
    check("búsqueda v2: «en esta página» sin consulta devuelve el índice de títulos en orden",
          found["mode"] == "outline" and [s["block_id"] for s in found["sections"]] == [g_h1["id"], g_h2["id"], g_h3["id"], g_hidden["id"], g_h1b["id"]]
          and [s["level"] for s in found["sections"]] == [1, 2, 3, 2, 1], [s.get("text") for s in found["sections"]])
    status, _ = find(sk, page_id=str(uuid.uuid4()))
    status2, _ = find(sk, page_id="no-es-uuid")
    check("búsqueda v2: page_id inexistente o inválido responde 404", (status, status2) == (404, 404), (status, status2))

    # Paginación y límites.
    pk = f"pagina{run}"
    st, bulk = owner.j("POST", f"/api/workspaces/{ws}/pages", {"kind": "page", "title": f"Volumen {run}"})
    prev = None
    for i in range(32):
        st, blk = owner.j("POST", f"/api/pages/{bulk['id']}/blocks", {"type": "paragraph", "content": f"Línea {i} con {pk}", "after_id": prev})
        prev = blk["id"]
    for i in range(12):
        owner_blocks(bulk["id"], "heading_3", f"Apartado {i} {pk}")
    status, found = find(pk)
    check("búsqueda v2: límites por defecto (secciones 10, contenido 15) con totales y has_more",
          len(found["sections"]) == 10 and len(found["content"]) == 15 and found["totals"]["content"] == 32
          and found["totals"]["sections"] == 12 and found["has_more"] == {"pages": False, "sections": True, "content": True}, (found["totals"], found["has_more"]))
    status, more = find(pk, type="content", offset=15, limit=50)
    check("búsqueda v2: «ver más» con offset/limit trae el resto sin repetir",
          len(more["content"]) == 17 and more["has_more"]["content"] is False
          and not ({c["block_id"] for c in more["content"]} & {c["block_id"] for c in found["content"]}), len(more["content"]))
    codes = [find(pk, limit=51)[0], find(pk, limit=0)[0], find(pk, offset=-1)[0], find(pk, offset=5000)[0]]
    check("búsqueda v2: limit 1..50 y offset acotado", codes == [422, 422, 422, 422], codes)
    status, page_one = find(pk, type="content", limit=5)
    check("búsqueda v2: contenido en orden de documento dentro de la página",
          [c["snippet"]["before"].strip() for c in page_one["content"]] == [f"Línea {i} con" for i in range(5)], [c["snippet"] for c in page_one["content"]])

    # Archivadas fuera, también sus secciones.
    owner.j("POST", f"/api/pages/{gid}/archive")
    status, found = find(f"docker compose {sk}")
    check("búsqueda v2: secciones de páginas archivadas no aparecen", not found["sections"], found["sections"])
    status, found = find("")
    check("búsqueda v2: archivadas fuera de recientes", gid not in [p["id"] for p in found["recent"]])
    owner.j("POST", f"/api/pages/{gid}/restore")

    # Sin XSS: el título es texto y viaja tal cual en segmentos (el cliente usa textContent).
    xk = f"xss{run}"
    evil = f'<img src=x onerror=alert(1)> {xk}'
    st, xss_page = owner.j("POST", f"/api/workspaces/{ws}/pages", {"kind": "page", "title": evil})
    st, xss_head = owner_blocks(xss_page["id"], "heading_2", f'<img src=x onerror="alert(1)">Título {xk}')
    status, found = find(xk)
    xp = next((p for p in found["pages"] if p["id"] == xss_page["id"]), {})
    xs = next((s for s in found["sections"] if s["page_id"] == xss_page["id"]), {})
    check("búsqueda v2: títulos con HTML se devuelven como texto plano y las secciones sin etiquetas",
          seg_text(xp.get("title_segments")) == evil and "onerror" not in json.dumps(xs.get("text_segments")) and xs.get("text") == f"Título {xk}", (xp, xs))

    # Rendimiento razonable en el espacio de prueba.
    started = time.perf_counter()
    for term in (pk, f"zorro {sk}", "de", f"#{pk}", f"cronogrma {run}"):
        find(term)
    elapsed = (time.perf_counter() - started) / 5
    check("búsqueda v2: tiempo medio de respuesta razonable (< 0,5 s)", elapsed < 0.5, elapsed)

    other = Client()
    other.j("POST", "/api/auth/register", {"name": "Nora", "email": f"nora{run}@test.com", "password": "secreto000"})
    status, me_other = other.j("GET", "/api/me")
    other_ws = me_other["workspaces"][0]["id"]
    status, other_page = other.j("POST", f"/api/workspaces/{other_ws}/pages", {"kind": "page", "title": f"Ajena {run}"})
    other.j("POST", f"/api/pages/{other_page['id']}/blocks", {"type": "paragraph", "content": f"Secreto {tk} de otro espacio"})
    other.j("POST", f"/api/pages/{other_page['id']}/blocks", {"type": "heading_1", "content": f"Sección ajena {sk}"})
    status, found_other = search_ws(other, other_ws, tk)
    check("búsqueda: otro espacio solo ve sus propias páginas",
          status == 200 and [c["page_id"] for c in found_other["content"]] == [other_page["id"]] and not found_other["pages"], found_other)
    status, found = find(tk)
    status2, found2 = find(f"#{sk}")
    check("búsqueda: no filtra contenido ni secciones de otros espacios",
          not content_of(found, other_page["id"]) and all(s["page_id"] != other_page["id"] for s in found2["sections"]))
    status, _ = search_ws(other, ws, tk)
    status2, _ = search_ws(other, other_ws, tk, page_id=gid)
    check("búsqueda: un no miembro no puede buscar en el espacio ni usar una página ajena como alcance",
          status in (403, 404) and status2 == 404, (status, status2))
    status, _ = search_ws(Client(), ws, tk)
    check("búsqueda: requiere sesión", status == 401, status)

    status, comment = owner.j("POST", f"/api/pages/{pid}/comments", {"body": "Primer comentario"})
    check("añadir comentario", status == 201 and comment.get("user_name") == "Ana", (status, comment))
    status, comments = owner.j("GET", f"/api/pages/{pid}/comments")
    check("listar comentarios", status == 200 and any(c["body"] == "Primer comentario" for c in comments))
    status, _ = owner.j("DELETE", f"/api/comments/{comment['id']}")
    check("eliminar comentario propio", status == 200)

    # --- Bases de datos ------------------------------------------------------
    status, db_page = owner.j("POST", f"/api/workspaces/{ws}/pages", {"kind": "database", "title": f"Tareas {run}"})
    check("crear base de datos", status == 201, (status, db_page))
    dbid = db_page["id"]
    status, db = owner.j("GET", f"/api/databases/{dbid}/rows")
    check("base de datos con propiedades y vistas por defecto", status == 200 and len(db["database"]["props_def"]) >= 4 and len(db["database"]["views"]) >= 3)

    status, r1 = owner.j("POST", f"/api/databases/{dbid}/rows", {"title": "Diseñar", "properties": {"status": "todo", "tags": ["urgent"], "done": False}})
    check("crear fila con propiedades", status == 201 and r1["properties"]["status"] == "todo", (status, r1))
    status, r2 = owner.j("POST", f"/api/databases/{dbid}/rows", {"title": "Programar", "properties": {"status": "doing"}})
    status, r3 = owner.j("POST", f"/api/databases/{dbid}/rows", {"title": "Probar", "properties": {"status": "done", "done": True}})

    status, body = owner.j("POST", f"/api/databases/{dbid}/rows", {"title": "Mala", "properties": {"status": "inexistente"}})
    check("opción de selección inválida rechazada", status == 422, (status, body))

    views = [
        {"id": "view-table", "name": "Tabla", "type": "table", "filters": [{"property": "status", "op": "equals", "value": "done"}], "sorts": [], "group_by": None, "hidden": []},
        {"id": "view-board", "name": "Tablero", "type": "board", "filters": [], "sorts": [], "group_by": "status", "hidden": []},
    ]
    status, _ = owner.j("PATCH", f"/api/databases/{dbid}", {"views": views})
    status, filtered = owner.j("GET", f"/api/databases/{dbid}/rows?view_id=view-table")
    check("filtro de vista aplicado en el servidor", status == 200 and [r["title"] for r in filtered["rows"]] == ["Probar"], [r["title"] for r in filtered.get("rows", [])])

    sorted_views = [{"id": "view-table", "name": "Tabla", "type": "table", "filters": [], "sorts": [{"property": "title", "direction": "desc"}], "group_by": None, "hidden": []}]
    owner.j("PATCH", f"/api/databases/{dbid}", {"views": sorted_views})
    status, ordered = owner.j("GET", f"/api/databases/{dbid}/rows?view_id=view-table")
    titles = [r["title"] for r in ordered["rows"]]
    check("orden descendente aplicado", titles == sorted(titles, reverse=True), titles)

    status, updated_row = owner.j("PATCH", f"/api/rows/{r1['id']}", {"title": "Diseñar UI", "properties": {"status": "done"}})
    check("actualizar fila y propiedad", status == 200 and updated_row["title"] == "Diseñar UI" and updated_row["properties"]["status"] == "done", (status, updated_row))

    status, body = owner.j("PATCH", f"/api/databases/{dbid}", {"props_def": [p for p in db["database"]["props_def"] if p["id"] != "tags"]})
    status, after = owner.j("GET", f"/api/databases/{dbid}/rows")
    check("eliminar propiedad la quita de las filas", status == 200 and all("tags" not in r["properties"] for r in after["rows"]))

    status, _ = owner.j("POST", f"/api/databases/{dbid}/rows", {"title": "Sin tablero"})
    status, row_page = owner.j("GET", f"/api/pages/{r2['id']}")
    check("fila abre como página con su esquema", status == 200 and row_page["page"]["kind"] == "row" and row_page["database"] is not None)

    # --- Espacios de trabajo y permisos -------------------------------------
    guest = Client()
    status, _ = guest.j("POST", "/api/auth/register", {"name": "Luis", "email": luis_email, "password": "secreto456"})
    check("registro de segundo usuario", status == 201)
    status, body = owner.j("POST", f"/api/workspaces/{ws}/members", {"email": luis_email, "role": "viewer"})
    check("invitar miembro de solo lectura", status == 201, (status, body))

    status, pages_for_guest = guest.j("GET", f"/api/workspaces/{ws}/pages")
    check("miembro puede listar páginas del espacio", status == 200 and any(p["id"] == pid for p in pages_for_guest))
    status, gdata = guest.j("GET", f"/api/pages/{pid}")
    check("lector ve can_write = false", status == 200 and gdata["can_write"] is False)
    status, _ = guest.j("POST", f"/api/workspaces/{ws}/pages", {"kind": "page", "title": "No debería"})
    check("lector no puede crear páginas", status == 403, status)
    status, _ = guest.j("PATCH", f"/api/blocks/{p1['id']}", {"content": "intento"})
    check("lector no puede editar bloques", status == 403, status)

    outsider = Client()
    outsider.j("POST", "/api/auth/register", {"name": "Eva", "email": f"eva{run}@test.com", "password": "secreto789"})
    status, _ = outsider.j("GET", f"/api/pages/{pid}")
    check("usuario ajeno no puede ver la página", status == 404, status)

    status, ws2 = owner.j("POST", "/api/workspaces", {"name": f"Equipo {run}"})
    check("crear segundo espacio de trabajo", status == 201 and ws2["role"] == "owner", (status, ws2))
    status, body = owner.j("GET", f"/api/workspaces/{ws2['id']}/pages")
    check("nuevo espacio incluye página de bienvenida", status == 200 and len(body) >= 1)

    # --- Enlace de invitación ------------------------------------------------
    status, _ = guest.j("POST", f"/api/workspaces/{ws}/invite-link", {"role": "editor"})
    check("solo el propietario crea enlaces de invitación", status == 403, status)
    status, body = owner.j("POST", f"/api/workspaces/{ws}/invite-link", {"role": "editor", "expires_in_days": 0})
    check("caducidad inválida rechazada", status == 422, status)
    status, link = owner.j("POST", f"/api/workspaces/{ws}/invite-link", {"role": "editor", "expires_in_days": 7})
    token = link.get("token", "") if isinstance(link, dict) else ""
    check("crear enlace de invitación", status == 201 and len(token) >= 40 and link["path"] == f"/join/{token}" and link["expires_at"], (status, link))
    status, current = owner.j("GET", f"/api/workspaces/{ws}/invite-link")
    check("consultar enlace activo (sin exponer el token)", status == 200 and current["invite"]["id"] == link["id"] and "token" not in current["invite"], (status, current))
    status, raw, headers = Client().call("GET", f"/join/{token}")
    check("/join/<token> sirve la aplicación", status == 200 and b'id="root"' in raw, status)
    status, info = Client().j("GET", f"/api/invites/{token}")
    check("info pública de la invitación", status == 200 and info["role"] == "editor" and info["workspace_name"] and info["current_role"] is None, (status, info))
    status, _ = Client().j("GET", "/api/invites/token-que-no-existe-0000000000")
    check("token inexistente responde 404", status == 404, status)
    status, _ = Client().j("POST", f"/api/invites/{token}/accept")
    check("aceptar sin sesión responde 401", status == 401, status)

    marta = Client()
    status, _ = marta.j("POST", "/api/auth/register", {"name": "Marta", "email": f"marta{run}@test.com", "password": "secreto000"})
    status, accepted = marta.j("POST", f"/api/invites/{token}/accept")
    check("aceptar invitación como usuario nuevo", status == 200 and accepted["workspace"]["role"] == "editor" and accepted["already_member"] is False, (status, accepted))
    status, me = marta.j("GET", "/api/me")
    check("el invitado ve el espacio con rol editor", any(w["id"] == ws and w["role"] == "editor" for w in me["workspaces"]), me)
    status, _ = marta.j("PATCH", f"/api/pages/{pid}", {"title": f"Proyecto {run}"})
    check("el editor invitado puede editar", status == 200, status)
    status, accepted = owner.j("POST", f"/api/invites/{token}/accept")
    check("el propietario conserva su rol al aceptar", status == 200 and accepted["workspace"]["role"] == "owner", (status, accepted))
    status, accepted = guest.j("POST", f"/api/invites/{token}/accept")
    check("un lector asciende con un enlace de editor", status == 200 and accepted["workspace"]["role"] == "editor" and accepted["previous_role"] == "viewer", (status, accepted))
    owner.j("POST", f"/api/workspaces/{ws}/members", {"email": luis_email, "role": "viewer"})

    status, viewer_link = owner.j("POST", f"/api/workspaces/{ws}/invite-link", {"role": "viewer"})
    status_old, _ = Client().j("GET", f"/api/invites/{token}")
    check("regenerar invalida el enlace anterior", status == 201 and status_old == 404, (status, status_old))
    status, accepted = marta.j("POST", f"/api/invites/{viewer_link['token']}/accept")
    check("un enlace de lector no degrada a un editor", status == 200 and accepted["workspace"]["role"] == "editor", (status, accepted))
    status, _ = owner.j("DELETE", f"/api/workspaces/{ws}/invite-link")
    status_g, current = owner.j("GET", f"/api/workspaces/{ws}/invite-link")
    status_i, _ = Client().j("GET", f"/api/invites/{viewer_link['token']}")
    status_a, _ = outsider.j("POST", f"/api/invites/{viewer_link['token']}/accept")
    check("revocar el enlace", status == 200 and current["invite"] is None and status_i == 404 and status_a == 404, (status, current, status_i, status_a))

    # --- Tiempo real: presencia, bloqueo por bloque y difusión --------------
    ws_path = f"/ws/pages/{pid}"
    ana_ws = MiniWebSocket(ws_path, session_cookie(owner), client_id=f"ana-{run}")
    welcome = ana_ws.wait_for(lambda m: m["type"] == "welcome")
    check("WebSocket autenticado con la cookie de sesión", ana_ws.ok and welcome and welcome["can_write"] is True, (ana_ws.status, welcome))
    marta_ws = MiniWebSocket(ws_path, session_cookie(marta), client_id=f"marta-{run}")
    marta_ws.wait_for(lambda m: m["type"] == "welcome")
    presence = ana_ws.wait_for(lambda m: m["type"] == "presence" and len(m["users"]) == 2)
    check("presencia: Ana ve a Marta en la página", presence and {u["name"] for u in presence["users"]} == {"Ana", "Marta"}, presence)

    marta_ws.send({"type": "lock", "block_id": p1["id"]})
    result = marta_ws.wait_for(lambda m: m["type"] == "lock_result")
    check("Marta obtiene el bloqueo del bloque", result and result["ok"] is True, result)
    locks = ana_ws.wait_for(lambda m: m["type"] == "locks" and any(l["block_id"] == p1["id"] for l in m["locks"]))
    check("Ana recibe el bloqueo con el nombre de Marta", locks and locks["locks"][0]["name"] == "Marta", locks)
    ana_ws.send({"type": "lock", "block_id": p1["id"]})
    denied = ana_ws.wait_for(lambda m: m["type"] == "lock_result")
    check("bloqueo exclusivo: Ana no puede bloquear el mismo bloque", denied and denied["ok"] is False and denied["holder"]["name"] == "Marta" and denied.get("block"), denied)
    status, body = owner.j("PATCH", f"/api/blocks/{p1['id']}", {"content": "pisado"})
    check("PATCH sobre bloque bloqueado por otro responde 409", status == 409 and "Marta" in body.get("detail", ""), (status, body))
    marta_ws.send({"type": "lock", "block_id": t1["id"]})
    marta_ws.wait_for(lambda m: m["type"] == "lock_result")
    status, _ = owner.j("DELETE", f"/api/blocks/{h1['id']}")
    check("borrar un bloque con un hijo bloqueado responde 409", status == 409, status)
    status, _ = owner.j("POST", f"/api/blocks/{t1['id']}/move", {"parent_block_id": None, "after_id": None})
    check("mover un bloque bloqueado responde 409", status == 409, status)

    status, _, _ = marta.call(
        "PATCH", f"/api/blocks/{p1['id']}", raw=json.dumps({"content": "Texto de Marta"}).encode(),
        headers={"Content-Type": "application/json", "X-Client-Id": f"marta-{run}"},
    )
    check("quien tiene el bloqueo puede guardar", status == 200, status)
    update = ana_ws.wait_for(lambda m: m["type"] == "block_upsert" and m["block"]["id"] == p1["id"])
    check("el cambio REST se difunde a los demás sockets", update and update["block"]["content"] == "Texto de Marta", update)
    echo = marta_ws.wait_for(lambda m: m["type"] == "block_upsert", timeout=0.8)
    check("el autor no recibe su propio cambio", echo is None, echo)

    status, _ = owner.j("PATCH", f"/api/pages/{pid}", {"title": f"Proyecto {run} (en vivo)"})
    renamed = marta_ws.wait_for(lambda m: m["type"] == "page_update")
    check("cambio de título difundido", renamed and renamed["page"]["title"].endswith("(en vivo)"), renamed)
    status, nb = owner.j("POST", f"/api/pages/{pid}/blocks", {"type": "paragraph", "content": "nuevo"})
    created = marta_ws.wait_for(lambda m: m["type"] == "block_upsert" and m["block"]["id"] == nb["id"])
    owner.j("DELETE", f"/api/blocks/{nb['id']}")
    deleted = marta_ws.wait_for(lambda m: m["type"] == "block_delete" and m["block_id"] == nb["id"])
    check("creación y borrado de bloques difundidos", created and deleted, (created, deleted))

    viewer_ws = MiniWebSocket(ws_path, session_cookie(guest))
    vw = viewer_ws.wait_for(lambda m: m["type"] == "welcome")
    viewer_ws.send({"type": "lock", "block_id": h1["id"]})
    vlock = viewer_ws.wait_for(lambda m: m["type"] == "lock_result")
    check("un lector se conecta pero no puede bloquear", vw and vw["can_write"] is False and vlock and vlock["ok"] is False, (vw, vlock))
    viewer_ws.close()

    marta_ws.send({"type": "unlock", "block_id": p1["id"]})
    ana_ws.wait_for(lambda m: m["type"] == "locks" and not any(l["block_id"] == p1["id"] for l in m["locks"]))
    status, _ = owner.j("PATCH", f"/api/blocks/{p1['id']}", {"content": "ya libre"})
    check("al liberar el bloqueo se puede editar", status == 200, status)
    marta_ws.close()
    released = ana_ws.wait_for(lambda m: m["type"] == "locks" and not m["locks"])
    check("al desconectarse se liberan sus bloqueos", released is not None, released)
    status, _ = owner.j("POST", f"/api/blocks/{t1['id']}/move", {"parent_block_id": h1["id"], "after_id": None})
    check("tras la desconexión se puede mover el bloque", status == 200, status)

    # Dos pestañas del MISMO usuario también se bloquean entre sí.
    tab_a = MiniWebSocket(ws_path, session_cookie(owner), client_id=f"tabA-{run}-xxxx")
    wa = tab_a.wait_for(lambda m: m["type"] == "welcome")
    tab_b = MiniWebSocket(ws_path, session_cookie(owner), client_id=f"tabB-{run}-xxxx")
    wb = tab_b.wait_for(lambda m: m["type"] == "welcome")
    check("pestañas del mismo usuario reciben colores distintos", wa and wb and wa["color"] != wb["color"], (wa, wb))
    tab_a.send({"type": "lock", "block_id": p1["id"]})
    ra = tab_a.wait_for(lambda m: m["type"] == "lock_result")
    tab_b.send({"type": "lock", "block_id": p1["id"]})
    rb = tab_b.wait_for(lambda m: m["type"] == "lock_result")
    check("la pestaña A obtiene el bloqueo", ra and ra["ok"] is True, ra)
    check("la pestaña B del mismo usuario es rechazada",
          rb and rb["ok"] is False and rb["holder"]["name"] == "Tu otra pestaña" and rb["holder"]["user_id"] == wa["user_id"], rb)
    seen = ana_ws.wait_for(lambda m: m["type"] == "locks" and any(l["block_id"] == p1["id"] and l["conn_id"] == wa["conn_id"] for l in m["locks"]))
    check("el resto ve el bloqueo con el color de la pestaña A", seen is not None and seen["locks"][0]["color"] == wa["color"], seen)
    status, body, _ = owner.call(
        "PATCH", f"/api/blocks/{p1['id']}", raw=json.dumps({"content": "desde B"}).encode(),
        headers={"Content-Type": "application/json", "X-Client-Id": f"tabB-{run}-xxxx"},
    )
    check("REST de la pestaña B (mismo usuario) responde 409", status == 409 and "otra pestaña" in json.loads(body).get("detail", ""), (status, body))
    status, _, _ = owner.call(
        "PATCH", f"/api/blocks/{p1['id']}", raw=json.dumps({"content": "desde A"}).encode(),
        headers={"Content-Type": "application/json", "X-Client-Id": f"tabA-{run}-xxxx"},
    )
    check("REST de la pestaña titular (A) sí puede guardar", status == 200, status)
    echo_a = tab_a.wait_for(lambda m: m["type"] == "block_upsert", timeout=0.8)
    got_b = tab_b.wait_for(lambda m: m["type"] == "block_upsert" and m["block"]["id"] == p1["id"])
    check("la difusión excluye solo a la pestaña emisora", echo_a is None and got_b is not None, (echo_a, got_b))
    tab_a2 = MiniWebSocket(ws_path, session_cookie(owner), client_id=f"tabA-{run}-xxxx")
    wa2 = tab_a2.wait_for(lambda m: m["type"] == "welcome")
    locks2 = tab_a2.wait_for(lambda m: m["type"] == "locks")
    check("la reconexión de la misma pestaña hereda su bloqueo y color",
          wa2 and wa2["color"] == wa["color"] and locks2 and locks2["locks"][0]["conn_id"] == wa2["conn_id"], (wa2, locks2))
    tab_a.close()
    tab_a2.send({"type": "unlock", "block_id": p1["id"]})
    tab_b.wait_for(lambda m: m["type"] == "locks" and not m["locks"])
    tab_b.send({"type": "lock", "block_id": p1["id"]})
    rb2 = tab_b.wait_for(lambda m: m["type"] == "lock_result")
    check("liberado por A, la pestaña B puede bloquear", rb2 and rb2["ok"] is True, rb2)
    tab_a2.close()
    tab_b.close()

    # --- Bloqueo del título de la página (clave reservada "title") ------------
    is_welcome = lambda m: m["type"] == "welcome"
    is_result = lambda m: m["type"] == "lock_result"
    has_title = lambda m: m["type"] == "locks" and any(l["block_id"] == "title" for l in m["locks"])
    no_title = lambda m: m["type"] == "locks" and not any(l["block_id"] == "title" for l in m["locks"])

    def patch_title(client, page_id, title, cid=None, extra=None):
        hdrs = {"Content-Type": "application/json"}
        if cid:
            hdrs["X-Client-Id"] = cid
        payload = {"title": title, **(extra or {})}
        st, raw, _ = client.call("PATCH", f"/api/pages/{page_id}", raw=json.dumps(payload).encode(), headers=hdrs)
        try:
            return st, json.loads(raw.decode("utf-8"))
        except ValueError:
            return st, {}

    cid_a, cid_b = f"ttlA-{run}-xxxx", f"ttlB-{run}-xxxx"
    ttl_a = MiniWebSocket(ws_path, session_cookie(owner), client_id=cid_a)
    wta = ttl_a.wait_for(is_welcome)
    ttl_b = MiniWebSocket(ws_path, session_cookie(owner), client_id=cid_b)
    ttl_b.wait_for(is_welcome)
    ttl_a.send({"type": "lock", "block_id": "title"})
    rta = ttl_a.wait_for(is_result)
    check("la pestaña A bloquea el título de la página", rta and rta["ok"] is True and rta["block_id"] == "title", rta)
    seen_t = ttl_b.wait_for(lambda m: has_title(m) and any(l["conn_id"] == wta["conn_id"] for l in m["locks"]))
    check("la pestaña B recibe el bloqueo del título con la conexión de A", seen_t is not None, seen_t)
    ttl_b.send({"type": "lock", "block_id": "title"})
    rtb = ttl_b.wait_for(is_result)
    check("WS: la pestaña B (mismo usuario) no puede bloquear el título",
          rtb and rtb["ok"] is False and rtb["holder"]["name"] == "Tu otra pestaña" and "título" in rtb.get("message", "")
          and isinstance(rtb.get("title"), str), rtb)
    ttl_b.send({"type": "touch", "block_id": "title"})
    rtb2 = ttl_b.wait_for(is_result)
    check("WS: un touch de B tampoco roba el título", rtb2 and rtb2["ok"] is False, rtb2)
    status, body = patch_title(owner, pid, "Pisado por B", cid_b)
    check("REST: PATCH title desde la pestaña B responde 409", status == 409 and "título" in body.get("detail", ""), (status, body))
    status, body = marta.j("PATCH", f"/api/pages/{pid}", {"title": "Pisado por Marta"})
    check("REST: PATCH title de otro usuario responde 409 con el nombre del titular",
          status == 409 and "Ana" in body.get("detail", ""), (status, body))
    status, body = patch_title(owner, pid, "Ícono y título", cid_b, {"icon": "🔥"})
    check("REST: un PATCH que mezcla título e icono también se rechaza entero", status == 409, (status, body))
    status, body = owner.call("PATCH", f"/api/pages/{pid}", raw=json.dumps({"icon": "🧪"}).encode(),
                              headers={"Content-Type": "application/json", "X-Client-Id": cid_b})[:2]
    check("REST: el icono no queda bloqueado por el título", status == 200, (status, body))
    status, body = patch_title(owner, pid, f"Proyecto {run} (título de A)", cid_a)
    check("REST: la pestaña titular (A) sí guarda el título", status == 200 and body["title"].endswith("(título de A)"), (status, body))
    ttl_a.send({"type": "touch", "block_id": "title"})
    quiet = ttl_a.wait_for(lambda m: m["type"] in ("lock_result", "error"), timeout=0.8)
    check("WS: el touch del titular renueva sin errores", quiet is None, quiet)
    ttl_b.send({"type": "lock", "block_id": p1["id"]})
    rbl = ttl_b.wait_for(is_result)
    check("el bloqueo del título no interfiere con el de bloques", rbl and rbl["ok"] is True, rbl)
    ttl_b.send({"type": "unlock", "block_id": p1["id"]})
    status, body = patch_title(owner, child["id"], "Hija renombrada", cid_b)
    check("el bloqueo del título es por página (otra página se edita)", status == 200, (status, body))
    viewer_t = MiniWebSocket(ws_path, session_cookie(guest))
    viewer_t.wait_for(is_welcome)
    viewer_t.send({"type": "lock", "block_id": "title"})
    vt = viewer_t.wait_for(is_result)
    check("un lector no puede bloquear el título", vt and vt["ok"] is False, vt)
    viewer_t.close()
    ttl_a.send({"type": "unlock", "block_id": "title"})
    freed = ttl_b.wait_for(no_title)
    status, body = patch_title(owner, pid, f"Proyecto {run} (título de B)", cid_b)
    check("al liberar A el título, B puede guardarlo", freed is not None and status == 200, (freed, status, body))
    ttl_b.send({"type": "lock", "block_id": "title"})
    rtb3 = ttl_b.wait_for(is_result)
    ttl_a.wait_for(has_title)
    ttl_b.close()
    gone = ttl_a.wait_for(no_title)
    check("al desconectarse B se libera el título", rtb3 and rtb3["ok"] is True and gone is not None, (rtb3, gone))
    status, body = patch_title(owner, pid, f"Proyecto {run}", cid_a)
    check("tras la desconexión el título vuelve a editarse", status == 200, (status, body))
    ttl_a.close()

    # --- Títulos vacíos y borrar bloques de subpágina/base de datos ----------
    status, body = owner.j("PATCH", f"/api/pages/{child['id']}", {"title": ""})
    status_g, got = owner.j("GET", f"/api/pages/{child['id']}")
    check("el título de una página se puede dejar vacío", status == 200 and body["title"] == "" and got["page"]["title"] == "", (status, body))
    status, body = owner.j("PATCH", f"/api/pages/{child['id']}", {"title": "   "})
    check("un título solo con espacios queda vacío", status == 200 and body["title"] == "", (status, body))
    status, body = owner.j("PATCH", f"/api/rows/{r1['id']}", {"title": ""})
    check("el título de una fila se puede dejar vacío", status == 200 and body["title"] == "", (status, body))
    status, sub_db = owner.j("POST", f"/api/workspaces/{ws}/pages", {"kind": "database", "parent_id": pid, "title": ""})
    check("crear base de datos hija con título vacío", status == 201 and sub_db["title"] == "", (status, sub_db))
    owner.j("POST", f"/api/databases/{sub_db['id']}/rows", {"title": "fila hija"})
    status, db_block = owner.j("POST", f"/api/pages/{pid}/blocks", {
        "type": "child_page", "content": "", "props": {"page_id": sub_db["id"], "title": "", "kind": "database"}})
    status, body = owner.j("DELETE", f"/api/blocks/{db_block['id']}")
    status_t, trash = owner.j("GET", f"/api/workspaces/{ws}/trash")
    status_p, sub_after = owner.j("GET", f"/api/pages/{sub_db['id']}")
    check("borrar el bloque child_page envía la base de datos hija a la papelera",
          status == 200 and sub_db["id"] in body.get("archived_pages", []) and any(t["id"] == sub_db["id"] for t in trash)
          and sub_after["page"]["archived_at"] is not None, (status, body))
    status, _ = owner.j("POST", f"/api/pages/{sub_db['id']}/restore")
    status_r, rows_back = owner.j("GET", f"/api/databases/{sub_db['id']}/rows")
    check("la base de datos se puede restaurar desde la papelera con sus filas",
          status == 200 and status_r == 200 and [r["title"] for r in rows_back["rows"]] == ["fila hija"], (status, status_r))
    status, shared = owner.j("POST", f"/api/workspaces/{ws}/pages", {"kind": "page", "parent_id": pid, "title": "Compartida"})
    status, ref1 = owner.j("POST", f"/api/pages/{pid}/blocks", {"type": "child_page", "props": {"page_id": shared["id"]}})
    status, ref2 = owner.j("POST", f"/api/pages/{pid}/blocks", {"type": "child_page", "props": {"page_id": shared["id"]}})
    status, body = owner.j("DELETE", f"/api/blocks/{ref1['id']}")
    status_p, still = owner.j("GET", f"/api/pages/{shared['id']}")
    check("si otro bloque sigue apuntando a la página, no se archiva",
          status == 200 and body.get("archived_pages") == [] and still["page"]["archived_at"] is None, (status, body))
    status, foreign_ref = owner.j("POST", f"/api/pages/{pid}/blocks", {"type": "child_page", "props": {"page_id": child["id"]}})
    status, body = owner.j("DELETE", f"/api/blocks/{foreign_ref['id']}")
    status_p, foreign = owner.j("GET", f"/api/pages/{child['id']}")
    check("un bloque que apunta a una página que no es hija no la archiva",
          status == 200 and body.get("archived_pages") == [] and foreign["page"]["archived_at"] is None, (status, body))
    status, body = guest.j("DELETE", f"/api/blocks/{ref2['id']}")
    check("un lector no puede borrar el bloque de subpágina", status == 403, (status, body))

    ana_ws.send({"type": "lock", "block_id": "no-es-uuid"})
    error = ana_ws.wait_for(lambda m: m["type"] == "error")
    check("identificador de bloque inválido rechazado", error is not None, error)
    ana_ws.send_raw("x" * 5000)
    ana_ws.wait_for(lambda m: False, 3)
    check("mensaje demasiado grande cierra el socket (1009)", ana_ws.closed_code == 1009, ana_ws.closed_code)
    ana_ws.close()

    anon = MiniWebSocket(ws_path)
    anon.wait_for(lambda m: False, 3)
    check("WebSocket sin sesión se cierra con 4401", anon.closed_code == 4401, anon.closed_code)
    stranger = MiniWebSocket(ws_path, session_cookie(outsider))
    stranger.wait_for(lambda m: False, 3)
    check("WebSocket de usuario ajeno se cierra con 4404", stranger.closed_code == 4404, stranger.closed_code)
    evil = MiniWebSocket(ws_path, session_cookie(owner), origin="http://evil.example")
    check("WebSocket desde otro origen rechazado", not evil.ok, evil.status)

    # --- Archivos ------------------------------------------------------------
    body_bytes, headers = upload_body(f"nota {run}.txt", b"contenido de prueba")
    status, payload, _ = owner.call("POST", "/api/uploads", raw=body_bytes, headers=headers)
    uploaded = json.loads(payload.decode("utf-8")) if status == 201 else {}
    check("subir archivo", status == 201 and uploaded.get("url", "").startswith("/api/files/"), (status, payload[:200]))
    if uploaded.get("url"):
        status, content, _ = owner.call("GET", uploaded["url"])
        check("descargar archivo subido", status == 200 and content == b"contenido de prueba", (status, content[:50]))
    status, _, _ = Client().call("GET", uploaded.get("url", "/api/files/none"))
    check("archivo protegido por sesión", status == 401, status)

    # --- Colores y menciones de página ------------------------------------------
    status, dest = owner.j("POST", f"/api/workspaces/{ws}/pages", {"kind": "page", "title": f"Destino{run}"})
    status, origin_page = owner.j("POST", f"/api/workspaces/{ws}/pages", {"kind": "page", "title": f"Origen {run}"})
    did, oid = dest["id"], origin_page["id"]
    colored = ('<span class="c-red bg-yellow evil" style="color:red" onclick="alert(1)">rojo</span>'
               '<span class="javascript:alert(1) c-nope bg-">x</span><span class="bg-blue c-gray c-red">dos</span>')
    status, cblock = owner.j("POST", f"/api/pages/{oid}/blocks", {"type": "paragraph", "content": colored})
    stored = cblock.get("content", "") if isinstance(cblock, dict) else ""
    check("colores: el sanitizador conserva solo las clases c-*/bg-* de la lista blanca",
          status == 201 and '<span class="c-red bg-yellow">rojo</span>' in stored
          and '<span class="c-gray bg-blue">dos</span>' in stored and "<span>x</span>" in stored, (status, stored))
    check("colores: se eliminan style, onclick, clases arbitrarias y javascript:",
          all(bad not in stored for bad in ("style", "onclick", "evil", "javascript", "c-nope", "alert")), stored)

    mention = f'<a class="mention" data-page-id="{did}" href="#/p/{did}" onclick="x" target="_top" style="color:red" contenteditable="false" title="t">📄 Destino{run}</a>'
    status, mblock = owner.j("POST", f"/api/pages/{oid}/blocks", {"type": "paragraph", "content": f"Ver {mention} ya", "after_id": cblock.get("id")})
    stored = mblock.get("content", "") if isinstance(mblock, dict) else ""
    check("menciones: <a class=mention> válida se conserva normalizada",
          status == 201 and f'<a class="mention" data-page-id="{did}" href="#/p/{did}">📄 Destino{run}</a>' in stored, (status, stored))
    check("menciones: se descartan onclick, target, style, contenteditable y title",
          all(bad not in stored for bad in ("onclick", "target", "style", "contenteditable", "title=")), stored)
    other_id = str(uuid.uuid4())
    hostile = (
        f'<a class="mention" data-page-id="{did}" href="https://evil.example/x">A</a>'
        f'<a class="mention" data-page-id="{did}" href="javascript:alert(1)">B</a>'
        f'<a class="mention" data-page-id="{did}" href="#/p/{other_id}">C</a>'
        f'<a class="mention" data-page-id="no-uuid" href="#/p/no-uuid">D</a>'
        f'<a class="mention" data-page-id="{did}" href="#/p/{did}/../x">E</a>'
        f'<a class="mention" data-page-id="{did}" href="#/p/{did}">&lt;script&gt;alert(1)&lt;/script&gt;</a>'
        '<a href="https://example.com" class="c-red" data-page-id="x">web</a>'
    )
    status, hblock = owner.j("POST", f"/api/pages/{oid}/blocks", {"type": "paragraph", "content": hostile})
    stored = hblock.get("content", "") if isinstance(hblock, dict) else ""
    check("menciones: href arbitrario, javascript:, uuid distinto o inválido no pasan como enlace",
          status == 201 and stored.startswith("ABCDE") and "evil.example" not in stored and "javascript" not in stored
          and other_id not in stored and "no-uuid" not in stored, (status, stored))
    check("menciones: el texto interno se escapa",
          "<script" not in stored and f'href="#/p/{did}">&lt;script&gt;alert(1)&lt;/script&gt;</a>' in stored, stored)
    check("menciones: los enlaces http(s) siguen igual (target _blank, sin otros atributos)",
          '<a href="https://example.com" target="_blank" rel="noopener noreferrer">web</a>' in stored, stored)

    status, ok_color = owner.j("POST", f"/api/pages/{oid}/blocks", {"type": "heading_2", "content": "Color", "props": {"color": "red", "bg": "yellow"}})
    check("color de bloque válido se guarda en props", status == 201 and ok_color["props"].get("color") == "red" and ok_color["props"].get("bg") == "yellow", (status, ok_color))
    bad_codes = []
    for bad_props in ({"color": "javascript:alert(1)"}, {"bg": "#ffffff"}, {"color": 5}, {"bg": ["red"]}, {"color": "c-red"}):
        status, _ = owner.j("PATCH", f"/api/blocks/{ok_color['id']}", {"props": bad_props})
        bad_codes.append(status)
    check("props de color de bloque inválidas rechazadas (422)", all(code == 422 for code in bad_codes), bad_codes)
    status, cleared = owner.j("PATCH", f"/api/blocks/{ok_color['id']}", {"props": {"color": None, "bg": "blue"}})
    check("quitar color de bloque (null) lo elimina de props", status == 200 and "color" not in cleared["props"] and cleared["props"].get("bg") == "blue", (status, cleared))
    status, code_color = owner.j("POST", f"/api/pages/{oid}/blocks", {"type": "code", "content": "x", "props": {"language": "python", "color": "red", "bg": "red"}})
    check("código/imagen/divisor no guardan color de bloque", status == 201 and "color" not in code_color["props"] and "bg" not in code_color["props"], (status, code_color))

    status, raw, _ = owner.call("GET", f"/api/pages/{oid}/export")
    markdown = raw.decode("utf-8")
    check("export Markdown: colores como texto plano y menciones como [Título](#/p/uuid)",
          status == 200 and "rojoxdos" in markdown and "span" not in markdown and "c-red" not in markdown
          and f"Ver [Destino{run}](#/p/{did}) ya" in markdown, (status, markdown))
    status, found = owner.j("GET", f"/api/workspaces/{ws}/search?q=destino{run}")
    check("búsqueda: el título dentro de una mención es buscable",
          status == 200 and any(c["page_id"] == oid for c in found.get("content", [])), found)
    status, ocopy = owner.j("POST", f"/api/pages/{oid}/duplicate")
    status_c, ocopy_data = owner.j("GET", f"/api/pages/{ocopy.get('id')}") if isinstance(ocopy, dict) else (0, {})
    check("duplicar página conserva menciones y colores",
          status_c == 200 and any(f'data-page-id="{did}"' in b["content"] for b in ocopy_data["blocks"])
          and any(b["props"].get("bg") == "blue" for b in ocopy_data["blocks"]), status_c)

    # --- Permisos por página ---------------------------------------------------
    run_permission_tests(owner, run)
    run_permission_audit_tests(owner, run)

    # --- Importar desde Notion ------------------------------------------------
    run_import_tests(owner, ws, run)

    # --- Cierre de sesión ----------------------------------------------------
    status, _ = owner.j("POST", "/api/auth/logout")
    status, _ = owner.j("GET", "/api/me")
    check("cerrar sesión invalida la cookie", status == 401, status)

    failed = [name for name, ok in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} pruebas correctas")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
