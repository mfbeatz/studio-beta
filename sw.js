// MPC60 Studio, web version: the service worker. The pages ask "api/…" as they did the
// Studio's local server; here those requests go to the engine (the Pyodide worker of the
// main window) and its answer comes back. It also keeps the Studio's files, so that the
// Studio opens offline.
"use strict";
const VERSION = "20261215-081531";
const CACHE = "mpc60-studio-" + VERSION;
const SCOPE = new URL(self.registration.scope).pathname;        // "/" or "/some/path/"

self.addEventListener("install", ev => { self.skipWaiting(); });
self.addEventListener("activate", ev => ev.waitUntil((async () => {
  for (const k of await caches.keys()) if (k.startsWith("mpc60-studio-") && k !== CACHE) await caches.delete(k);
  await self.clients.claim();
})()));

// the line to the engine: a port handed over by the main window
let port = null, waiters = [], seq = 0;
const pending = new Map();
function setPort(p) {
  port = p;
  port.onmessage = ev => { const r = pending.get(ev.data.id); if (r) { pending.delete(ev.data.id); r(ev.data); } };
  for (const w of waiters) w(); waiters = [];
}
self.addEventListener("message", ev => {
  if (ev.data && ev.data.kind === "engine") { setPort(ev.ports[0]); ev.source && ev.source.postMessage({ kind: "engine-ok" }); }
  if (ev.data && ev.data.kind === "engine-gone") port = null;
});
async function engine() {
  if (port) return port;
  // (this worker was restarted, or the page is still starting): ask the windows for the line
  for (const c of await self.clients.matchAll({ type: "window", includeUncontrolled: true })) c.postMessage({ kind: "need-engine" });
  await new Promise((res, rej) => { waiters.push(res); setTimeout(() => rej(new Error("The Studio's main window is not open.")), 90000); });
  return port;
}
async function api(req, path) {
  const body = req.method === "GET" ? null : await req.arrayBuffer();
  let r;
  try {
    const p = await engine(), id = ++seq;
    r = await new Promise(res => { pending.set(id, res); p.postMessage({ id, kind: "http", method: req.method, path, body }, body ? [body] : []); });
  } catch (e) {
    return new Response(JSON.stringify({ error: String(e.message || e) }), { status: 503, headers: { "Content-Type": "application/json" } });
  }
  return new Response(r.body, { status: r.status, headers: { "Content-Type": r.ctype, "Cache-Control": "no-store" } });
}

self.addEventListener("fetch", ev => {
  const u = new URL(ev.request.url);
  if (u.origin !== location.origin || !u.pathname.startsWith(SCOPE)) return;
  const rel = "/" + u.pathname.slice(SCOPE.length);
  if (rel.startsWith("/api/")) return ev.respondWith(api(ev.request, rel + u.search));
  if (ev.request.method !== "GET") return;
  // the Studio's own files: from the network when there is one (always the latest), else as kept
  const key = rel === "/disk" ? new Request(SCOPE + "index.html") : ev.request;
  ev.respondWith((async () => {
    const cache = await caches.open(CACHE);
    try {
      const r = await fetch(key, { cache: "no-cache" });
      if (r.ok) cache.put(key, r.clone());
      return r;
    } catch (e) {
      const hit = await cache.match(key, { ignoreSearch: true });
      if (hit) return hit;
      throw e;
    }
  })());
});
