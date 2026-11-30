// Thin fetch wrapper. Every request carries a custom header; the server rejects state-changing requests without it.
export class ApiError extends Error {}

async function req(method, url, body, form) {
  const opts = { method, headers: { "X-Booth-Client": "web" } };
  if (form) opts.body = form;
  else if (body !== undefined) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
  let res;
  try { res = await fetch(url, opts); }
  catch (e) { throw new ApiError("Cannot reach Booth. Is the Booth window still open?"); }
  let data = null;
  const text = await res.text();
  try { data = text ? JSON.parse(text) : null; } catch (e) { data = null; }
  if (!res.ok) throw new ApiError((data && data.error) || `Request failed (${res.status}).`);
  return data;
}

export const api = {
  get: (u) => req("GET", u),
  post: (u, b) => req("POST", u, b === undefined ? {} : b),
  put: (u, b) => req("PUT", u, b),
  del: (u) => req("DELETE", u),
  upload: (u, form) => req("POST", u, undefined, form),
};

// Watch a render job: server-sent events, falling back to polling if the stream drops.
export function watchJob(id, onUpdate) {
  let closed = false, es = null, timer = null;
  const finish = (s) => s.status !== "queued" && s.status !== "running";
  const poll = async () => {
    if (closed) return;
    try { const s = await api.get(`/api/jobs/${id}`); onUpdate(s); if (finish(s)) return; } catch (e) { /* retry */ }
    timer = setTimeout(poll, 1000);
  };
  try {
    es = new EventSource(`/api/jobs/${id}/events`);
    es.onmessage = (ev) => {
      const s = JSON.parse(ev.data);
      onUpdate(s);
      if (finish(s)) { es.close(); closed = true; }
    };
    es.onerror = () => { if (es) es.close(); if (!closed) poll(); };
  } catch (e) { poll(); }
  return () => { closed = true; if (es) es.close(); if (timer) clearTimeout(timer); };
}
