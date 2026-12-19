// Access token lives strictly in module memory — never localStorage/sessionStorage/URL.
let accessToken = null;
let refreshInFlight = null;

export function getAccessToken() {
  return accessToken;
}

export function setAccessToken(token) {
  accessToken = token || null;
}

export function clearAccessToken() {
  accessToken = null;
}

export function newIdempotencyKey() {
  if (window.crypto && typeof window.crypto.randomUUID === "function") {
    return window.crypto.randomUUID();
  }
  return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (c) => {
    const r = (Math.random() * 16) | 0;
    const v = c === "x" ? r : (r & 0x3) | 0x8;
    return v.toString(16);
  });
}

export async function refreshSession() {
  if (refreshInFlight) {
    return refreshInFlight;
  }
  refreshInFlight = (async () => {
    try {
      const resp = await fetch("/api/v1/auth/refresh", {
        method: "POST",
        credentials: "include",
        headers: {
          "Content-Type": "application/json",
          "X-Requested-With": "AngadiSPA",
        },
      });
      if (!resp.ok) {
        clearAccessToken();
        return null;
      }
      const data = await resp.json();
      setAccessToken(data.access_token);
      return data;
    } catch {
      return null;
    } finally {
      refreshInFlight = null;
    }
  })();
  return refreshInFlight;
}

export async function apiRequest(path, options = {}, _retried = false) {
  const headers = {
    "Content-Type": "application/json",
    ...(options.headers || {}),
  };
  if (accessToken && !options.skipAuth) {
    headers.Authorization = `Bearer ${accessToken}`;
  }

  const resp = await fetch(`/api/v1${path}`, {
    method: options.method || "GET",
    credentials: "include",
    headers,
    body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
  });

  if (resp.status === 401 && !options.skipAuth && !_retried) {
    const refreshed = await refreshSession();
    if (refreshed && refreshed.access_token) {
      return apiRequest(path, options, true);
    }
  }

  if (resp.status === 204) {
    return null;
  }

  const contentType = resp.headers.get("Content-Type") || "";
  if (contentType.includes("application/json")) {
    const data = await resp.json();
    if (!resp.ok) {
      const errObj = (data && data.error) || {};
      const err = new Error(errObj.message || "Request failed.");
      err.code = errObj.code || "API_ERROR";
      err.status = resp.status;
      err.details = errObj.details || {};
      throw err;
    }
    return data;
  }

  if (!resp.ok) {
    const err = new Error(`Request failed (${resp.status}).`);
    err.status = resp.status;
    throw err;
  }
  return resp;
}

export async function downloadWithAuth(path, filename) {
  const headers = {};
  if (accessToken) {
    headers.Authorization = `Bearer ${accessToken}`;
  }
  let resp = await fetch(`/api/v1${path}`, { credentials: "include", headers });
  if (resp.status === 401) {
    const refreshed = await refreshSession();
    if (refreshed && refreshed.access_token) {
      headers.Authorization = `Bearer ${accessToken}`;
      resp = await fetch(`/api/v1${path}`, { credentials: "include", headers });
    }
  }
  if (!resp.ok) {
    throw new Error("Could not download file.");
  }
  const blob = await resp.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
