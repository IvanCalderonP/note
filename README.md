<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="app/static/img/logo-wordmark-dark.svg">
    <img src="app/static/img/logo-wordmark.svg" alt="Note" height="64">
  </picture>
</p>

# Note

**Note**: espacio de trabajo con páginas, bloques y bases de datos hecho con **Python (FastAPI)** y
**PostgreSQL**, con interfaz en JavaScript sin dependencias (módulos ES, sin build).
*Tus ideas, en bloques.*

## Arranque rápido (Docker)

El contenedor `postgres13` está en la red `leyamor_net`, y ahí resuelve el nombre `postgres13`.
El `docker-compose.yml` conecta la aplicación a esa misma red.

```powershell
docker compose up -d --build
```

Abre **http://localhost:8100**, crea una cuenta y empieza. La base de datos `notion_vc` se
crea sola: las tablas se generan al arrancar a partir de `app/schema.sql`.

Para ver los logs: `docker logs -f note`.

## Configuración (`.env`)

| Variable | Valor | Descripción |
|---|---|---|
| `DB_HOST` | `postgres13` | Nombre del contenedor (red `leyamor_net`). Desde el host usa `localhost` con puerto `5432`. |
| `DB_PORT` | `5432` | Puerto de PostgreSQL. |
| `DB_DATABASE` | `notion_vc` | Base de datos. |
| `DB_USERNAME` / `DB_PASSWORD` | `admin` / `change-me` (usa los tuyos en `.env`) | Credenciales. |
| `UPLOAD_DIR` | `uploads` | Carpeta de archivos subidos (montada como volumen). |
| `MAX_UPLOAD_MB` | `20` | Tamaño máximo por archivo (también por cada adjunto de una importación). |
| `MAX_IMPORT_MB` | `200` | Tamaño máximo del archivo que se importa desde Notion (.zip/.md/.csv/.html/.pdf). |

Para ejecutarlo fuera de Docker (con Python 3.12+), cambia `DB_HOST=localhost`, instala
`requirements.txt` y ejecuta `uvicorn app.main:app --reload`.

## Pruebas

```powershell
python tests/smoke_test.py
```

Recorre la API de punta a punta (autenticación, bloques, sanitizado, bases de datos,
filtros, permisos, papelera, búsqueda (categorías, secciones, operadores, relevancia, erratas, recientes,
alcance por página, paginación y tiempos), comentarios, archivos, enlaces de invitación,
colores y menciones (sanitizado, props de color, Markdown, duplicado), importación desde Notion
(Markdown, HTML, CSV, PDF, ZIP con árbol/tipos/imagen/menciones, rechazos anti zip-bomb, permisos y deshacer),
permisos por página (herencia, restringir/ampliar, 404 uniforme, gestión solo del propietario, mover/duplicar sin
saltarse permisos, búsqueda sin fugas, comentarios, filas de bases de datos, reset y WebSocket en vivo) y
colaboración en tiempo real por WebSocket: presencia, bloqueo exclusivo y rechazo 409).
Solo usa la biblioteca estándar de Python (incluye un cliente WebSocket mínimo). También comprueba las rutas
limpias del servidor (`/p/…`, `/papelera` y `/` sirven `index.html` con `no-store`; `/api`, `/static` y `/ws` no).

```powershell
node tests/router_test.mjs
```

Prueba las funciones puras de `app/static/js/router.js` (slug, `pagePath`, `parsePath`, enlaces antiguos e
interceptor de clics: solo rutas internas del mismo origen).

## Funciones

**Cuentas y espacios de trabajo**
- Registro e inicio de sesión (contraseñas con PBKDF2, sesión en cookie `httponly`).
- Varios espacios de trabajo por usuario, con roles: propietario, editor y lector.
- Invitar miembros por correo (la persona debe tener cuenta registrada).
- **Enlace de invitación** (botón *Compartir* o *Miembros*): el propietario crea un enlace
  `/join/<token>` con rol editor o lector y caducidad opcional (1, 7 o 30 días), lo copia con un
  clic, y puede regenerarlo (invalida el anterior) o revocarlo. Quien lo abre sin sesión ve la
  invitación, inicia sesión o se registra y después se le ofrece unirse (el token se conserva en
  `sessionStorage`). Aceptar nunca degrada un rol existente ni cambia al propietario; un enlace de
  editor sí asciende a un lector. El token sale de `secrets.token_urlsafe(32)` y en la base de
  datos solo se guarda su hash SHA-256, por eso la URL completa solo se muestra al crearla.

**Colaboración en tiempo real**
- WebSocket por página (`/ws/pages/<id>`) autenticado con la cookie de sesión; se comprueba el
  nivel efectivo en la página al conectar, en cada bloqueo y en cada latido (cada 15 s). Quien
  solo puede ver o comentar se conecta y ve los cambios, pero no bloquea ni edita.
- Presencia: avatares con el nombre y color de quien está viendo la página, e indicador de
  conexión.
- Los cambios hechos por otros (crear, editar, mover o borrar bloques, cambiar tipo o
  propiedades, título, icono y portada) se aplican sin recargar, sin tocar el bloque que el usuario
  local está editando ni mover su cursor.
- **Bloqueo por bloque (estilo hoja de cálculo)**: al enfocar un bloque se pide un bloqueo
  exclusivo por **pestaña**. Los demás ven el bloque dentro de un cuadro de 2 px del color del
  editor, con una bandera con su nombre en la esquina superior izquierda («Tu otra pestaña» si es
  otra pestaña del mismo usuario); no pueden enfocarlo, seleccionarlo ni modificarlo (un clic
  muestra un aviso). El editor ve su propio bloque con un cuadro suave de su color. Cada pestaña
  recibe un color distinto dentro de la página. El bloqueo se suelta al salir del bloque (tras
  guardar), al desconectarse o tras 30 s sin actividad. La API REST responde **409** si se
  intenta editar, mover o borrar un bloque (o un bloque con hijos) bloqueado por otra pestaña; el
  titular se identifica con la cabecera `X-Client-Id` (y el mismo usuario).
- **Bloqueo del título**: el título de la página usa el mismo mecanismo (clave reservada
  `"title"`). Mientras alguien lo enfoca o escribe, los demás (incluida otra pestaña del mismo
  usuario) lo ven en un cuadro de su color con la bandera con su nombre, y el campo queda inerte
  (no enfocable ni seleccionable; un clic muestra el aviso). Se suelta al salir del campo o con
  Enter (guardando antes lo pendiente), al desconectarse o tras 30 s sin actividad. Un `PATCH`
  con `title` de otra pestaña/usuario recibe **409** (`/api/pages/{id}` y `/api/rows/{id}`); el
  icono y la portada no quedan bloqueados. Solo los editores pueden bloquearlo.
- Reconexión automática con espera exponencial; al reconectar se vuelve a pedir el bloqueo y se
  resincroniza la página. Si el WebSocket cae, la edición sigue guardándose por REST.

**Páginas**
- Páginas anidadas con árbol plegable en la barra lateral.
- Icono (emoji), portada (color), título editable. Las páginas y bases de datos nuevas se crean
  con título vacío (solo se ve el placeholder «Sin título») y el título se puede borrar por completo.
- Favoritos, duplicar, mover a otra página, copiar enlace (URL limpia, ver *Rutas y enlaces*).
- Exportar a Markdown.
- Papelera: enviar, restaurar y eliminar definitivamente (las subpáginas viajan con su padre).
- Comentarios por página.

**Editor de bloques**
- Texto, títulos 1-3, listas con viñetas, numeradas y de tareas, alternar (desplegable),
  cita, aviso (callout), código con resaltado de lenguaje, divisor, imagen, archivo,
  marcador web, subpágina y base de datos en línea.
- Comando `/` con búsqueda, y atajos Markdown (`# `, `- `, `1. `, `[] `, `> `, ` ``` `, `---`).
- Enter divide el bloque, Backspace une con el anterior o elimina, Tab/Shift+Tab
  indentan y desindentan.
- Bloques de subpágina/base de datos: Backspace al inicio del bloque siguiente los selecciona y
  Backspace/Supr los elimina (también «Eliminar» en el menú del tirador). La página o base de
  datos hija va a la **papelera** (restaurable), salvo que otro bloque siga apuntando a ella.
- Barra de formato sobre la selección: negrita, cursiva, subrayado, tachado, código, enlace y
  **color** (botón «A»): color de texto y de fondo (por defecto, gris, marrón, naranja, amarillo,
  verde, azul, morado, rosa, rojo) y «Restablecer». Se guarda como `<span class="c-red">` /
  `<span class="bg-yellow">` (clases, nunca estilos inline); texto y fondo se combinan en el mismo
  `<span>`, reaplicar reemplaza el color anterior (no anida) y se deshace con Ctrl+Z. Colores con
  variables CSS propias para tema claro y oscuro.
- **Color de bloque**: en el menú del tirador, «Color» (texto y fondo del bloque completo) para
  texto, títulos, listas, tareas, alternar, cita y aviso. Se guarda en `props.color` / `props.bg`
  (validado en el servidor; un valor fuera de la lista responde 422; en código, imagen, divisor y
  demás tipos se descarta) y se conserva al convertir entre tipos de texto.
- **Menciones de página**: `@` al inicio de palabra o `[[` abre un menú con las páginas del
  espacio (sin archivadas ni filas; hasta 8, filtra mientras se escribe, ↑/↓, Enter/Tab, Esc). No se
  abre en bloques de código ni en el título. Inserta `<a class="mention" data-page-id="<uuid>"
  href="#/p/<uuid>">📄 Título</a>`, atómica (no editable por dentro; Retroceso detrás o Supr
  delante la borra entera). Clic navega dentro de la app (también en solo lectura) y Ctrl+clic
  abre otra pestaña con la ruta limpia (el `href` guardado no cambia). Al pintar, el título e icono se resuelven desde la lista de páginas cargada
  (sin reescribir el HTML guardado): si la página se renombra la mención se ve actualizada, y si
  está en la papelera, borrada o no es accesible se muestra «Página no disponible» atenuada y
  tachada. Al exportar a Markdown queda `[Título](#/p/<uuid>)` y su texto es buscable.
- Reordenar arrastrando el tirador `⋮⋮`, o con el menú (subir, bajar, duplicar,
  convertir en, eliminar).
- Sanitizado en el servidor: el HTML permitido es una lista blanca y las URL solo pueden ser
  `http(s)://`, `mailto:` o archivos propios. En `<span>` solo se admite `class` con un color de
  texto (`c-*`) y uno de fondo (`bg-*`) de la lista blanca; `<a class="mention">` solo pasa si
  `data-page-id` es un UUID y `href` es exactamente `#/p/<ese uuid>` (cualquier otro atributo se
  descarta y, si no cumple, queda solo el texto). La exportación a Markdown ignora los colores.

**Bases de datos**
- Propiedades: texto, número, selección, selección múltiple, fecha, casilla, URL, correo,
  fecha de creación y última edición.
- Vistas: tabla, tablero (agrupa por selección y permite arrastrar tarjetas), lista y galería.
- Filtros y orden aplicados en el servidor, por vista.
- Crear, renombrar, ocultar y eliminar propiedades; editar opciones de selección.
- Cada fila es una página con su propio contenido y un panel de propiedades.

**Otras**
- Búsqueda global con `Ctrl+K` (páginas, **secciones** y contenido, incluidas las filas de bases de datos):
  - **Categorías** con encabezado y contador: **Páginas** (títulos de páginas, bases de datos y filas, con su ruta
    «Raíz › … › Padre», «editado hace X» y ★ si es favorita), **Secciones** (bloques de título H1/H2/H3 y alternar
    cuyo texto coincide, con icono de nivel y la ruta «📗 Página › Sección superior») y **Contenido** (fragmento
    del bloque con su sección superior). Enter abre la página y hace scroll al bloque con un destello (si estaba
    dentro de un alternar cerrado se despliega solo en la vista). «Ver más» amplía cada categoría (de 25 en 25).
  - Sin escribir nada muestra **Recientes** (8 páginas editadas más recientemente) y **Favoritos** (5).
  - **Filtros**: chips «Todo · Páginas · Secciones · Contenido» (clic, `Tab`/`Shift+Tab` desde el input o ←/→
    sobre los chips; el último filtro se recuerda en la pestaña). Con una página abierta, «**En esta página**»
    (`Alt+P`) limita a sus secciones y contenido; con el input vacío muestra el índice de títulos de la página.
  - **Consulta**: varias palabras = todas deben aparecer (en cualquier orden) en el mismo título o bloque;
    `"frase exacta"` entre comillas; prefijo `#` = solo secciones; prefijo `/` = solo páginas. Las palabras de una
    letra se ignoran si hay otras más largas. Ignora mayúsculas y acentos (`cafe` encuentra `CAFÉ`; la `ñ` se
    mantiene como letra distinta); `%`, `_` y el resto de símbolos son literales. Mínimo 2 caracteres, máximo 100.
  - **Relevancia** de títulos (páginas y secciones): título exacto > empieza por > alguna palabra empieza por cada
    término > contiene > coincidencia aproximada; en empate, favoritos primero y luego lo más reciente. En
    contenido, primero los bloques con la consulta seguida. **Erratas** en títulos de página: distancia de edición
    ≤ 1 (incluida la transposición) para términos de ≥ 4 letras, evaluada en Python sobre los 2000 títulos más
    recientes; esos resultados van al final con la etiqueta «coincidencia aproximada».
  - Se busca sobre el **texto plano** de cada bloque (párrafos, títulos, listas, tareas, alternar, cita, aviso,
    código, pie de imagen, nombre de archivo y URL de marcador): no coincide con etiquetas ni atributos HTML
    (`href`, `<b>`…), pero sí con el texto visible de enlaces y menciones. Se excluyen las archivadas y solo se busca
    en el espacio de trabajo del que eres miembro.
  - Teclado: ↑/↓ recorren todas las categorías, Enter abre, `Ctrl/Cmd+Enter` (o clic con Ctrl / botón central)
    abre en pestaña nueva con `/p/<slug>-<página>?b=<bloque>` (la SPA salta al bloque y deja la URL sin `?b=`),
    `Esc` cierra. Todas las palabras se resaltan con `<mark>` creado con `textContent`; accesible con
    `role=combobox/listbox/option`, `aria-selected`, `aria-activedescendant` y el contador en `aria-live`.
  - Rendimiento: prefiltro en SQL con expresiones regulares (`~*`) derivadas de la misma tabla de plegado que usa
    Python (sin `translate()` sobre todo el texto ni extensiones), validación y fragmentos en Python, y hasta 2000
    bloques candidatos por categoría (si se alcanza, el total se muestra como «2000+»). Con 2000 páginas y 20 000
    bloques responde en ~30–260 ms.
  - API (contrato **v2**): `GET /api/workspaces/{id}/search?q=…&type=all|pages|sections|content&page_id=…&limit=1..50&offset=0..1000`
    ```
    {version: 2, mode: "search" | "recent" | "outline",
     query: {q, type, operator: "#" | "/" | null, page_id, phrases, words, too_short},
     pages:    [{id, kind, title, icon, parent_id, parent_title, path: [{id, title, icon, kind}], updated_at,
                 is_favorite, match: "exact|prefix|word_prefix|contains|fuzzy", fuzzy, title_segments}],
     sections: [{block_id, page_id, page_title, page_icon, page_kind, path, updated_at, is_favorite,
                 kind: "heading" | "toggle", block_type, level: 1|2|3|null, text, text_segments,
                 heading_path: [{block_id, text, level, kind}], match}],
     content:  [{block_id, page_id, page_title, page_icon, page_kind, path, updated_at, is_favorite, block_type,
                 snippet: {before, match, after, segments}, heading_path}],
     recent: [...], favorites: [...],          // páginas (como en pages, sin match); solo en mode "recent"
     totals: {pages, sections, content}, has_more: {...}, capped: {...}, limits: {...}, offset}
    ```
    `*_segments` / `snippet.segments` son trozos `[{text, hit}]` de texto plano (sin índices, así no hay
    desajustes con emojis); `path` son los ancestros de la página (raíz primero). Con `q` de menos de 2 caracteres
    devuelve `mode: "recent"` (o `mode: "outline"` con `page_id`: los títulos de esa página en orden). Por defecto
    `limit` es 10 páginas, 10 secciones y 15 bloques de contenido; `limit`/`offset` se aplican a cada categoría pedida
    (para «Ver más», pedir una sola con `type`). `page_id` debe ser una página no archivada del espacio (si no, 404).
- **Importar desde Notion** (botón «📥 Importar» en la parte inferior de la barra lateral; solo propietario y
  editor, para lectores aparece deshabilitado). En Notion: `⋯ → Exportar`, formato **Markdown y CSV**, **HTML** o
  **PDF**, con «Incluir subpáginas». Se sube el `.zip` tal cual (también ZIP con `Export-…-Part-N.zip` dentro) o un
  archivo suelto `.md`, `.csv`, `.html`/`.htm` o `.pdf` (selector o arrastrar y soltar, con barra de progreso).
  - Todo se crea dentro de una página nueva **«Importado de Notion – <archivo>»**: nunca se modifica nada existente y
    se deshace enviando esa página a la papelera. Va en **una sola transacción** (si algo falla no queda nada a medias
    y se borran los adjuntos ya copiados). Al terminar muestra «N páginas, M bases de datos, K archivos/imágenes,
    X avisos» y abre la contenedora.
  - Árbol: «Título &lt;32 hex&gt;.md|.html» + carpeta homónima con los hijos; el título se limpia del hash; hijos en
    orden alfabético; cada subpágina aparece como bloque de subpágina en su padre. Los enlaces internos relativos
    (con `%20` y hash) se convierten en **menciones** con el UUID nuevo; si el destino no está en el ZIP queda texto
    plano y un aviso. Si hay `.md` y `.html` de la misma página se usa el `.md`.
  - **Markdown y HTML** (mejor fidelidad): títulos (`####`+ → título 3), párrafos, listas con viñetas/numeradas
    anidadas, tareas, citas, avisos (`<aside>` / `figure.callout`, con su emoji), alternar (`<details>`), código con
    lenguaje (desconocido → texto plano), divisores, imágenes y adjuntos (copiados a `uploads/`), enlace solo en su
    línea → marcador web, negrita/cursiva/tachado/código/enlaces `http(s)`/`mailto`; en HTML también colores de
    texto/fondo y de bloque de Notion (mapeados a las clases `c-*`/`bg-*`), iconos de página y tablas de propiedades.
  - **Tablas**: no existe bloque tabla, así que una tabla Markdown o una tabla HTML con encabezado se convierte en una
    **base de datos en línea hija** (con tipos inferidos) y en su lugar queda el bloque de subpágina. Una tabla HTML
    sin encabezado se conserva como texto (celdas separadas por «|»).
  - **CSV** → base de datos: la primera columna es el título; tipos inferidos por columna (número, casilla `Yes/No`,
    fecha ISO / «January 5, 2024» / «5 de enero de 2024», URL, correo, selección o selección múltiple cuando hay
    pocas opciones repetidas, y texto en el resto); vista de tabla por defecto (y tablero si hay una selección). Se
    ignora `…_all.csv` si existe el CSV equivalente. Los `.md`/`.html` de las filas aportan su contenido; las líneas
    «Clave: valor» tras el título de una fila pasan a propiedades (en una página normal quedan como párrafos). Los
    enlaces a filas no se convierten en mención (las filas no son mencionables) y quedan como texto.
  - **PDF**: solo texto (pypdf, con tamaño y fuente de cada fragmento; nunca se ejecuta contenido activo). Título =
    línea con tamaño ≥ 1.15× el del cuerpo (la moda por caracteres) o toda en negrita, corta (≤ 100 caracteres, ≤ 2
    líneas, sin punto final) y del tamaño del cuerpo; los 3 tamaños mayores distintos → `heading_1/2/3` (más niveles →
    `heading_3`). Si el primer título coincide con el de la página no se repite. Sin variedad tipográfica (un solo
    tamaño y nada en negrita, p. ej. PDF sin información de fuente) se usa el respaldo anterior: línea aislada toda en
    mayúsculas = título. Los párrafos se reconstruyen por el interlineado (el guion de fin de línea se deshace solo si
    la siguiente empieza en minúscula); viñetas (`•◦▪-–*`) y numeración (`1.`, `1)`, `a)`) → listas, con un nivel de
    anidado si la sangría es clara. Se descartan los números de página y las cabeceras/pies repetidos en > 50 % de las
    páginas. Límites: tablas, código, columnas, imágenes y formato fino no se interpretan (texto como párrafos); una
    línea en negrita que parece título también lo será aunque sea un énfasis. Se avisa en el resumen y en la página.
    Máximo 300 páginas y 2 000 000 caracteres; PDF escaneado sin texto, cifrado o dañado →
    error claro. Dentro de un ZIP, los PDF enlazados desde una página son adjuntos y los demás se importan como páginas.
  - Seguridad y límites: el formato se detecta por la firma/extensión (no por el Content-Type); ZIP ≤ 5000 entradas,
    ≤ 1 GB descomprimido, tasa de compresión ≤ 200:1, sin enlaces simbólicos, cifrado, rutas absolutas, `..` ni NUL;
    se ignoran `__MACOSX` y ocultos; ZIP anidados como máximo 3 niveles. Las entradas nunca se escriben con su nombre
    (archivos temporales numerados que se borran siempre). Adjuntos ≤ `MAX_UPLOAD_MB`, extensiones peligrosas
    (`.html`, `.svg`, `.js`, `.exe`…) omitidas con aviso. Todo el HTML pasa por el parser propio, `sanitize_html` y
    `clean_block` (nunca se ejecuta HTML crudo); ≤ 5000 bloques por página y ≤ 20 niveles de anidación.
  - API: `POST /api/workspaces/{id}/import` (multipart, campo `file`) → `{root_id, root_title, pages, databases, rows,
    files, formats, warning_count, warnings}`. 403 lector, 404 espacio ajeno, 411/413 sin Content-Length o demasiado
    grande, 415 formato no soportado, 400/422 archivo inválido.
- Tema claro y oscuro.
- Los bloques de código se colorean con los colores de VS Code (Dark+ en modo oscuro, Light+
  en modo claro) mediante [highlight.js](https://highlightjs.org/) 11.11.1 (licencia BSD-3-Clause),
  incluido en local en `app/static/vendor/` (sin CDN); el contenido se sigue guardando como texto plano.
- Archivos subidos protegidos por sesión.

## Rutas y enlaces

La SPA usa rutas limpias con la History API (antes eran `#/p/<uuid>`):

| Ruta | Qué abre |
|------|----------|
| `/` | Inicio: redirige (con `replaceState`) a la primera página del espacio |
| `/p/<slug>-<uuid32>` | Una página, p. ej. `/p/mi-plan-de-trabajo-3f2a9c1e5b7d4a8f9e0b1c2d3e4f5a6b` |
| `/p/<slug>-<uuid32>?b=<bloque>` | Página + salto al bloque (búsqueda con `Ctrl/Cmd+Enter`); luego la URL queda sin `?b=` |
| `/papelera` | Papelera |
| `/join/<token>` | Invitación (el token pasa a `sessionStorage` y la URL se limpia a `/`) |

- **Formato**: `slug` = título en minúsculas, sin acentos (`ñ`→`n`), solo `[a-z0-9-]`, máx. 60 caracteres
  (vacío → `sin-titulo`); `uuid32` = el UUID completo de la página sin guiones. Se eligió el UUID completo en
  lugar de un id corto: la resolución es inequívoca, no hace falta buscar prefijos en el servidor (sin colisiones
  ni enumeración de ids) y la página se pide a `/api/pages/<uuid>` con los mismos permisos y el **404 uniforme**
  de siempre. El slug es decorativo: una URL con un título viejo sigue abriendo la página (el id manda) y el
  cliente la reemplaza por la canónica. Al renombrar, la URL y el título de la pestaña (`<icono> <título> · Note`;
  `Note` en inicio, papelera y «no encontrada») se actualizan sin recargar. Una ruta `/p/…` sin un id válido
  (p. ej. truncada) muestra «Página no encontrada».
- **Servidor**: `/p/{path}` y `/papelera` devuelven `index.html` con `Cache-Control: no-store` (como `/` y
  `/join/<token>`); no consultan nada. `/api`, `/static` y `/ws` no se capturan (un `/api` o `/static`
  inexistente sigue en 404). El HTML usa rutas absolutas `/static/…`, así que F5 y «abrir en pestaña nueva»
  funcionan en cualquier ruta; el WebSocket sigue en `/ws/pages/<uuid>` y su comprobación de origen no depende
  de la ruta.
- **Cliente** (`static/js/router.js`): `pagePath()`, `parsePath()`, `navigate()` (pushState/replaceState),
  `popstate` (atrás/adelante) y un interceptor de clics que solo trata enlaces del mismo origen que sean rutas de
  la app (o un hash antiguo `#/…`); los externos, `/api`, `/static`, `/join`, `target`, `download` y los clics con
  Ctrl/Cmd/Mayús/Alt o botón central siguen su curso normal (sin open redirect). La barra lateral, las migas y su
  menú «…» son `<a href>` reales: clic normal = SPA, Ctrl/Cmd+clic o clic central = pestaña nueva; el menú
  contextual de la barra lateral añade «Abrir en una pestaña nueva».
- **Compatibilidad**: los enlaces antiguos `#/p/<uuid>`, `#/p/<uuid>?b=<bloque>` y `#/trash` siguen funcionando
  (al cargar o al cambiar el hash se convierten con `replaceState` en la ruta limpia). Las menciones guardadas
  conservan exactamente `href="#/p/<uuid>"` (formato que exige el sanitizador); el clic lo resuelve la SPA y
  Ctrl+clic abre la ruta limpia. «Copiar enlace» copia la URL limpia absoluta (`origin` + ruta). La exportación a
  Markdown mantiene los enlaces internos como `[Título](#/p/<uuid>)` (son relativos al documento exportado, no a
  una instancia concreta).
- **Migas** (barra superior): «Espacio › Padre › Página» con icono; cada antecesor es un enlace y la página
  actual va en negrita, sin enlace y con `aria-current="page"` (`<nav aria-label="Ruta">`). Con 3 o más
  antecesores los intermedios se colapsan en «…» con un menú (teclado: ↑/↓, Esc). Los antecesores sin acceso se
  muestran «…» sin título ni enlace (y deshabilitados en el menú). En una fila de base de datos se ve
  «Base de datos › Fila». Cada segmento se trunca con elipsis y lleva `title` con el nombre completo; en
  pantallas de 640 px o menos solo queda «… › Página» y el menú lista toda la ruta.

## Permisos por página

Además del rol en el espacio (propietario, editor, lector), cada página puede tener un **nivel
propio** por miembro. Se gestiona en **Compartir → Esta página** (botón de la barra superior de cada
página o *Compartir…* en el menú de la barra lateral); la pestaña **Espacio de trabajo** del mismo
diálogo mantiene los miembros y el enlace de invitación.

**Niveles**: `none` (Sin acceso) · `view` (Solo ver) · `comment` (Comentar: ver y comentar) ·
`edit` (Editar). En el selector, *Heredar* quita el nivel propio.

**Nivel efectivo** de un usuario en una página (calculado con una CTE recursiva de antecesores en
`app/permissions.py`, una sola consulta por comprobación; los listados calculan todo el espacio con
una CTE descendente):

1. El **propietario** del espacio siempre tiene `edit` y es el **único que gestiona** permisos; no se
   le puede restringir.
2. Si la página tiene un nivel propio para el usuario, ese.
3. Si no, el de la página antecesora más cercana con nivel propio (herencia hasta la raíz). Las
   **filas de una base de datos heredan de su base** (no admiten nivel propio).
4. Si no hay ninguno, el rol del espacio: editor → `edit`, lector → `comment` (ve y comenta, como antes).

Un nivel propio puede **restringir** (un editor con *Solo ver* o *Sin acceso*) o **ampliar** (un lector
con *Editar* en una página y sus descendientes; ahí puede crear subpáginas, pero no en el nivel
superior del espacio, que sigue rigiéndose por el rol). Sin permisos propios todo funciona igual que
antes: el lector del espacio ve y comenta; *Solo ver* explícito le quita comentar.

**Reglas**
- `none` → **404 «Página no encontrada»** en todas las rutas (nunca 403, para no revelar que existe):
  página, bloques, comentarios, exportación, favoritos, duplicar, permisos, base de datos y filas,
  búsqueda acotada y WebSocket (cierre 4404). Con acceso pero nivel insuficiente → 403.
- **Listado** (`GET /api/workspaces/{id}/pages`): solo páginas visibles, con `level` y
  `custom_permissions`. Si una página visible cuelga de otra sin acceso se devuelve con
  `parent_id: null` y `shared: true` y la barra lateral la muestra en **«Compartido contigo»**.
- **Breadcrumbs** (página y búsqueda): los antecesores sin acceso se muestran como «…» sin id ni
  título; el `parent_id` de la página se oculta si el padre no es visible.
- **Búsqueda**: solo páginas, secciones y contenido con acceso (también recientes y favoritos); el
  texto de menciones a páginas sin acceso no es buscable ni aparece en secciones, fragmentos, índice
  («En esta página») ni en `heading_path`.
- Subpáginas y menciones a páginas sin acceso no revelan su título al abrir la página padre ni en
  la exportación Markdown (se muestran como «Página no disponible» / «📄 Página»).
- **Mover** exige `edit` en la página y en el destino (el nivel superior exige ser editor del espacio).
  Al mover, la página **hereda del nuevo padre salvo sus permisos propios** (que viajan con ella y
  con su subárbol). Mover nunca puede **ampliar** el acceso de otro miembro: si alguien ganaría nivel,
  solo el propietario puede hacerlo (403 para el resto). Mover a una zona restringida sí se permite.
- **Duplicar** exige `view` en el origen y `edit` donde queda la copia. La copia hereda del padre y
  **no copia ampliaciones**; las restricciones del original se conservan como niveles propios de la
  copia para quien heredaría más, así una copia nunca es más visible que el original.
- **Archivar, restaurar y eliminar** exigen `edit` en todo el subárbol (el propietario siempre puede).
- **Papelera = solo lectura**: en una página archivada (ella o un antecesor) ninguna escritura está
  permitida —bloques, título/icono/portada, comentarios, filas y definición de la base de datos,
  subpáginas, mover a ella como destino, duplicar ni permisos— y responde **409 «La página está en la
  papelera»**. Solo restaurar y eliminar definitivamente. `GET` devuelve `can_write`, `can_comment` y
  `can_manage` en `false` y `can_restore: true` si se puede restaurar; el socket entra sin poder bloquear.
  Borrar un bloque de subpágina solo archiva la subpágina si se puede editar entera.
- **Papelera**: solo muestra lo que el usuario puede ver; restaurar/eliminar requiere `edit`.
- **Importar** crea la contenedora en el nivel superior (rol editor del espacio); lo importado hereda
  de ella. Los **enlaces de invitación** siguen dando un rol de espacio.
- Quitar a un miembro del espacio borra sus permisos de página en ese espacio.
- **Tiempo real**: al cambiar permisos, mover una página o cambiar/quitar un miembro se reevalúan
  al momento los sockets abiertos de las páginas afectadas: reciben `permissions_changed`
  (`level`, `can_write`, `can_comment`) y la interfaz se recarga en solo lectura o comentarios; si el
  nivel pasa a `none` se cierra con 4404 y la pestaña avisa «Ya no tienes acceso a esta página» y
  vuelve al inicio. Los demás sockets del usuario en el espacio reciben `permissions_changed` con
  `page_affected: false` para recargar la barra lateral. El latido de 15 s también reevalúa el nivel.

**Interfaz**: candado 🔒 en la barra lateral (y en *Compartir*) para páginas con permisos propios;
etiqueta «Solo lectura» / «Comentarios» en la barra superior cuando el nivel es menor que *Editar*;
título, icono, portada, bloques, «Nueva subpágina», «Mover a…» (solo destinos editables) y
duplicar/papelera deshabilitados según el nivel. *Esta página* lista a cada miembro con su nivel
efectivo y su origen («Permiso propio», «Heredado de «X»», «Según su rol», «Propietario»), avisa si
la página está **restringida** y ofrece **Restablecer a heredado**. Quien no es propietario solo ve
su propio nivel y una nota.

**API** (todas responden 404 si no tienes acceso a la página):

| Método y ruta | Quién | Efecto |
|---|---|---|
| `GET /api/pages/{id}/permissions` | cualquier miembro con acceso | Propietario: todos los miembros con `level`, `source` (`owner`/`own`/`inherited`/`workspace`), `inherited_from`, `explicit`, `restricted`, `own_permissions`. Resto: solo su fila. |
| `PUT /api/pages/{id}/permissions/{user_id}` `{"level": "none\|view\|comment\|edit"}` | propietario | Crea/actualiza el nivel propio (guarda `granted_by`). |
| `DELETE /api/pages/{id}/permissions/{user_id}` | propietario | Quita el nivel propio: vuelve a heredar. |
| `POST /api/pages/{id}/permissions/reset` | propietario | Quita todos los niveles propios de la página. |

Errores: 403 si no eres el propietario, 404 si `user_id` no es miembro (o no es un UUID), 400 al
tocar al propietario o a una fila de base de datos, 422 nivel inválido. `GET /api/pages/{id}`
devuelve además `level`, `can_write`, `can_comment`, `can_manage` y `can_restore`.

**Limitaciones**
- **Archivos adjuntos**: `/api/files/<nombre>` solo exige sesión. Quien tenga la URL de un adjunto
  (nombre aleatorio de 32 hex) puede descargarlo aunque no tenga acceso a la página que lo contiene.
  Tampoco `/api/uploads` está ligado a una página.
- Las difusiones en vivo se **redactan por receptor**: `block_upsert` (subpáginas y menciones),
  `block_delete` (`archived_pages`), `page_update` (`parent_id`) y el estado del bloque en
  `lock_result`, igual que las respuestas REST de bloques y de `PATCH /api/pages/{id}`. Las menciones
  ocultas conservan el UUID en `data-page-id` (sin título) para que la mención sobreviva si alguien
  sin acceso edita ese bloque; con ese id solo se obtiene 404. Si alguien sin acceso edita un bloque
  con una mención oculta, la copia guardada del texto pasa a «📄 Página» (quien tiene acceso sigue
  viendo el título real, que se resuelve en vivo).
- Solo el propietario gestiona permisos (no hay «puede compartir»). No hay grupos ni permisos para
  invitados externos al espacio.

## Protocolo de colaboración

Mensajes JSON de texto (máx. 4 KB por mensaje del cliente; `--ws-max-size 65536` en uvicorn).

- Cliente → servidor: `lock`, `unlock` y `touch` (`{"type": ..., "block_id": "<uuid>"}`, o
  `"block_id": "title"` para el título de la página; `touch` renueva el bloqueo mientras se
  escribe) y `ping`.
- Servidor → cliente: `welcome` (conexión, usuario, color, `can_write`, `level`), `presence`, `locks`
  (lista completa de bloqueos de la página), `lock_result` (si se deniega incluye quién lo tiene
  y el estado actual del bloque, o el título guardado), `block_upsert`, `block_delete` (con
  `archived_pages` si se archivó una subpágina), `page_update`, `page_reload`,
  `permissions_changed` (ver *Permisos por página*), `pong` (con `can_write` y `level`) y `error`.
  Cierre 4404 = sin acceso a la página.
- Endpoints REST nuevos: `GET/POST/DELETE /api/workspaces/{id}/invite-link`,
  `GET /api/invites/{token}` (público, datos mínimos) y `POST /api/invites/{token}/accept`.
- Las peticiones REST envían `X-Client-Id` (uno por pestaña) para no reenviar a esa pestaña
  su propio cambio.

## Limitaciones conocidas

- La colaboración en tiempo real guarda salas y bloqueos **en memoria del proceso**: la aplicación
  debe ejecutarse con **un único worker** de uvicorn (así está en el `Dockerfile`). Con varios
  workers o réplicas haría falta un bus compartido (p. ej. Redis/PostgreSQL `LISTEN/NOTIFY`).
- No hay edición simultánea del mismo bloque (se evita con el bloqueo); no se usa CRDT/OT.
- El bloqueo distingue pestañas (conexiones): dos pestañas del mismo usuario también se bloquean entre sí. Las peticiones REST sin `X-Client-Id` (clientes que no son la web) solo se distinguen por usuario.
- El título se bloquea como un bloque más; el título de las filas editado desde la tabla de la
  base de datos no muestra la bandera (allí solo se valida en el servidor con 409).
- Si a alguien le quitan el acceso desde *Compartir* o *Miembros*, su WebSocket se cierra al momento; en
  cualquier otro caso, en el siguiente latido (≤ 15 s).
- Las bases de datos (filas y vistas) no se sincronizan en tiempo real; sí los bloques de las filas.
- Las menciones resuelven título e icono con la lista de páginas de la pestaña: si otra persona
  renombra la página enlazada mientras tienes abierta la que la menciona, la mención se actualiza
  cuando la pestaña refresca esa lista (abrir la página enlazada, crear/mover páginas o recargar). Solo se pueden mencionar páginas y bases de
  datos de la barra lateral (no filas de bases de datos).
- Importación desde Notion: no trae comentarios, permisos, orden manual (se ordena alfabéticamente), bases de datos
  vinculadas ni propiedades de persona, relación, fórmula o archivo (quedan como texto); las tablas pasan a bases de
  datos en línea y el PDF solo aporta texto, títulos y listas (sin imágenes ni tablas).
- Sin vista de calendario ni de cronología.
- Sin compartir en web pública (los enlaces de invitación requieren cuenta).
- Sin historial de versiones de páginas.
- Permisos por página: ver sus limitaciones en *Permisos por página* (adjuntos accesibles con la URL).
- La interfaz está pensada para escritorio; en móvil la barra lateral se oculta.

## Estructura

```
app/
  main.py          aplicación FastAPI
  config.py        variables de entorno y conexión
  db.py            pool de conexiones y creación del esquema
  schema.sql       tablas
  deps.py          sesión y comprobación de acceso (page_access usa permissions.py)
  permissions.py   permisos por página: nivel efectivo (CTE de antecesores), mapa del espacio, breadcrumbs y redacción
  access_sync.py   reevaluación de los WebSocket abiertos al cambiar permisos
  realtime.py      salas WebSocket en memoria, presencia y bloqueos por bloque y del título
  services.py      reglas de negocio (posiciones, duplicado, filtros, Markdown)
  search.py        motor de búsqueda (consulta, plegado, relevancia, erratas, secciones, fragmentos)
  sanitizer.py     lista blanca de HTML
  importer/        importación desde Notion: archive (ZIP seguro), markdown, htmlconv, tables (CSV/tipos), pdf, builder (árbol y escritura)
  routes/          endpoints: auth, workspaces, invites, pages, permissions, blocks, databases, files, imports, realtime (WebSocket)
  static/          interfaz (index.html, css, js/ con app, router, editor, collab, database, importer, ui, api)
tests/smoke_test.py
tests/router_test.mjs
```
