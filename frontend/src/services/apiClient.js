const DEFAULT_TIMEOUT_MS = 25000;
const TOKEN_KEY = 'autodev_token';

export function getApiBase() {
  return (
    (typeof import.meta !== 'undefined' && import.meta.env?.VITE_API_URL) ||
    (typeof process !== 'undefined' && process.env?.REACT_APP_API_URL) ||
    'http://localhost:8000/api'
  ).replace(/\/+$/, '');
}

export const tokenStore = {
  get: () => localStorage.getItem(TOKEN_KEY),
  set: (token) => {
    if (token) localStorage.setItem(TOKEN_KEY, token);
  },
  clear: () => localStorage.removeItem(TOKEN_KEY),
};

let unauthorizedHandler = null;
export function setUnauthorizedHandler(fn) {
  unauthorizedHandler = fn;
}

export class ApiError extends Error {
  constructor(message, { status = 0, code = null, payload = null } = {}) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.payload = payload;
  }
}

function parseErrorDetail(payload, status) {
  if (!payload) return `HTTP ${status}`;
  if (typeof payload.detail === 'string') return payload.detail;
  if (Array.isArray(payload.detail)) {
    return payload.detail
      .map((item) => {
        if (typeof item === 'string') return item;
        const field = Array.isArray(item?.loc)
          ? item.loc.filter((p) => p !== 'body').join('.')
          : '';
        const msg = item?.msg || JSON.stringify(item);
        return field ? `${field}: ${msg}` : msg;
      })
      .join('; ');
  }
  if (payload.detail && typeof payload.detail === 'object') {
    return payload.detail.detail || payload.detail.message || JSON.stringify(payload.detail);
  }
  if (typeof payload.message === 'string') return payload.message;
  return `HTTP ${status}`;
}

export async function apiRequest(path, options = {}) {
  const {
    method = 'GET',
    body,
    headers = {},
    timeoutMs = DEFAULT_TIMEOUT_MS,
    signal,
    retries = method === 'GET' ? 1 : 0,
    skipAuthRedirect = false,
  } = options;

  const base = getApiBase();
  const url = path.startsWith('http') ? path : `${base}${path}`;

  let attempt = 0;
  while (true) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(new Error('Request timed out')), timeoutMs);
    const onAbort = () => controller.abort(signal.reason);
    if (signal) {
      if (signal.aborted) {
        clearTimeout(timer);
        throw new DOMException('Aborted', 'AbortError');
      }
      signal.addEventListener('abort', onAbort, { once: true });
    }

    try {
      const token = tokenStore.get();
      const reqHeaders = {
        ...(body && !(body instanceof FormData) && !(body instanceof URLSearchParams)
          ? { 'Content-Type': 'application/json' }
          : {}),
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
        ...headers,
      };

      const res = await fetch(url, {
        method,
        headers: reqHeaders,
        body,
        signal: controller.signal,
      });

      if (res.status === 401) {
        tokenStore.clear();
        if (!skipAuthRedirect && typeof unauthorizedHandler === 'function') {
          unauthorizedHandler();
        }
        const errPayload = await res.json().catch(() => null);
        throw new ApiError(parseErrorDetail(errPayload, 401), { status: 401, payload: errPayload });
      }

      if (!res.ok) {
        const errPayload = await res.json().catch(() => null);
        const err = new ApiError(parseErrorDetail(errPayload, res.status), {
          status: res.status,
          payload: errPayload,
        });
        if (attempt < retries && (res.status === 502 || res.status === 503 || res.status === 504)) {
          attempt += 1;
          await new Promise((r) => setTimeout(r, 350 * attempt));
          continue;
        }
        throw err;
      }

      if (res.status === 204) return null;
      const ct = res.headers.get('content-type') || '';
      if (ct.includes('application/json')) return res.json();
      return res.text();
    } catch (err) {
      if (err?.name === 'AbortError') throw err;
      if (err instanceof ApiError) throw err;
      if (attempt < retries) {
        attempt += 1;
        await new Promise((r) => setTimeout(r, 350 * attempt));
        continue;
      }
      throw new ApiError(err?.message || 'Network request failed', { status: 0 });
    } finally {
      clearTimeout(timer);
      if (signal) signal.removeEventListener('abort', onAbort);
    }
  }
}

export async function downloadAuthorizedBlob(path) {
  const base = getApiBase();
  const url = path.startsWith('http') ? path : `${base}${path}`;
  const token = tokenStore.get();
  const res = await fetch(url, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  });
  if (res.status === 401) {
    tokenStore.clear();
    if (typeof unauthorizedHandler === 'function') unauthorizedHandler();
    throw new ApiError('Session expired', { status: 401 });
  }
  if (!res.ok) {
    const errPayload = await res.json().catch(() => null);
    throw new ApiError(parseErrorDetail(errPayload, res.status), { status: res.status });
  }
  const blob = await res.blob();
  const disposition = res.headers.get('content-disposition') || '';
  const match = disposition.match(/filename="?([^";]+)"?/i);
  const sha256 = res.headers.get('x-bundle-sha256') || res.headers.get('x-package-sha256') || null;
  return {
    blob,
    filename: match ? match[1] : 'download.bin',
    sha256,
  };
}
