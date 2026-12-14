// MPC60 Studio, web version: the engine. The Studio's own Python code (conversion to
// 12 bits / 40 kHz, effects, programs, partitions) runs here, in the browser, with Pyodide.
//
// The disk image (the card's HD0.ISO) is not loaded: it is read piece by piece from the
// file the user picked, and what the Studio writes is kept here ("pending") until
// "Write to card" (a browser cannot write inside a file in place: it rewrites it whole).
import { loadPyodide } from "./pyodide/pyodide.mjs";
const NUMPY_WHEEL = "numpy-2.6.0rc1-cp314-cp314-pyemscripten_2026_0_wasm32.whl";

const BS = 65536;                       // the disk is handled in 64 KB blocks
const card = { handle: null, file: null, size: 0, name: "", mtime: 1, dirty: new Map(), cache: new Map() };
const reader = new FileReaderSync();

function block(b) {                     // a block of the disk, as it stands (pending writes included)
  let d = card.dirty.get(b) || card.cache.get(b);
  if (!d) {
    const a = b * BS;
    d = new Uint8Array(reader.readAsArrayBuffer(card.file.slice(a, Math.min(card.size, a + BS))));
    card.cache.set(b, d);
    if (card.cache.size > 768) card.cache.delete(card.cache.keys().next().value);   // 48 MB kept at most
  }
  return d;
}

function cardFS(FS) {                   // /cardfs/HD0.ISO: the picked file, seen by Python as a plain file
  const E = n => new FS.ErrnoError(n), ENOENT = 44, EPERM = 63, EINVAL = 28;
  const fs = {
    mount() { const root = fs.node(null, "/", 16895); fs.node(root, "HD0.ISO", 33279); return root; },
    node(parent, name, mode) {
      const n = FS.createNode(parent, name, mode, 0);
      n.node_ops = fs.node_ops; n.stream_ops = fs.stream_ops;
      if (FS.isDir(mode)) n.contents = {};
      if (parent) parent.contents[name] = n;
      return n;
    },
    node_ops: {
      getattr(n) {
        const t = new Date(card.mtime), file = FS.isFile(n.mode);
        return { dev: 1, ino: n.id, mode: n.mode, nlink: 1, uid: 0, gid: 0, rdev: 0, size: file ? card.size : 4096,
                 atime: t, mtime: t, ctime: t, blksize: BS, blocks: Math.ceil((file ? card.size : 4096) / 512) };
      },
      setattr() {},
      lookup(parent, name) { const n = parent.contents && parent.contents[name]; if (!n) throw E(ENOENT); return n; },
      readdir(n) { return [".", "..", ...Object.keys(n.contents || {})]; },
      mknod() { throw E(EPERM); }, unlink() { throw E(EPERM); }, rmdir() { throw E(EPERM); },
      rename() { throw E(EPERM); }, symlink() { throw E(EPERM); },
    },
    stream_ops: {
      llseek(stream, offset, whence) {
        let p = offset;
        if (whence === 1) p += stream.position; else if (whence === 2) p += card.size;
        if (p < 0) throw E(EINVAL);
        return p;
      },
      read(stream, buffer, offset, length, position) {
        if (!card.file || position >= card.size) return 0;
        const n = Math.min(length, card.size - position);
        for (let done = 0; done < n;) {
          const p = position + done, b = Math.floor(p / BS), o = p - b * BS, k = Math.min(n - done, BS - o);
          buffer.set(block(b).subarray(o, o + k), offset + done);
          done += k;
        }
        return n;
      },
      write(stream, buffer, offset, length, position) {
        if (!card.file) throw E(EPERM);
        if (position + length > card.size) throw E(EINVAL);      // an image never grows
        for (let done = 0; done < length;) {
          const p = position + done, b = Math.floor(p / BS), o = p - b * BS, k = Math.min(length - done, BS - o);
          let d = card.dirty.get(b);
          if (!d) { d = block(b).slice(); card.dirty.set(b, d); card.cache.delete(b); }
          d.set(buffer.subarray(offset + done, offset + done + k), o);
          done += k;
        }
        card.mtime += 1000;
        return length;
      },
    },
  };
  return fs;
}

let py, pyHandle, pyMount, pyTick, pyRemember;
const PY = ["mpc60_engine.py", "mpc60_filter.py", "mpc60_pgm.py", "mpc60_seq.py", "mpc60_studio.py", "wav2snd.py", "zulu_send.py", "webmain.py"];

const ready = (async () => {
  py = await loadPyodide({ indexURL: new URL("pyodide/", location.href).href });
  await py.loadPackage(NUMPY_WHEEL ? new URL("pyodide/" + NUMPY_WHEEL, location.href).href : "numpy");
  const FS = py.FS;
  FS.mkdirTree("/app"); FS.mkdirTree("/data"); FS.mkdirTree("/cardfs"); FS.mkdirTree("/tmp/undo");
  try {                                   // settings, favourites and the autosave, kept by the browser
    FS.mount(FS.filesystems.IDBFS, {}, "/data");
    await new Promise(r => FS.syncfs(true, () => r()));
  } catch (e) { console.warn("no saved settings:", e); }
  FS.mount(cardFS(FS), {}, "/cardfs");
  await Promise.all(PY.map(async f => {
    const r = await fetch("py/" + f); if (!r.ok) throw new Error("missing py/" + f);
    FS.writeFile("/app/" + f, new Uint8Array(await r.arrayBuffer()));
  }));
  py.runPython("import sys; sys.path.insert(0, '/app'); import webmain");
  const m = py.pyimport("webmain");
  pyHandle = m.handle; pyMount = m.mount; pyTick = m.tick; pyRemember = m.remember;
  setInterval(() => queue(async () => {   // the autosave of the program in progress
    try { pyTick(); await new Promise(r => FS.syncfs(false, () => r())); } catch (e) { console.warn(e); }
  }), 4000);
})();

// ---- User Library: folders of the computer the user added (read only). The pages ask
// for them as they asked the local Studio for the PC's folders; paths are "/User Library/…".
const LIB = "/User Library";
let roots = [];                                           // [{name, handle}]
const SOUND = /\.(wav|wave|aif|aiff|snd)$/i;
const natural = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });
async function libWalk(path) {
  const parts = path.slice(LIB.length).split("/").filter(Boolean);
  const root = roots.find(r => r.name === parts[0]);
  if (!root) throw new Error("This folder is no longer in the User Library: " + path);
  let h = root.handle;
  for (const p of parts.slice(1, -1)) h = await h.getDirectoryHandle(p);
  return { parent: h, last: parts.length > 1 ? parts[parts.length - 1] : null };
}
async function libList(path) {
  if (!path || path === LIB) return { path: "", parent: null, dirs: roots.map(r => ({ name: r.name, path: LIB + "/" + r.name })), files: [] };
  const w = await libWalk(path), dir = w.last === null ? w.parent : await w.parent.getDirectoryHandle(w.last);
  const dirs = [], files = [];
  for await (const [name, h] of dir.entries()) {
    if (name.startsWith(".") || name.startsWith("$")) continue;
    if (h.kind === "directory") dirs.push({ name, path: path + "/" + name });
    else if (SOUND.test(name)) files.push({ name, path: path + "/" + name, size: 0, h });
  }
  dirs.sort((a, b) => natural.compare(a.name, b.name)); files.sort((a, b) => natural.compare(a.name, b.name));
  if (files.length <= 600) await Promise.all(files.map(async f => { try { f.size = (await f.h.getFile()).size; } catch (e) {} }));
  for (const f of files) delete f.h;
  const up = path.slice(0, path.lastIndexOf("/"));
  return { path, parent: up === LIB ? "" : up, dirs, files };
}
async function libFile(path) {                            // the file, put where Python will read it
  const w = await libWalk(path), f = await (await w.parent.getFileHandle(w.last)).getFile();
  py.FS.mkdirTree(path.slice(0, path.lastIndexOf("/")));
  py.FS.writeFile(path, new Uint8Array(await f.arrayBuffer()));
  py.FS.utime(path, f.lastModified, f.lastModified);
  return () => { try { py.FS.unlink(path); } catch (e) {} };
}
const jsonOut = (o, status = 200) => ({ status, ctype: "application/json", body: new TextEncoder().encode(JSON.stringify(o)).buffer });
async function library(msg) {                             // null: not for the library
  const u = new URL("http://x" + msg.path), what = u.pathname.slice(5);
  try {
    if (what === "pc_list") {
      const path = u.searchParams.get("path") || "";
      const r = await libList(path);
      if (u.searchParams.get("remember") !== "0") pyRemember(r.path);
      return jsonOut(r);
    }
    let path = null;
    if (what === "pc_audio") path = u.searchParams.get("path");
    if (what === "pool_path") path = JSON.parse(new TextDecoder().decode(msg.body)).path;
    if (path === null) return null;
    const done = await libFile(path);
    try { return http(msg.method, msg.path, msg.body); } finally { done(); }
  } catch (e) {
    const denied = e && (e.name === "NotAllowedError" || e.name === "SecurityError");
    return jsonOut({ error: denied ? "The browser needs your permission to read this folder again: click it in \"My folders\"." : String(e.message || e) }, 400);
  }
}

// one thing at a time
let chain = Promise.resolve();
function queue(fn) { const p = chain.then(fn, fn); chain = p.catch(() => {}); return p; }

function http(method, path, body) {
  const out = pyHandle(method, path, body ? py.toPy(new Uint8Array(body)) : undefined);
  const [status, ctype, data] = out.toJs({ create_proxies: false });
  out.destroy();
  const buf = data.buffer.slice(data.byteOffset, data.byteOffset + data.byteLength);
  return { status, ctype, body: buf };
}

const status = () => ({ image: card.name, size: card.size, pending: card.dirty.size, pendingKB: card.dirty.size * BS / 1024 });

async function commit(report) {           // "Write to card": the pending blocks, into the file
  if (!card.dirty.size) return status();
  const w = await card.handle.createWritable({ keepExistingData: true });
  try {
    const blocks = [...card.dirty.keys()].sort((a, b) => a - b);
    let i = 0;
    for (const b of blocks) {
      await w.write({ type: "write", position: b * BS, data: card.dirty.get(b) });
      if (++i % 16 === 0 && report) report(i / blocks.length);
    }
    await w.close();                      // here the browser replaces the file (the long part)
  } catch (e) { try { await w.abort(); } catch (x) {} throw e; }
  card.file = await card.handle.getFile();
  card.size = card.file.size;
  for (const [b, d] of card.dirty) card.cache.set(b, d);
  card.dirty.clear();
  return status();
}

async function serve(msg, reply, port) {
  await ready;
  if (msg.kind === "http") return reply((/\/api\/(pc_list|pc_audio|pool_path)\b/.test(msg.path) && await library(msg)) || http(msg.method, msg.path, msg.body));
  if (msg.kind === "roots") { roots = msg.roots; return reply({ n: roots.length }); }
  if (msg.kind === "mount") {
    card.handle = msg.handle; card.file = await msg.handle.getFile();
    card.size = card.file.size; card.name = card.file.name; card.mtime += 1000;
    card.dirty.clear(); card.cache.clear();
    pyMount(card.name);
    return reply(status());
  }
  if (msg.kind === "status") return reply(status());
  if (msg.kind === "commit") return reply(await commit(f => port.postMessage({ progress: f })));
  if (msg.kind === "discard") { card.dirty.clear(); card.cache.clear(); card.mtime += 1000; pyMount(card.name); return reply(status()); }
  throw new Error("unknown request " + msg.kind);
}

function listen(port) {
  port.onmessage = ev => {
    const msg = ev.data;
    if (msg && msg.kind === "port") return listen(msg.port);     // the service worker's line
    queue(() => serve(msg, r => port.postMessage({ id: msg.id, ...r }, r.body ? [r.body] : []), port))
      .catch(e => port.postMessage({ id: msg.id, error: String(e && e.message || e), status: 500, ctype: "application/json",
                                     body: new TextEncoder().encode(JSON.stringify({ error: String(e && e.message || e) })).buffer }));
  };
}
listen(self);
ready.then(() => self.postMessage({ ready: true }), e => self.postMessage({ ready: false, error: String(e && e.message || e) }));
