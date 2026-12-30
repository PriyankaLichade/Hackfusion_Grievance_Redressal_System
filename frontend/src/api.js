const API = import.meta.env.VITE_API_URL || "http://localhost:8000";

function token() {
  return localStorage.getItem("janseva_token");
}

export async function api(path, options = {}) {
  const isFormData = options.body instanceof FormData;
  const headers = isFormData ? { ...(options.headers || {}) } : { "Content-Type": "application/json", ...(options.headers || {}) };
  if (token()) headers.Authorization = `Bearer ${token()}`;
  const response = await fetch(`${API}${path}`, { ...options, headers });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || "Request failed.");
  return data;
}

export async function downloadAttachment(attachmentId) {
  const response = await fetch(`${API}/attachments/${attachmentId}`, {
    headers: { Authorization: `Bearer ${token()}` },
  });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(data.detail || "Attachment download failed.");
  }
  return response.blob();
}

export function saveSession(data, role) {
  localStorage.setItem("janseva_token", data.token);
  localStorage.setItem("janseva_role", role);
  localStorage.setItem("janseva_name", data.name || "");
}

export function clearSession() {
  localStorage.removeItem("janseva_token");
  localStorage.removeItem("janseva_role");
  localStorage.removeItem("janseva_name");
}
