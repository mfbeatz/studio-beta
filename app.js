// MPC60 Studio, web version: what links the pages to the engine (replaces the app's app.js).
// Main window: starts the engine (Pyodide worker), hands its line to the service worker,
// and replaces what a local program did (file dialog, direct writes) by what a browser can do.
(function () {
  "use strict";
  window.MPCWEB = true;
  const page = location.pathname.replace(/^.*\//, "") || "index.html";
  const HOST = window.top === window && !window.opener && (page === "index.html" || page === "");
  const $ = s => document.querySelector(s);

  // ---- first visit: the service worker must be in charge before the page asks anything
  if (!("serviceWorker" in navigator) || !("showOpenFilePicker" in window)) {
    document.addEventListener("DOMContentLoaded", () => cover(
      "MPC60 Studio needs Google Chrome or Microsoft Edge on a computer",
      "This browser cannot write to a disk image. Open this page in Chrome or Edge (Windows or Mac); both are free."));
    window.fetch = () => new Promise(() => {});
    return;
  }
  if (!navigator.serviceWorker.controller) {
    window.fetch = () => new Promise(() => {});          // nothing is asked before the reload
    navigator.serviceWorker.register("sw.js").then(() => navigator.serviceWorker.ready).then(() => {
      if (navigator.serviceWorker.controller) location.reload();
      else navigator.serviceWorker.addEventListener("controllerchange", () => location.reload());
    }).catch(e => cover("MPC60 Studio could not start", String(e)));
    return;
  }
  navigator.serviceWorker.register("sw.js").catch(() => {});

  function cover(title, text) {
    let c = $("#mpcCover");
    if (!c) {
      c = document.createElement("div"); c.id = "mpcCover";
      c.style.cssText = "position:fixed;inset:0;z-index:99998;background:rgba(40,40,42,.92);color:#eee;display:flex;flex-direction:column;" +
        "align-items:center;justify-content:center;font:15px/1.5 'Segoe UI',-apple-system,Helvetica,Arial,sans-serif;text-align:center;padding:30px";
      c.innerHTML = "<b style='font-size:20px;font-weight:700;letter-spacing:.4px'></b><span style='max-width:520px;margin-top:10px;color:#c9c9cc'></span>" +
        "<i style='margin-top:18px;width:260px;height:4px;background:#555;border-radius:2px;overflow:hidden;display:none'><u style='display:block;height:100%;width:0;background:#d8362b'></u></i>";
      (document.body || document.documentElement).appendChild(c);
    }
    c.querySelector("b").textContent = title; c.querySelector("span").textContent = text || "";
    c.style.display = "flex";
    return c;
  }
  const uncover = () => { const c = $("#mpcCover"); if (c) c.style.display = "none"; };
  const bar = f => { const c = $("#mpcCover"); if (!c) return; c.querySelector("i").style.display = f == null ? "none" : "block"; c.querySelector("u").style.width = Math.round((f || 0) * 100) + "%"; };

  if (!HOST) {
    // Sequencer, Effects and Disk windows: the main window holds the engine and the disk
    document.addEventListener("DOMContentLoaded", () => { for (const s of ["#bBrowse", "#bOpen", "#bSend", "#bGrid", "#bDiskWin"]) { const e = $(s); if (e && /disk$/.test(location.pathname)) e.style.display = "none"; }
      for (const e of document.querySelectorAll(".tab[data-tab=pc]")) e.style.display = "none"; });
    return;
  }

  // ---- the engine
  document.addEventListener("DOMContentLoaded", () => cover("MPC60 Studio", "Starting the engine… (a few seconds; longer the very first time)"));
  const worker = new Worker("engine-worker.js", { type: "module" });
  let seq = 0; const waiting = new Map(); let onProgress = null;
  worker.onmessage = ev => {
    const d = ev.data;
    if (d.ready === true) { uncover(); refresh(); return; }
    if (d.ready === false) { cover("MPC60 Studio could not start", d.error); return; }
    if (d.progress != null) { onProgress && onProgress(d.progress); return; }
    const w = waiting.get(d.id); if (w) { waiting.delete(d.id); d.error ? w.rej(new Error(d.error)) : w.res(d); }
  };
  worker.onerror = e => cover("MPC60 Studio could not start", e.message || "engine error");
  const eng = (kind, extra) => new Promise((res, rej) => { const id = "p" + (++seq); waiting.set(id, { res, rej }); worker.postMessage({ id, kind, ...extra }); });
  function handOver() {
    const sw = navigator.serviceWorker.controller; if (!sw) return;
    const ch = new MessageChannel();
    worker.postMessage({ kind: "port", port: ch.port1 }, [ch.port1]);
    sw.postMessage({ kind: "engine" }, [ch.port2]);
  }
  handOver();
  navigator.serviceWorker.addEventListener("message", ev => { if (ev.data && ev.data.kind === "need-engine") handOver(); });
  navigator.serviceWorker.addEventListener("controllerchange", handOver);

  // ---- the disk image: picked in the browser's file window, written back with "Write to card"
  let st = { image: "", pending: 0, pendingKB: 0, size: 0 };
  async function refresh() {
    try { st = await eng("status"); } catch (e) { return; }
    const b = $("#bSend"); if (!b) return;
    const mb = st.pendingKB / 1024;
    b.textContent = st.pending ? `Write to card (${mb < 10 ? mb.toFixed(1) : Math.round(mb)} MB)` : "Write to card";
    b.classList.toggle("red", !!st.pending);
    const ip = $("#imgpath"); if (ip && st.image && !ip.value) ip.value = st.image;
  }
  setInterval(refresh, 1500);
  window.addEventListener("beforeunload", ev => { if (st.pending) { ev.preventDefault(); ev.returnValue = ""; } });

  async function browse() {
    let h;
    try { [h] = await window.showOpenFilePicker({ id: "mpc60", types: [{ description: "MPC60 disk image", accept: { "application/octet-stream": [".iso", ".img", ".hds", ".hda", ".ISO", ".IMG"] } }] }); }
    catch (e) { return; }                                  // cancelled
    return openHandle(h);
  }
  async function openHandle(h) {
    if (st.pending && !confirm("Changes are waiting to be written to the card.\nOpen another image and lose them?")) return;
    try {
      if ((await h.requestPermission({ mode: "readwrite" })) !== "granted") return window.say && say("The browser was not allowed to change this file: nothing can be written to it.", true);
      window.say && say("Opening the image… (a card over USB can take a few seconds)");
      await eng("mount", { handle: h });
      $("#imgpath").value = h.name;
      await loadState(); await loadProgram(); say("Image opened. Changes are kept here until you click \"Write to card\".");
      refresh();
    } catch (e) { window.say ? say(String(e.message || e), true) : alert(e); }
  }
  async function writeCard() {
    await refresh();
    if (!st.image) return alert("Open a disk image first (Browse…).");
    if (!st.pending) return say("Nothing to write: the card is up to date.");
    const total = st.size / 1048576;
    if (!confirm(`Write the changes to ${st.image}?\n\nThe browser rewrites the whole file (${Math.round(total)} MB): this takes a moment, and the disk needs that much free space.\nDo not remove the card until it is done.`)) return;
    cover("Writing to the card…", "Do not remove the card or close this window.");
    bar(0); onProgress = f => bar(f * 0.5);
    try {
      await eng("commit"); uncover(); bar(null);
      say("Written. Eject the card safely before removing it.");
    } catch (e) {
      uncover(); bar(null);
      alert("The card could not be written:\n" + (e.message || e) + "\n\nYour changes are still here: check the card (free space, not write-protected) and try again.");
    }
    onProgress = null; refresh();
  }
  async function download() {
    if (!fileSel.size) return alert("Select some files.");
    const part = $("#part").value;
    for (const name of fileSel) {
      const r = await fetch(`api/web_file?part=${encodeURIComponent(part)}&name=${encodeURIComponent(name)}`);
      if (!r.ok) { say(`${name}: could not be read`, true); continue; }
      const a = document.createElement("a"); a.href = URL.createObjectURL(await r.blob()); a.download = name;
      document.body.appendChild(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(a.href), 20000);
    }
    say(`${fileSel.size} file(s) downloaded.`);
  }
  window.__mpc = { openHandle, writeCard, status: () => eng("status") };
  const TAKE = { "#bBrowse": browse, "#bSend": writeCard, "#bExtract": download };
  document.addEventListener("click", ev => {
    for (const s in TAKE) if (ev.target.closest && ev.target.closest(s)) { ev.stopImmediatePropagation(); ev.preventDefault(); TAKE[s](); return; }
  }, true);

  // ---- User Library: the user's own sample folders, added once and kept (the browser asks
  // again for the right to read them when the Studio is reopened: one click on the folder)
  const LIB = "/User Library";
  let roots = [];
  const idb = () => new Promise((res, rej) => { const r = indexedDB.open("mpc60studio", 1); r.onupgradeneeded = () => r.result.createObjectStore("kv"); r.onsuccess = () => res(r.result); r.onerror = () => rej(r.error); });
  const kvGet = async k => { const d = await idb(); return new Promise(res => { const q = d.transaction("kv").objectStore("kv").get(k); q.onsuccess = () => res(q.result); q.onerror = () => res(undefined); }); };
  const kvSet = async (k, v) => { const d = await idb(); return new Promise(res => { const t = d.transaction("kv", "readwrite"); t.objectStore("kv").put(v, k); t.oncomplete = () => res(); t.onerror = () => res(); }); };
  const sendRoots = () => eng("roots", { roots }).catch(() => {});
  kvGet("roots").then(r => { roots = Array.isArray(r) ? r : []; sendRoots(); });
  async function addFolder(h) {
    if (!h) { try { h = await window.showDirectoryPicker({ id: "mpc60lib", mode: "read" }); } catch (e) { return; } }
    for (const r of roots) if (await r.handle.isSameEntry(h)) { await pcOpen(LIB + "/" + r.name); return say(`${r.name} is already in your User Library.`); }
    let name = h.name || "Folder", n = 2;
    while (roots.some(r => r.name === name)) name = `${h.name} (${n++})`;
    roots.push({ name, handle: h }); await kvSet("roots", roots); await sendRoots();
    await pcOpen(LIB + "/" + name); say(`${name} added to your User Library.`);
  }
  async function removeFolder() {
    const name = (pc.path || "").slice(LIB.length + 1).split("/")[0];
    if (!name) return say("Open one of your folders first, then Remove takes it off the list.", true);
    if (!confirm(`Take "${name}" off your User Library?\n\nNothing is deleted on the computer.`)) return;
    roots = roots.filter(r => r.name !== name); await kvSet("roots", roots); await sendRoots();
    await pcOpen(""); say(`${name} taken off your User Library.`);
  }
  async function allow(path) {                             // (called in a click: the browser may ask)
    const name = (path || "").slice(LIB.length + 1).split("/")[0], r = roots.find(x => x.name === name);
    if (!r) return;
    try { if ((await r.handle.queryPermission({ mode: "read" })) !== "granted") await r.handle.requestPermission({ mode: "read" }); } catch (e) {}
  }
  function library() {
    if (typeof window.pcOpen !== "function" || window.pcOpen.web) return;
    const open0 = window.pcOpen;
    window.pcOpen = async (path, pick) => { if (path) await allow(path); const r = await open0(path, pick);
      if (!path && !roots.length) say("Your User Library is empty: click \"Add folder…\" and pick a folder of samples."); return r; };
    window.pcOpen.web = true;
    const row = $("#pcUp") && $("#pcUp").parentElement;
    if (row && !$("#pcAdd")) {
      const add = document.createElement("button"); add.className = "key light"; add.id = "pcAdd"; add.textContent = "Add folder…";
      add.title = "Add folder\nAdds a folder of this computer (your sample library, a drum kit folder…) to your User Library. It stays in the list for next time.";
      add.onclick = () => addFolder();
      const rem = document.createElement("button"); rem.className = "key light"; rem.id = "pcRem"; rem.textContent = "Remove";
      rem.title = "Remove\nTakes the folder you are in off your User Library. Nothing is deleted on the computer.";
      rem.onclick = removeFolder;
      row.appendChild(add); row.appendChild(rem);
      const ip = $("#pcPath"); ip.readOnly = true; ip.placeholder = "My folders"; ip.title = "Folder\nWhere you are in your User Library.";
      $("#pcUp").title = "Up\nBack to the folder above, then to the list of your folders (Backspace or left arrow).";
      $("#pcFav").title = "Favorites\nYour favorite folders (the star adds the folder you are in), and the list of all your folders.";
    }
  }
  window.__mpc && (window.__mpc.addFolder = addFolder);

  function webLook() {
    library();
    const set = (s, f) => { const e = $(s); if (e) f(e); };
    set("#imgpath", e => { e.readOnly = true; e.placeholder = "Click Browse… and pick HD0.ISO on your ZuluSCSI SD card (or a floppy .img)"; e.title = "Disk image\nThe MPC60 disk the Studio works on. Click Browse… to pick it."; });
    set("#bOpen", e => { e.style.display = "none"; });
    set("#bBrowse", e => { e.title = "Browse\nPick the disk image: HD0.ISO on the SD card (card reader), or a copy on this computer. The browser asks once for the right to change the file."; });
    set("#bSend", e => { e.textContent = "Write to card"; e.title = "Write to card\nWrites everything you changed (sounds added, renamed, deleted, programs exported) into the disk image. Until then nothing on the card is touched. The browser rewrites the whole file: it takes a moment."; });
    set("#bExtract", e => { e.textContent = "Download"; e.title = "Download\nSaves the selected files as they are (.SND, .PGM, .SEQ…) to this computer's Downloads folder."; });
  }
  document.addEventListener("DOMContentLoaded", webLook);
  window.addEventListener("load", () => setTimeout(webLook, 0));
})();
