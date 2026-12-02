// Diálogo «Importar desde Notion»: selector/arrastrar-soltar, progreso de subida y resumen.
import { CLIENT_ID } from "./api.js";
import { el, openModal, closeModal } from "./ui.js";
import { navigate, pagePath } from "./router.js";

const ACCEPT = ".zip,.md,.markdown,.csv,.html,.htm,.pdf";
const EXTENSIONS = ACCEPT.split(",");
const DEFAULT_MAX_MB = 200;

function formatSize(bytes) {
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  return `${Math.max(1, Math.round(bytes / 1024))} KB`;
}

function plural(n, one, many) {
  return `${n} ${n === 1 ? one : many}`;
}

function upload(workspaceId, file, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `/api/workspaces/${workspaceId}/import`);
    xhr.withCredentials = true;
    xhr.setRequestHeader("X-Client-Id", CLIENT_ID);
    xhr.responseType = "json";
    xhr.upload.onprogress = (event) => event.lengthComputable && onProgress(event.loaded / event.total);
    xhr.upload.onload = () => onProgress(1);
    xhr.onload = () => {
      const data = xhr.response;
      if (xhr.status >= 200 && xhr.status < 300) return resolve(data);
      const detail = data && typeof data.detail === "string" ? data.detail : `Error ${xhr.status}`;
      reject(new Error(detail));
    };
    xhr.onerror = () => reject(new Error("No se pudo conectar con el servidor"));
    const form = new FormData();
    form.append("file", file);
    xhr.send(form);
  });
}

export function openImportDialog({ workspaceId, canWrite, onImported }) {
  let busy = false;
  const input = el("input", { type: "file", accept: ACCEPT, class: "import-input", id: "import-file" });
  const fileLabel = el("div", { class: "import-file muted small" }, "Ningún archivo seleccionado");
  const bar = el("div", { class: "import-bar-fill" });
  const progress = el("div", { class: "import-progress", hidden: true }, el("div", { class: "import-bar" }, bar), el("div", { class: "import-status small muted" }));
  const status = progress.querySelector(".import-status");
  const result = el("div", { class: "import-result" });
  const drop = el(
    "label",
    { class: "import-drop", for: "import-file", tabindex: "0" },
    el("div", { class: "import-drop-icon" }, "📥"),
    el("div", {}, el("b", {}, "Arrastra aquí el archivo"), " o haz clic para elegirlo"),
    el("div", { class: "small muted" }, `.zip de Notion, .md, .csv, .html o .pdf · máx. ${DEFAULT_MAX_MB} MB`),
    input,
  );

  const setProgress = (fraction, text) => {
    progress.hidden = false;
    bar.classList.toggle("indeterminate", fraction === null);
    bar.style.width = fraction === null ? "100%" : `${Math.round(fraction * 100)}%`;
    status.textContent = text;
  };

  const showError = (message) => {
    result.replaceChildren(el("div", { class: "import-error" }, `⚠️ ${message}`));
  };

  const start = async (file) => {
    if (busy || !file) return;
    const lower = file.name.toLowerCase();
    if (!EXTENSIONS.some((ext) => lower.endsWith(ext))) {
      showError("Formato no soportado: elige un .zip exportado de Notion o un archivo .md, .csv, .html o .pdf");
      return;
    }
    if (file.size > DEFAULT_MAX_MB * 1024 * 1024) {
      showError(`El archivo pesa ${formatSize(file.size)} y supera el máximo de ${DEFAULT_MAX_MB} MB`);
      return;
    }
    busy = true;
    drop.classList.add("disabled");
    input.disabled = true;
    fileLabel.textContent = `${file.name} · ${formatSize(file.size)}`;
    result.replaceChildren();
    setProgress(0, "Subiendo… 0 %");
    try {
      const summary = await upload(workspaceId, file, (fraction) => {
        if (fraction >= 1) setProgress(null, "Procesando la importación…");
        else setProgress(fraction, `Subiendo… ${Math.round(fraction * 100)} %`);
      });
      setProgress(1, "Importación completada");
      renderSummary(summary);
      await onImported?.(summary);
    } catch (err) {
      progress.hidden = true;
      showError(err.message);
    } finally {
      busy = false;
      drop.classList.remove("disabled");
      input.disabled = false;
      input.value = "";
    }
  };

  const renderSummary = (summary) => {
    const pages = summary.pages + summary.rows;
    const parts = [
      plural(pages, "página", "páginas"),
      plural(summary.databases, "base de datos", "bases de datos"),
      plural(summary.files, "archivo/imagen", "archivos/imágenes"),
      plural(summary.warning_count, "aviso", "avisos"),
    ];
    const warnings = summary.warnings?.length
      ? el(
          "details",
          { class: "import-warnings", open: summary.warnings.length <= 5 ? true : null },
          el("summary", {}, `Avisos (${summary.warning_count})`),
          el("ul", {}, ...summary.warnings.map((w) => el("li", {}, w))),
        )
      : null;
    result.replaceChildren(
      el(
        "div",
        { class: "import-summary" },
        el("div", { class: "import-summary-title" }, "✅ Importación completada"),
        el("div", { class: "import-counts" }, parts.join(" · ")),
        summary.rows ? el("div", { class: "small muted" }, `Incluye ${plural(summary.rows, "fila", "filas")} de bases de datos.`) : null,
        warnings,
        el("p", { class: "small muted" }, `Todo está dentro de «${summary.root_title}». Para deshacerlo, envía esa página a la papelera.`),
        el(
          "div",
          { class: "modal-actions" },
          el("button", { class: "btn", onclick: () => closeModal() }, "Cerrar"),
          el(
            "button",
            {
              class: "btn primary import-open",
              onclick: () => {
                closeModal();
                navigate(pagePath({ id: summary.root_id, title: summary.root_title }));
              },
            },
            "Abrir lo importado",
          ),
        ),
      ),
    );
  };

  input.addEventListener("change", () => start(input.files?.[0]));
  drop.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      input.click();
    }
  });
  for (const type of ["dragenter", "dragover"]) {
    drop.addEventListener(type, (event) => {
      event.preventDefault();
      if (!busy) drop.classList.add("over");
    });
  }
  for (const type of ["dragleave", "drop"]) {
    drop.addEventListener(type, (event) => {
      event.preventDefault();
      drop.classList.remove("over");
    });
  }
  drop.addEventListener("drop", (event) => start(event.dataTransfer?.files?.[0]));

  const help = el(
    "details",
    { class: "import-help" },
    el("summary", {}, "¿Cómo exporto desde Notion?"),
    el(
      "ol",
      {},
      el("li", {}, "En Notion abre la página (o el espacio) y pulsa ", el("b", {}, "⋯ → Exportar"), "."),
      el("li", {}, "Elige el formato ", el("b", {}, "Markdown y CSV"), ", ", el("b", {}, "HTML"), " o ", el("b", {}, "PDF"), "."),
      el("li", {}, "Activa ", el("b", {}, "Incluir subpáginas"), " y, si quieres las imágenes, «Incluir todo el contenido»."),
      el("li", {}, "Sube aquí el .zip descargado tal cual (no hace falta descomprimirlo)."),
    ),
  );
  const fidelity = el(
    "ul",
    { class: "import-formats small" },
    el("li", {}, el("b", {}, "Markdown y CSV / HTML:"), " la mejor fidelidad: subpáginas, listas, tareas, alternar, avisos, código, imágenes y bases de datos."),
    el("li", {}, el("b", {}, "CSV:"), " bases de datos (columnas con tipo inferido y filas)."),
    el("li", {}, el("b", {}, "PDF:"), " se conserva el texto, los títulos (detectados por tamaño de letra o negrita) y las listas con viñetas o numeración; se pierden las imágenes, las tablas y el formato fino."),
  );

  const content = canWrite
    ? el("div", { class: "import-dialog" }, el("p", { class: "muted small" }, "Se crea una página «Importado de Notion» con todo dentro; tus páginas actuales no se modifican."), fidelity, help, drop, fileLabel, progress, result)
    : el("div", { class: "import-dialog" }, el("p", { class: "muted" }, "Tienes permiso de solo lectura en este espacio: no puedes importar."));
  openModal({ title: "Importar desde Notion", content, width: 560, onClose: () => {} });
}
