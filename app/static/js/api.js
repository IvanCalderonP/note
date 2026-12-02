export class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}

// Identifica esta pestaña: el servidor no le reenvía por WebSocket los cambios que ella misma hace.
export const CLIENT_ID = (crypto.randomUUID?.() || `${Date.now()}-${Math.random()}`).replace(/[^A-Za-z0-9_-]/g, "");

let unauthorizedHandler = () => {};

export function setUnauthorizedHandler(handler) {
  unauthorizedHandler = handler;
}

function extractMessage(data, status) {
  if (data && typeof data === "object" && data.detail) {
    if (typeof data.detail === "string") return data.detail;
    if (Array.isArray(data.detail)) {
      return data.detail.map((d) => `${d.loc?.at(-1) ?? ""}: ${d.msg}`).join("; ");
    }
  }
  return status === 404 ? "No encontrado" : `Error ${status}`;
}

export async function api(path, { method = "GET", body, form } = {}) {
  const init = { method, credentials: "same-origin", headers: { "X-Client-Id": CLIENT_ID } };
  if (form) {
    init.body = form;
  } else if (body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }

  let response;
  try {
    response = await fetch(`/api${path}`, init);
  } catch {
    throw new ApiError("No se pudo conectar con el servidor", 0);
  }

  const isJson = (response.headers.get("content-type") || "").includes("application/json");
  const data = isJson ? await response.json() : await response.text();

  if (!response.ok) {
    if (response.status === 401 && !path.startsWith("/auth/")) unauthorizedHandler();
    throw new ApiError(extractMessage(data, response.status), response.status);
  }
  return data;
}

export function uploadFile(file) {
  const form = new FormData();
  form.append("file", file);
  return api("/uploads", { method: "POST", form });
}
