#!/usr/bin/env python3
"""MPC60 Studio: build MPC60 programs on the PC, in a browser window.

    python mpc60_studio.py [HD0.ISO]        (then http://127.0.0.1:8660)

A small local web server (nothing leaves the PC) and the page in studio/.
It reads and writes the MPC60's ZuluSCSI hard disk image (HD0.ISO, partitions
A-Z, see zulu_send.py) or a floppy image, with an undo file next to the image
before each change, and keeps a program being built in memory:

  disk      list a partition, listen, add WAV / SND / PGM (converted as
            envoyer-zulu does), delete, rename (the name inside the sound too)
  program   open a .PGM or start a new one, put sounds on pads (from a
            partition or a WAV dropped from the PC), every pad setting of
            Sounds -> 1 / 2 and Pad Assign, the sample memory it takes
  sounds    trim, slices (transient, grid, by hand), Rate (MPC60XL's Compress,
            bit for bit), Boost, Reverse, Normalize: new sounds, in the MPC60's
            own 12-bit / 40 kHz form from the moment they come in
  export    the program and the sounds it needs into a partition

Sounds are always the MPC60's data (mpc60_engine.py); listening goes through
an emulation of the L4003 playing them.
"""

from __future__ import annotations

import base64
import json
import os
import pickle
import mimetypes
import re
import struct
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import mpc60_engine as en  # noqa: E402
import mpc60_filter as flt  # noqa: E402
import mpc60_seq as sq  # noqa: E402
import mpc60_pgm as mp  # noqa: E402
import zulu_send as zs  # noqa: E402

PORT = 8660
IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"
PLATFORM = "win" if IS_WIN else "mac" if IS_MAC else "other"
WEB = HERE / "studio"
# where the Studio keeps its files: next to the outils folder (as before), or, for the
# installed app (frozen), in Documents/MPC60 Studio. MPC60_DATA can point elsewhere.
if os.environ.get("MPC60_DATA"):
    DATA = Path(os.environ["MPC60_DATA"]).expanduser()
elif getattr(sys, "frozen", False):
    DATA = Path.home() / "Documents" / "MPC60 Studio"
else:
    DATA = HERE.parent
DATA.mkdir(parents=True, exist_ok=True)
APP_MODE = False     # True in the app (its own windows), see mpc60_app.py
UI_CFG = DATA / "studio-ui.json"
BROWSE_HOOK = None   # the app's own file dialog: fn(initial_dir) -> path or ""
LOCK = threading.RLock()
SESSION = DATA / "studio-session.pkl"   # the program being made, kept on disk (autosave)
SAVES = DATA / "card-backups"      # partitions of the card, before a send
EXTRACT = DATA / "extracted"             # files copied from a partition to the PC

# ------------------------------------------------------------------ names

VALID = re.compile(r"[^A-Z0-9_#\-]")


def mpc_name(s: str) -> str:
    """An MPC60 name: upper case, A-Z 0-9 _ # -, at most 16."""
    s = VALID.sub("_", s.upper().strip())
    s = re.sub(r"_+", "_", s).strip("_")
    return (s or "SOUND")[:16]


def numbered(name: str, taken: set[str]) -> str:
    if name.upper() not in taken:
        return name
    for n in range(2, 1000):
        suf = str(n)
        cand = name[: 16 - len(suf)] + suf
        if cand.upper() not in taken:
            return cand
    raise ValueError("too many identical names")


# ------------------------------------------------------------------ disk

UNDO_DIR: Path | None = None   # the web version keeps the undo files apart (its disk is not a folder)


def undo_dir(image: Path) -> Path:
    if UNDO_DIR is None:
        return image.parent
    UNDO_DIR.mkdir(parents=True, exist_ok=True)
    return UNDO_DIR


class Image:
    """An MPC60 disk image (a card's HD0.ISO, or a floppy). What was read of each
    partition (its directory, its list of files) is kept: a card over USB is slow,
    and nothing is read twice. A partition written to is read again; so is everything
    if the file changed outside the Studio."""

    def __init__(self, path: Path):
        self.path = path
        self.undos: list[tuple[str, str]] = []  # this session's undo files, last last
        self.heads: dict[str, bytes] = {}       # letter -> boot, FATs, root
        self.lists: dict[str, tuple] = {}       # letter -> (files, free KB)
        self.rooms: dict[str, dict] = {}        # letter -> files / max / free
        t0 = time.time()
        with open(path, "rb") as f:
            first = zs.Volume(f, 0)
            size = path.stat().st_size
            self.vsize = first.size
            self.letters = []
            if size <= 2 * 1024 * 1024:
                self.letters = ["*"]
                self.heads["*"] = bytes(first.head)
            else:
                for i in range(26):
                    off = i * first.size
                    if off + 512 > size:
                        break
                    try:
                        v = first if i == 0 else zs.Volume(f, off)
                    except SystemExit:
                        continue
                    self.letters.append(chr(65 + i))
                    self.heads[chr(65 + i)] = bytes(v.head)
        self.sig = self._sig()
        print(f"image opened in {time.time() - t0:.2f} s: {path} ({len(self.letters)} partitions)", flush=True)

    def _sig(self):
        try:
            st = self.path.stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def forget(self, letter: str | None = None) -> None:
        """What was kept of a partition (or of all) is read again next time."""
        for d in (self.heads, self.lists, self.rooms):
            d.clear() if letter is None else d.pop(letter, None)

    def off(self, letter: str) -> int:
        return 0 if letter == "*" else (ord(letter) - 65) * self.vsize

    def vol(self, f, letter: str) -> zs.Volume:
        if letter not in self.letters:
            raise ValueError(f"no partition {letter}")
        if "+" in getattr(f, "mode", "+"):          # opened to write: read fresh, and forget
            self.forget(letter)
            self.own = True
            return zs.Volume(f, self.off(letter))
        sig = self._sig()
        if getattr(self, "own", False):             # the Studio's own write: only that partition is read again
            self.own, self.sig = False, sig
        elif sig != self.sig:                       # written outside the Studio: everything is read again
            self.forget()
            self.sig = sig
        h = self.heads.get(letter)
        if h is None:
            v = zs.Volume(f, self.off(letter))
            self.heads[letter] = bytes(v.head)
            return v
        return zs.Volume(f, self.off(letter), h)

    def room(self, letter: str) -> dict:
        """Files, places and room of a partition, from its directory alone."""
        with open(self.path, "rb") as f:
            v = self.vol(f, letter)
            r = self.rooms.get(letter)
            if r is None:
                free_slots = sum(1 for _, e in v.entries() if e[0] in (0, 0xE5))
                r = {"letter": letter, "files": len(v.files()), "max": v.nroot, "free_slots": free_slots,
                     "free_kb": len(v.free_clusters()) * v.csize // 1024}
                self.rooms[letter] = r
        return dict(r)

    def files(self, letter: str) -> list[dict]:
        with open(self.path, "rb") as f:
            v = self.vol(f, letter)                 # (forgets the lists if the file changed)
            if letter in self.lists:
                fs, free = self.lists[letter]
                return [dict(d) for d in fs], free
            out = []
            for _, e in v.files():
                name = zs.long_name(e)
                ext = name.rsplit(".", 1)[-1].upper()
                size = struct.unpack_from("<I", e, 28)[0]
                d = {"name": name, "ext": ext, "kb": (size + 1023) // 1024}
                if ext == "SND":
                    d.update(snd_info(head(v, e)))
                out.append(d)
            free = len(v.free_clusters()) * v.csize // 1024
        self.lists[letter] = (out, free)
        return [dict(d) for d in out], free

    def read(self, letter: str, name: str) -> bytes:
        with open(self.path, "rb") as f:
            v = self.vol(f, letter)
            e = find(v, name)
            if e is None:
                raise ValueError(f"{name} is not in partition {letter}")
            return v.read_file(e)

    def undo_save(self, v: zs.Volume, letter: str) -> str:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        base = f"undo-{self.path.stem}-{letter.strip('*') or 'D'}-{stamp}"
        undo = undo_dir(self.path) / f"{base}.bin"
        n = 2
        while undo.exists():
            undo = undo_dir(self.path) / f"{base}-{n}.bin"
            n += 1
        undo.write_bytes(zs.UNDO_MAGIC + struct.pack("<QI", v.off, len(v.head)) + bytes(v.head))
        self.undos.append((undo.name, letter))
        ST.hist.append({"kind": "disk", "file": undo.name, "letter": letter, "t": time.time() * 1000,
                        "label": f"partition {letter.strip('*') or 'disk'}"})
        ST.redo.clear()
        ST.touched.add(letter)
        return undo.name


def head(v: zs.Volume, e: bytes) -> bytes:
    v.f.seek(v.off + v.data_at + (struct.unpack_from("<H", e, 26)[0] - 2) * v.csize)
    return v.f.read(40)


def snd_info(h: bytes) -> dict:
    try:
        if h[1] & 0x7F == 2:
            n = struct.unpack_from("<I", h, 30)[0]
            st = bool(h[21])
            return {"seconds": round(n / (40000 if h[1] & 0x80 else 44100), 3), "stereo": st,
                    "samples": n * (2 if st else 1), "tune": struct.unpack_from("<b", h, 20)[0]}
        n = struct.unpack_from("<I", h, 19)[0]
        return {"seconds": round(n / 40000, 3), "stereo": False, "samples": n, "tune": 0}
    except struct.error:
        return {}


def find(v: zs.Volume, name: str):
    for _, e in v.files():
        if zs.long_name(e).upper() == name.upper():
            return e
    return None


class Full(ValueError):
    """A partition without room for what is written: the Studio asks where to
    go on (the user picks the partition, any of them)."""
    def __init__(self, letter: str, slots: int, clusters: int, v: zs.Volume):
        self.letter, self.slots, self.kb = letter, slots, clusters * v.csize // 1024
        free_slots = sum(1 for _, e in v.entries() if e[0] in (0, 0xE5))
        free_kb = len(v.free_clusters()) * v.csize // 1024
        why = (f"no room left for files ({v.nroot - free_slots} / {v.nroot})" if slots > free_slots
               else f"not enough room: {self.kb} KB needed, {free_kb} KB free")
        super().__init__(f"partition {letter} is full: {why}")


def room(v: zs.Volume, letter: str, slots: int, clusters: int) -> None:
    """Full if `slots` new directory entries and `clusters` clusters do not fit."""
    free_slots = sum(1 for _, e in v.entries() if e[0] in (0, 0xE5))
    if slots > free_slots or clusters > len(v.free_clusters()):
        raise Full(letter, slots, clusters, v)


def parts_room(img) -> list[dict]:
    out = []
    for L in img.letters:
        try:
            out.append(img.room(L))
        except Exception:  # noqa: BLE001
            pass
    return out


def entry_key(name: str, ext: str) -> tuple[bytes, bytes]:
    return (name[:8].ljust(8) + ext.ljust(3)).encode("ascii"), zs.w2s.entry_tail(name)


def delete_entry(v: zs.Volume, name: str) -> None:
    for i, e in v.files():
        if zs.long_name(e).upper() == name.upper():
            for c in v.chain(struct.unpack_from("<H", e, 26)[0]):
                v.put(c, 0)
            at = v.root_at + 32 * i
            v.head[at] = 0xE5
            return
    raise ValueError(f"{name} not found")


# ------------------------------------------------------------------ state

class Studio:
    def __init__(self):
        self.img: Image | None = None
        self.pool: dict[str, dict] = {}  # key -> {name, sound|None, part, file}
        self.nid = 0
        # One history for everything the Studio does, newest last:
        # {"kind": "pgm", "snap": ...} the program before a change (pads, settings, FX…)
        # {"kind": "disk", "file": ...} a partition before a change (undo-….bin)
        self.hist: list[dict] = []
        self.redo: list[dict] = []
        self.last_grp = None
        self.touched: set[str] = set()   # partitions changed since the image was opened
        self.unsaved = False             # the program changed since it was opened / exported
        self.recover = None              # a program left unsaved by the last session
        self.dirty = False               # something to autosave
        self.new_program()

    # -- sounds
    def entry(self, key: str) -> dict:
        """The pool entry, made again for a partition file if it was dropped
        (a new image, an undo)."""
        if key not in self.pool and key.startswith("P:"):
            _, letter, file = key.split(":", 2)
            self.part_key(letter, file)
        return self.pool[key]

    def sound(self, key: str) -> en.Sound:
        p = self.entry(key)
        if p["sound"] is None:
            p["sound"] = en.from_snd(self.img.read(p["part"], p["file"]))
        return p["sound"]

    def part_key(self, letter: str, file: str) -> str:
        key = f"P:{letter}:{file.upper()}"
        if key not in self.pool:
            self.pool[key] = {"name": file.rsplit(".", 1)[0].upper()[:16], "sound": None,
                              "part": letter, "file": file}
        return key

    def add_new(self, snd: en.Sound) -> str:
        self.nid += 1
        key = f"N:{self.nid}"
        snd.name = mpc_name(snd.name)
        self.pool[key] = {"name": snd.name, "sound": snd, "part": None, "file": None}
        return key

    def info(self, key: str) -> dict:
        p = self.entry(key)
        d = {"key": key, "name": p["name"], "new": p["part"] is None}
        if p["sound"] is not None:
            s = p["sound"]
            d.update(seconds=round(s.length / 40000, 3), stereo=s.stereo, samples=s.samples, tune=s.tune)
        return d

    # -- undo / redo of the program
    def snap(self) -> tuple:
        return (bytes(self.prog.raw), dict(self.src), self.pgm_part)

    def restore(self, snap: tuple):
        raw, src, part = snap
        self.prog, self.src, self.pgm_part = mp.Program(raw), dict(src), part

    def mark(self, label: str, grp=None):
        """Keep the program as it is before a change. Calls with the same group
        (one paste on several pads, a multi-pad setting) are undone together."""
        if grp is not None and grp == self.last_grp and self.hist and self.hist[-1]["kind"] == "pgm":
            return
        self.last_grp = grp
        self.hist.append({"kind": "pgm", "snap": self.snap(), "label": label, "t": time.time() * 1000})
        self.unsaved = True
        del self.hist[:-300]
        self.redo.clear()

    # -- autosave: the program and the new sounds it uses, so a closed window loses nothing
    def session(self) -> dict:
        keys = {k for k in self.src.values() if k.startswith("N:")}
        return {"image": str(self.img.path) if self.img else "", "time": time.strftime("%d/%m %H:%M"),
                "raw": bytes(self.prog.raw), "src": dict(self.src), "part": self.pgm_part,
                "unsaved": self.unsaved, "nid": self.nid,
                "pool": {k: {**v, "sound": v["sound"]} for k, v in self.pool.items() if k in keys}}

    def save_session(self):
        with LOCK:
            if not self.dirty:
                return
            self.dirty = False
            blob = pickle.dumps(self.session(), protocol=4)
        tmp = SESSION.with_suffix(".tmp")
        try:
            tmp.write_bytes(blob)
            os.replace(tmp, SESSION)
        except OSError:
            traceback.print_exc()

    def load_recover(self):
        try:
            d = pickle.loads(SESSION.read_bytes())
        except Exception:  # noqa: BLE001  (no session, or an old one)
            return
        if d.get("unsaved"):
            pr = mp.Program(d["raw"])
            self.recover = d
            self.recover_info = {"name": pr.name, "time": d["time"], "image": d["image"],
                                 "pads": sum(1 for n in pr.sound_names() if n)}

    def apply_recover(self):
        d = self.recover
        self.recover = None
        if not d:
            return
        self.pool.update(d["pool"])
        self.nid = max(self.nid, d["nid"])
        self.prog, self.src, self.pgm_part = mp.Program(d["raw"]), dict(d["src"]), d["part"]
        self.unsaved, self.dirty = True, True

    def hist_top(self):
        h = self.hist[-1] if self.hist else None
        r = self.redo[-1] if self.redo else None
        return ({"kind": h["kind"], "label": h["label"], "t": h["t"]} if h else None,
                {"label": r["label"]} if r else None)

    # -- program
    def new_program(self):
        self.prog = mp.Program(mp.blank())
        self.src: dict[str, str] = {}  # sound name (upper) -> pool key
        self.pgm_part = None

    def open_program(self, letter: str, file: str, idx: int = 0):
        raw = self.img.read(letter, file)
        aps = file.upper().endswith(".APS")
        prog = mp.Program(mp.aps_to_pgm(raw, idx) if aps else raw)
        names = {f["name"].rsplit(".", 1)[0].upper(): f["name"] for f in self.img.files(letter)[0]
                 if f["ext"] == "SND"}
        self.prog, self.src, self.pgm_part = prog, {}, letter
        for i, n in enumerate(prog.sound_names()):
            if n and n.upper() in names:
                self.src[n.upper()] = self.part_key(letter, names[n.upper()])
                if aps:                          # the .APS keeps no lengths: the .SND's
                    try:
                        d = self.img.read(letter, names[n.upper()])
                        struct.pack_into("<I", prog.raw, mp.LENS_AT + 4 * i, struct.unpack_from("<I", d, 19)[0])
                    except Exception:  # noqa: BLE001
                        pass

    def used(self) -> set[str]:
        return {self.prog.note(n)["sound_name"].upper() for n in range(35, 99)} - {""}

    def gauge(self) -> dict:
        total, missing = 0, []
        for nm in sorted(self.used()):
            key = self.src.get(nm)
            if key is None:
                missing.append(nm)
                continue
            p = self.entry(key)
            if p["sound"] is not None:
                total += p["sound"].samples
            else:
                with open(self.img.path, "rb") as f:
                    v = self.img.vol(f, p["part"])
                    e = find(v, p["file"])
                    total += snd_info(head(v, e)).get("samples", 0) if e else 0
        return {"samples": total, "cap": en.MEMORY_SAMPLES, "sounds": len(self.used()), "missing": missing}

    def pad_json(self, pad: int) -> dict:
        n = self.prog.pad_note(pad)
        d = {"pad": pad, "label": mp.pad_label(pad), "note": n}
        if not 35 <= n <= 98:
            return d
        r = self.prog.note(n)
        raw = r["raw"]
        nm = r["sound_name"]
        key = self.src.get(nm.upper()) if nm else None
        d.update(sound=nm, key=key, missing=bool(nm) and key is None,
                 new=bool(key and key.startswith("N:")),
                 tune=r["tune"], poly=r["poly"], attack=mp.SQ[min(r["attack"], 14)],
                 decay=mp.SQ[min(r["decay"], 14)], dcymd=r["dcymd"], offset=r["offset"], offset2=r["offset2"], bend=r["bend"], bend_rate=r["bend_rate"],
                 vel_attack=mp.SQ[min(r["vel_attack"], 14)], vel_softst=mp.SQ[min(r["vel_softst"], 14)],
                 vel_volume=r["vel_volume"], level=r["level"], pan=r["pan"],
                 cut1=r["cut1"], cut2=r["cut2"], vmode=raw[1], vsw1=raw[2], vnote1=raw[3],
                 vsw2=raw[4], vnote2=raw[5])
        return d

    def program_json(self) -> dict:
        return {"name": self.prog.name, "part": self.pgm_part,
                "pads": [self.pad_json(p) for p in range(64)], "gauge": self.gauge(),
                "undo": self.hist_top()[0], "redo": self.hist_top()[1]}

    def assign(self, pad: int, key: str):
        p = self.entry(key)
        name = p["name"].upper()
        if self.src.get(name, key) != key:  # another sound has this name
            taken = set(self.src) | set(n.upper() for n in self.prog.sound_names() if n)
            name = numbered(name, taken)
            if key.startswith("N:"):
                p["name"] = name
                p["sound"].name = name
        self.src[name] = key
        length = p["sound"].length if p["sound"] is not None else 0
        slot = self.prog.sound_slot(name, length)
        self.prog.set(self.prog.pad_note(pad), sound=slot)

    def set_pad(self, pad: int, f: dict):
        n = self.prog.pad_note(pad)
        kw = {}
        for k in ("tune", "poly", "dcymd", "vel_volume", "level", "offset", "offset2", "bend", "bend_rate"):
            if k in f:
                kw[k] = int(f[k])
        for k in ("attack", "decay", "vel_attack", "vel_softst"):
            if k in f:
                kw[k] = mp.sq_raw(int(f[k]))
        if kw:
            self.prog.set(n, **kw)
        r = self.prog.rec(n)
        for k, off in (("cut1", 7), ("cut2", 8), ("vmode", 1), ("vsw1", 2), ("vnote1", 3),
                       ("vsw2", 4), ("vnote2", 5)):
            if k in f:
                self.prog.raw[r + off] = int(f[k]) & 0xFF
        if "pan" in f:
            self.prog.raw[mp.MIX_AT + (n - 35) * 4 + 1] = max(0, min(100, int(f["pan"])))

    def pad_sound(self, pad: int) -> tuple[str, en.Sound]:
        d = self.pad_json(pad)
        if not d.get("key"):
            raise ValueError("no sound on this pad")
        return d["key"], self.sound(d["key"])

    def derive(self, key: str, op: str, prm: dict) -> tuple[en.Sound, int]:
        s = self.sound(key)
        over = 0
        if op == "rate":
            out, over = en.fx_rate(s, int(prm.get("n", 68)), int(prm.get("bits", 12)))
            suf = "R"
        elif op == "boost":
            out, suf = en.fx_boost(s, float(prm.get("drive", 9)), prm.get("type", "SOFT")), "B"
        elif op in ("left", "right", "mix"):
            out = en.fx_channel(s, {"left": "L", "right": "R", "mix": "M"}[op])
            suf = {"left": "L", "right": "R", "mix": "M"}[op]
        elif op == "wide":
            out, suf = en.fx_wide(s, prm.get("type", "DETUNE"), float(prm.get("amount", 8))), "W"
        elif op == "filter":   # MPC60XL's Filter page, bit for bit: the pad's Tune baked in, as there
            ptune = int(prm.get("_padtune", 0))
            chans = flt.render(s.chans, en.pitch(s.tune + ptune), prm)
            out, suf = en.Sound(s.name, chans, 0, s.level), "F"
            over = ptune            # the pad's Tune goes to 0 (res_f_clr)
        elif op == "stretch":  # MPC60XL's Stretch page: the pad's Tune baked in, as there
            ptune = int(prm.get("_padtune", 0))
            pct = float(prm.get("stretch", 100))
            if int(prm.get("sync", 0)):
                secs = len(en._step_read(s.chans[0], en.pitch(s.tune + ptune))) / en.RATE
                pct = en.stretch_sync(secs, float(prm.get("bpm", 90)), int(prm.get("bars", 0)))[0]
                if not 50 <= pct <= 200:
                    raise ValueError(f"Sync needs a stretch of {pct:.1f} %: outside 50-200 %. Pick another Bars or Tempo.")
            out, suf = en.fx_stretch(s, ptune, pct, float(prm.get("dtime", 60)), prm.get("mode", "SMOOTH")), "S"
            over = ptune
        elif op == "pitchshift":
            ptune = int(prm.get("_padtune", 0))
            out, suf = en.fx_pitch(s, ptune, int(prm.get("semi", 0)), float(prm.get("dtime", 60)),
                                   prm.get("mode", "SMOOTH")), "P"
            over = ptune
        elif op == "emphasis":
            out, suf = en.fx_emphasis(s, prm.get("type", "EMPH+")), "E"
        elif op == "reverse":
            out, suf = en.fx_reverse(s), "V"
        elif op == "normalize":
            out, suf = en.fx_normalize(s), "N"
        elif op == "trim":
            a, b = int(prm["a"]), int(prm["b"])
            out, suf = en.trim(s, a, b), "T"
        else:
            raise ValueError(f"unknown effect: {op}")
        base = s.name[: 13].rstrip("_-")
        out.name = mpc_name(f"{base}-{suf}")
        return out, over

    # -- export
    def export(self, letter: str, pname: str) -> dict:
        pname = mpc_name(pname)
        report = []
        with LOCK, open(self.img.path, "r+b") as f:
            v = self.img.vol(f, letter)
            existing = {zs.long_name(e).upper(): e for _, e in v.files()}
            taken_snd = {k.rsplit(".", 1)[0] for k in existing if k.endswith(".SND")}
            todo = []   # (name, data)
            rename = {}  # old program name -> new
            for nm in sorted(self.used()):
                key = self.src.get(nm)
                if key is None:
                    report.append(f"{nm}: missing, the pad will be silent")
                    continue
                p = self.entry(key)
                if p["part"] == letter:
                    continue  # already there
                if p["part"] is not None:
                    data = self.img.read(p["part"], p["file"])
                else:
                    s = p["sound"]
                    if s.samples > en.MEMORY_SAMPLES:
                        raise ValueError(f"{nm} lasts {s.length / en.RATE:.1f} s{' in stereo' if s.stereo else ''}: "
                                         f"too long for the MPC's memory ({en.MEMORY_SECONDS} s). "
                                         "Chop it or keep a selection in the editor before saving.")
                    data = en.to_snd(s)
                data = data[:2] + nm.upper().ljust(16)[:16].encode("ascii") + data[18:]  # its name in this program
                same = existing.get(f"{nm}.SND")
                if same is not None and v.read_file(same) == data:
                    continue  # the same sound is there already
                new = numbered(nm, taken_snd)
                taken_snd.add(new.upper())
                if new != nm:
                    rename[nm] = new
                    data = data[:2] + new.ljust(16).encode("ascii") + data[18:]
                todo.append((new, data))
            need = sum(max(1, -(-len(d) // v.csize)) for _, d in todo) + 1
            old_pgm = existing.get(f"{pname}.PGM")
            room(v, letter, len(todo) + (0 if old_pgm is not None else 1), need)
            undo = self.img.undo_save(v, letter)
            for new, data in todo:
                k, tail = entry_key(new, "SND")
                v.add(k, tail, data)
                report.append(f"{new}.SND written")
            for old, new in rename.items():
                self.prog.rename_sound(old, new)
                self.src[new] = self.src.pop(old)
                report.append(f"{old} renamed {new} (the name already existed)")
            self.prog.set_name(pname)
            self.prog.prune()
            k, tail = entry_key(pname, "PGM")
            v.add(k, tail, self.prog.data())
            v.flush()
            report.append(f"{pname}.PGM written")
        # the program keeps its sounds where they came from (an undo of this
        # export must not leave it pointing at files that are gone); a new
        # export finds the same sounds already there and does not copy them
        self.pgm_part = letter
        return {"report": report, "undo": undo}


ST = Studio()


# ------------------------------------------------------------------ HTTP

def wavs_of(snd: en.Sound, q: dict) -> bytes:
    g = lambda k, d: int(float(q.get(k, [d])[0]))
    return en.play(snd, g("tune", 0), mp.sq_raw(g("attack", 0)), mp.sq_raw(g("decay", 18)),
                   g("dcymd", 0), g("level", 100), g("start", 0), (g("end", 0) or None))


class H(BaseHTTPRequestHandler):
    server_version = "MPC60Studio/1"

    def log_message(self, *a):
        pass

    def send(self, code: int, body: bytes, ctype: str):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def js(self, obj, code=200):
        self.send(code, json.dumps(obj).encode("utf-8"), "application/json; charset=utf-8")

    def body(self) -> bytes:
        n = int(self.headers.get("Content-Length", 0))
        return self.rfile.read(n) if n else b""

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        try:
            if u.path.startswith("/api/"):
                try:
                    return self.api_get(u.path[5:], q)
                except AttributeError as ex:
                    if ST.img is None:
                        return self.fail(ex)
                    raise
            f = WEB / ("index.html" if u.path in ("/", "/disk") else u.path.lstrip("/"))
            if not f.resolve().is_relative_to(WEB.resolve()) or not f.is_file():
                return self.send(404, b"not found", "text/plain")
            self.send(200, f.read_bytes(), mimetypes.guess_type(f.name)[0] or "application/octet-stream")
        except Exception as ex:  # noqa: BLE001
            traceback.print_exc()
            self.js({"error": str(ex)}, 400)

    def fail(self, ex: BaseException):
        if ST.img is None and isinstance(ex, AttributeError):
            return self.js({"error": "No disk image open: click Browse… and pick your card's HD0.ISO (or a floppy .img)."}, 400)
        if isinstance(ex, Full):
            return self.js({"error": str(ex), "full": ex.letter, "need_slots": ex.slots,
                            "need_kb": ex.kb, "parts": parts_room(ST.img)}, 400)
        traceback.print_exc()
        self.js({"error": str(ex)}, 400)

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        try:
            with LOCK:
                ST.dirty = True
                return self.api_post(u.path[5:], q, self.body())
        except (Exception, SystemExit) as ex:  # noqa: BLE001  (zulu_send says "full" with SystemExit)
            self.fail(ex)

    # -------------------------------------------------------------- GET
    def api_get(self, what: str, q: dict):
        a = lambda k, d=None: q.get(k, [d])[0]
        if what == "browse":                      # Windows file dialog, run apart
            start = a("start") or ""
            sp = Path(start.strip().strip('"')) if start else None
            init = str(sp.parent if sp and sp.suffix else sp) if sp and (sp.parent if sp.suffix else sp).is_dir() \
                else str(Path.home() / "Desktop")
            out, err = "", ""
            if BROWSE_HOOK:                       # the app's own dialog (Mac and Windows)
                try:
                    return self.js({"path": BROWSE_HOOK(init) or "", "err": ""})
                except Exception as ex:  # noqa: BLE001
                    err = str(ex)
            if IS_WIN and not out:                # PowerShell's own dialog, always there
                ps = ("Add-Type -AssemblyName System.Windows.Forms;"
                      "$f=New-Object System.Windows.Forms.Form;$f.TopMost=$true;$f.ShowInTaskbar=$false;"
                      "$d=New-Object System.Windows.Forms.OpenFileDialog;"
                      "$d.Title='Open an MPC60 image';$d.InitialDirectory=$env:MPC60_INIT;"
                      "$d.Filter='MPC60 images (*.img;*.iso;*.hds;*.hda)|*.img;*.iso;*.hds;*.hda|All files (*.*)|*.*';"
                      "if($d.ShowDialog($f) -eq 'OK'){[Console]::Out.Write($d.FileName)}")
                env = dict(os.environ, MPC60_INIT=init)
                r = subprocess.run(["powershell.exe", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-Command", ps],
                                   capture_output=True, text=True, timeout=600, env=env,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                out, err = r.stdout.strip(), r.stderr.strip()
            elif IS_MAC:                          # the Mac's own dialog (AppleScript), always there
                scpt = ['set p to POSIX path of (choose file with prompt "Open an MPC60 image"'
                        ' default location (POSIX file (system attribute "MPC60_INIT")))',
                        'return p']
                env = dict(os.environ, MPC60_INIT=init)
                r = subprocess.run(["osascript", "-e", scpt[0], "-e", scpt[1]],
                                   capture_output=True, text=True, timeout=600, env=env)
                out, err = r.stdout.strip(), r.stderr.strip()
                if "-128" in err:                 # Cancel: no image picked, not an error
                    out, err = "", ""
                if out or not err:
                    return self.js({"path": str(Path(out)) if out else "", "err": ""})
            if not out and (not IS_WIN or err) and not getattr(sys, "frozen", False):
                code = ("import sys,tkinter as t,tkinter.filedialog as f;r=t.Tk();r.withdraw();r.attributes('-topmost',1);"
                        "p=f.askopenfilename(parent=r,initialdir=sys.argv[1],title='Open an MPC60 image');"
                        "sys.stdout.write(p or '')")
                r = subprocess.run([sys.executable, "-c", code, init], capture_output=True, text=True, timeout=600)
                out, err = r.stdout.strip(), (err + "\n" + r.stderr.strip()).strip()
            if err:
                print("Parcourir :", err)
            return self.js({"path": str(Path(out)) if out else "", "err": err[-300:] if not out else ""})
        if what == "pc_list":   # the Samples PC browser: a folder of the PC
            return self.js(pc_list(a("path", ""), a("remember", "1") == "1"))
        if what == "ui_prefs":  # the pages' small settings, kept by the app (its windows forget them)
            return self.js({"app": APP_MODE, "prefs": ui_prefs()})
        if what == "pc_prefs":
            return self.js(pc_prefs())
        if what == "pc_audio":  # a sound file of the PC, to hear it (as it is, or as the MPC60 will)
            p = pc_file(a("path", ""))
            raw = p.read_bytes()
            if a("mpc") == "1":
                return self.send(200, wavs_of(pc_sound(p.name, raw), {}), "audio/wav")
            if p.suffix.upper() == ".SND":
                return self.send(200, en.play(en.from_snd(raw), 0, mp.sq_raw(0), mp.sq_raw(18), 0, 100), "audio/wav")
            if raw[:4] == b"RIFF":
                return self.send(200, raw, "audio/wav")
            chans, rate = en.read_audio(raw)
            return self.send(200, en.wav_bytes(chans, rate), "audio/wav")
        if what == "state":
            parts = []
            if ST.img:
                for L in ST.img.letters:
                    try:
                        parts.append(ST.img.room(L))
                    except Exception:  # noqa: BLE001
                        parts.append({"letter": L, "files": 0, "free_kb": 0, "max": 224})
            return self.js({"image": str(ST.img.path) if ST.img else "", "parts": parts,
                            "undo": ST.hist_top()[0], "redo": ST.hist_top()[1],
                            "recover": ST.recover_info if ST.recover else None,
                            "touched": sorted(ST.touched), "card": last_card(),
                            "default_image": default_image(), "raw_conv": raw_conv(),
                            "platform": PLATFORM})
        if what == "conv":  # WAV conversion: with or without the anti-aliasing filter
            CONV_CFG.write_text("brut" if a("raw") == "1" else "filtre", encoding="latin-1")
            return self.js({"ok": True, "raw_conv": raw_conv()})
        if what == "files":
            files, free = ST.img.files(a("part"))
            return self.js({"files": files, "free_kb": free})
        if what == "play":  # a partition file or a pool key
            key = a("key") or ST.part_key(a("part"), a("name"))
            return self.send(200, wavs_of(ST.sound(key), q), "audio/wav")
        if what == "playpad":
            d = ST.pad_json(int(a("pad")))
            key, snd = ST.pad_sound(int(a("pad")))
            qq = {k: [str(d[k])] for k in ("tune", "attack", "decay", "dcymd", "level")}
            qq.update({k: v for k, v in q.items() if k in ("start", "end")})
            return self.send(200, wavs_of(snd, qq), "audio/wav")
        if what == "program":
            return self.js(ST.program_json())
        if what == "sound":
            key = a("key")
            s = ST.sound(key)
            d = ST.info(key)
            if a("meta") == "1":
                return self.js(d)
            d["data"] = [base64.b64encode(c.astype("<i2").tobytes()).decode() for c in s.chans]
            return self.js(d)
        if what == "pcm":  # a sound's 12-bit samples as raw int16, channel after channel
            s = ST.sound(a("key"))
            return self.send(200, b"".join(c.astype("<i2").tobytes() for c in s.chans), "application/octet-stream")
        if what == "transients":
            s = ST.sound(a("key"))
            return self.js({"cuts": en.transients(s, float(a("sens", 0.5)))})
        if what == "zero":
            s = ST.sound(a("key"))
            return self.js({"i": en.zero_cross(s.chans[0], int(a("i")))})
        if what == "preview":  # an effect on a pad, heard, not kept
            pad = int(a("pad"))
            key, _ = ST.pad_sound(pad)
            prm = json.loads(a("prm", "{}"))
            d = ST.pad_json(pad)
            prm["_padtune"] = d["tune"]
            out, over = ST.derive(key, a("op"), prm)
            return self.send(200, en.play(out, d["tune"] - over, mp.sq_raw(d["attack"]), mp.sq_raw(d["decay"]),
                                          d["dcymd"], d["level"]), "audio/wav")
        if what == "seq":  # a sequence, for the Grid window (a .SEQ, or one of a .ALL's)
            raw = ST.img.read(a("part"), a("name"))
            if a("name").upper().endswith(".ALL"):
                lst = sq.all_list(raw)
                i = int(a("idx", 0))
                d = sq.parse(raw, lst[i]["off"])
                d["all"] = [{"index": x["index"], "name": x["name"]} for x in lst]
            else:
                d = sq.parse(raw)
            return self.js({k: v for k, v in d.items() if not k.startswith("_")})
        if what == "export_wav":
            key = a("key")
            s = ST.sound(key)
            body = en.export_wav(s)
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Content-Disposition", f'attachment; filename="{s.name}.wav"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            return self.wfile.write(body)
        raise ValueError(f"unknown: {what}")

    # -------------------------------------------------------------- POST
    def api_post(self, what: str, q: dict, raw: bytes):
        a = lambda k, d=None: q.get(k, [d])[0]
        j = json.loads(raw or b"{}") if what not in ("upload", "pool_upload") else {}
        if what == "ui_prefs":
            d = ui_prefs()
            if j.get("value") is None:
                d.pop(str(j["key"]), None)
            else:
                d[str(j["key"])] = str(j["value"])
            UI_CFG.write_text(json.dumps(d), encoding="utf-8")
            return self.js({"ok": True})
        if what == "pc_fav":  # a favourite folder of the Samples PC browser, added or taken off
            d = pc_prefs()
            f = str(j["path"])
            d["favs"] = [x for x in d["favs"] if x != f] + ([] if j.get("remove") else [f])
            pc_prefs_save(d)
            return self.js(d)
        if what == "open":
            p = Path(j["path"].strip().strip('"'))
            if p.is_dir() and (p / "HD0.ISO").exists():
                p = p / "HD0.ISO"
            ST.img = Image(p)
            ST.pool = {k: v for k, v in ST.pool.items() if k.startswith("N:")}
            ST.new_program()
            ST.hist, ST.redo, ST.touched, ST.unsaved = [], [], set(), False
            try:
                (DATA / "zulu-image.txt").write_text(str(p), encoding="latin-1")
            except OSError:
                pass
            return self.js({"ok": True})
        if what == "upload":  # a dropped file into a partition
            letter, fname = a("part"), a("name")
            data = convert_in(fname, raw)
            with open(ST.img.path, "r+b") as f:
                v = ST.img.vol(f, letter)
                taken = {zs.long_name(e).rsplit(".", 1)[0].upper() for _, e in v.files()
                         if zs.long_name(e).upper().endswith("." + data[1])}
                name = numbered(data[0], taken)
                body = data[2]
                if data[1] == "SND":
                    body = body[:2] + name.ljust(16).encode("ascii") + body[18:]
                need = max(1, -(-len(body) // v.csize))
                room(v, letter, 1, need)
                undo = None
                if a("first") == "1":
                    undo = ST.img.undo_save(v, letter)
                k, tail = entry_key(name, data[1])
                v.add(k, tail, body)
                v.flush()
            return self.js({"ok": True, "name": f"{name}.{data[1]}", "renamed": name != data[0], "undo": undo})
        if what == "delete":
            letter = j["part"]
            with open(ST.img.path, "r+b") as f:
                v = ST.img.vol(f, letter)
                undo = ST.img.undo_save(v, letter)
                for n in j["names"]:
                    delete_entry(v, n)
                    ST.pool.pop(f"P:{letter}:{n.upper()}", None)
                v.flush()
            return self.js({"ok": True, "undo": undo})
        if what == "rename":
            letter, old = j["part"], j["old"]
            ext = old.rsplit(".", 1)[-1].upper()
            new = mpc_name(j["new"].rsplit(".", 1)[0])
            with open(ST.img.path, "r+b") as f:
                v = ST.img.vol(f, letter)
                if find(v, f"{new}.{ext}") is not None:
                    raise ValueError(f"{new}.{ext} already exists")
                e = find(v, old)
                data = v.read_file(e)
                if ext == "SND":
                    data = data[:2] + new.ljust(16).encode("ascii") + data[18:]
                undo = ST.img.undo_save(v, letter)
                delete_entry(v, old)
                k, tail = entry_key(new, ext)
                v.add(k, tail, data)
                v.flush()
            ST.pool.pop(f"P:{letter}:{old.upper()}", None)
            users = []
            if ext == "SND":
                for _, e in ST.img.vol(open(ST.img.path, "rb"), letter).files():
                    if zs.long_name(e).upper().endswith(".PGM"):
                        pr = mp.Program(ST.img.read(letter, zs.long_name(e)))
                        if old.rsplit(".", 1)[0].upper() in (n.upper() for n in pr.sound_names()):
                            users.append(zs.long_name(e))
            return self.js({"ok": True, "name": f"{new}.{ext}", "undo": undo, "programs": users})
        if what == "seq_save":  # the Grid window's notes written back into the sequence
            part, name = j["part"], j["name"]
            raw = ST.img.read(part, name)
            if name.upper().endswith(".ALL"):   # read only: a sequence of it goes out as a .SEQ
                if not j.get("newname"):
                    raise ValueError("a sequence from an .ALL is saved as a .SEQ: Save as")
                seq = sq.parse(raw, sq.all_list(raw)[int(j.get("idx", 0))]["off"])
            else:
                seq = sq.parse(raw)
            new = mpc_name(j.get("newname") or name.rsplit(".", 1)[0])
            data = sq.build(seq, j["notes"], new)
            sq.parse(data)                               # it must read back
            to = j.get("to") or part                     # a full partition: written elsewhere
            with open(ST.img.path, "r+b") as f:
                v = ST.img.vol(f, to)
                target = f"{new}.SEQ"
                if to != part and find(v, target) is not None and not j.get("replace"):
                    raise ValueError(f"{target} already exists")
                if target.upper() != name.upper() and find(v, target) is not None and not j.get("replace"):
                    raise ValueError(f"{target} already exists")
                need = max(1, -(-len(data) // v.csize))
                old = find(v, target)
                have = len(v.free_clusters()) + (max(1, -(-len(v.read_file(old)) // v.csize)) if old is not None else 0)
                if need > have or (old is None and not any(e[0] in (0, 0xE5) for _, e in v.entries())):
                    raise Full(to, 0 if old is not None else 1, need, v)
                undo = ST.img.undo_save(v, to)
                if old is not None:
                    delete_entry(v, target)
                k, tail = entry_key(new, "SEQ")
                v.add(k, tail, data)
                v.flush()
            return self.js({"ok": True, "name": f"{new}.SEQ", "part": to, "bytes": len(data), "undo": undo})
        if what == "copy":  # files dragged from one partition to another (a program brings its sounds)
            src, dst = j["from"], j["to"]
            if src == dst:
                raise ValueError("same partition")
            names = list(dict.fromkeys(n.upper() for n in j["names"]))
            with open(ST.img.path, "r+b") as f:
                vs, vd = ST.img.vol(f, src), ST.img.vol(f, dst)
                have = {zs.long_name(e).upper(): e for _, e in vs.files()}
                for n in list(names):      # the sounds of a program come along
                    if n.endswith(".PGM") and n in have:
                        for sn in mp.Program(vs.read_file(have[n])).sound_names():
                            if sn and f"{sn.upper()}.SND" in have and f"{sn.upper()}.SND" not in names:
                                names.insert(0, f"{sn.upper()}.SND")
                names.sort(key=lambda n: n.endswith(".PGM"))   # sounds first, programs last
                target = {zs.long_name(e).upper(): e for _, e in vd.files()}
                datas = {n: vs.read_file(have[n]) for n in names if n in have}
                need = sum(max(1, -(-len(d) // vd.csize)) for d in datas.values())
                room(vd, dst, sum(1 for n in datas if n not in target), need)
                undo = ST.img.undo_save(vd, dst)
                renamed, report, skipped = {}, [], 0
                for n, data in datas.items():
                    stem, ext = n.rsplit(".", 1)
                    if ext == "PGM":
                        pr = mp.Program(data)
                        for o, nw in renamed.items():
                            pr.rename_sound(o, nw)
                        data = pr.data()
                    t = target.get(n)
                    if t is not None:
                        old = vd.read_file(t)
                        if old == data:
                            skipped += 1
                            continue
                        if ext == "SND" and old[:2] == data[:2] and old[18:] == data[18:]:
                            skipped += 1
                            continue
                        if ext in ("PGM", "SEQ", "APS") and not j.get("keep_both"):
                            delete_entry(vd, n)   # a program / sequence of the same name is replaced
                        else:
                            taken = {k.rsplit(".", 1)[0] for k in target if k.endswith("." + ext)}
                            new = numbered(stem, taken)
                            if ext == "SND":
                                data = data[:2] + new.ljust(16).encode("ascii") + data[18:]
                                renamed[stem] = new
                            stem = new
                    k, tail = entry_key(stem, ext)
                    vd.add(k, tail, data)
                    target[f"{stem}.{ext}"] = True
                    report.append(f"{stem}.{ext}")
                vd.flush()
            for n in report:
                ST.pool.pop(f"P:{dst}:{n}", None)
            return self.js({"ok": True, "copied": report, "skipped": skipped, "renamed": renamed, "undo": undo})
        if what == "fix_programs":  # rename a sound inside programs of a partition
            letter, old, new = j["part"], j["old"].upper(), j["new"].upper()
            with open(ST.img.path, "r+b") as f:
                v = ST.img.vol(f, letter)
                undo = ST.img.undo_save(v, letter)
                for pn in j["programs"]:
                    e = find(v, pn)
                    pr = mp.Program(v.read_file(e))
                    pr.rename_sound(old, new)
                    k, tail = entry_key(pn.rsplit(".", 1)[0], "PGM")
                    v.add(k, tail, pr.data())
                v.flush()
            return self.js({"ok": True, "undo": undo})
        if what == "redo":
            if not ST.redo:
                raise ValueError("nothing to redo")
            h = ST.redo.pop()
            ST.hist.append({**h, "snap": ST.snap()})
            ST.restore(h["snap"])
            ST.last_grp = None
            return self.js({"ok": True, "label": h["label"]})
        if what == "undo":  # the last change of this session (or a given file)
            if not j.get("file"):
                if not ST.hist:
                    raise ValueError("nothing to undo since the Studio opened")
                h = ST.hist.pop()
                ST.last_grp = None
                if h["kind"] == "pgm":
                    ST.redo.append({**h, "snap": ST.snap()})
                    ST.restore(h["snap"])
                    return self.js({"ok": True, "label": h["label"], "kind": "pgm"})
                j["file"], letter = h["file"], h["letter"]
                if ST.img.undos and ST.img.undos[-1][0] == h["file"]:
                    ST.img.undos.pop()
            p = undo_dir(ST.img.path) / j["file"]
            blob = p.read_bytes()
            off, n = struct.unpack_from("<QI", blob, 16)
            with open(ST.img.path, "r+b") as f:
                f.seek(off)
                f.write(blob[28 : 28 + n])
            ST.img.forget()
            ST.img.own = True
            ST.pool = {k: v for k, v in ST.pool.items() if k.startswith("N:")}
            return self.js({"ok": True})
        if what in ("pool_upload", "pool_path"):  # a WAV dropped on a pad (from Explorer, or the Samples PC browser)
            key = None
            if what == "pool_path":
                pf = pc_file(j["path"])
                st = pf.stat()
                sig = (str(pf.resolve()), st.st_mtime_ns, st.st_size, raw_conv())
                seen = getattr(ST, "pc_keys", {})   # the same file again: the same sound (one file on the disk)
                k0, s0 = seen.get(sig, (None, None))
                if k0 in ST.pool and ST.pool[k0]["sound"] is s0:
                    key = k0
                else:
                    fname, raw = pf.name, pf.read_bytes()
                q = {"pad": [str(j["pad"])]} if j.get("pad") is not None else {}
                if j.get("_grp") is not None:
                    q["grp"] = [str(j["_grp"])]
            else:
                fname = a("name")
            if key is None:
                snd = pc_sound(fname, raw)   # whole: cut it in the editor
                key = ST.add_new(snd)
                if what == "pool_path":
                    seen[sig] = (key, snd)
                    ST.pc_keys = seen
            if a("pad") is not None:
                ST.mark("WAV on a pad", a("grp"))
                ST.assign(int(a("pad")), key)
            return self.js(ST.info(key))
        if what == "pgm_new":
            ST.mark("new program", j.get("_grp"))
            ST.new_program()
            ST.unsaved = False
            return self.js({"ok": True})
        if what == "pgm_open":
            if j["name"].upper().endswith(".APS") and j.get("idx") is None:
                progs = mp.aps_programs(ST.img.read(j["part"], j["name"]))
                used = [p for p in progs if p["used"]]
                if len(used) != 1:
                    return self.js({"choose": used or progs[:1]})
                j["idx"] = used[0]["idx"]
            ST.mark("program opened", j.get("_grp"))
            ST.open_program(j["part"], j["name"], int(j.get("idx") or 0))
            ST.unsaved = False
            return self.js({"ok": True})
        if what == "assign":
            ST.mark("sound on a pad", j.get("_grp"))
            key = j.get("key") or ST.part_key(j["part"], j["name"])
            ST.assign(int(j["pad"]), key)
            return self.js({"ok": True})
        if what == "clear":
            ST.mark("pad cleared", j.get("_grp"))
            ST.prog.set(ST.prog.pad_note(int(j["pad"])), sound=0xFF)
            return self.js({"ok": True})
        if what == "set":
            ST.mark("setting", j.get("_grp"))
            ST.set_pad(int(j["pad"]), j["fields"])
            return self.js({"ok": True})
        if what == "swap":
            ST.mark("pad swap", j.get("_grp"))  # two pads exchange their notes' settings
            a1, b1 = (ST.prog.pad_note(int(j["a"])), ST.prog.pad_note(int(j["b"])))
            ra, rb = ST.prog.rec(a1), ST.prog.rec(b1)
            A = bytes(ST.prog.raw[ra : ra + mp.REC_LEN])
            ST.prog.raw[ra : ra + mp.REC_LEN] = ST.prog.raw[rb : rb + mp.REC_LEN]
            ST.prog.raw[rb : rb + mp.REC_LEN] = A
            ma, mb = mp.MIX_AT + (a1 - 35) * 4, mp.MIX_AT + (b1 - 35) * 4
            M = bytes(ST.prog.raw[ma : ma + 4])
            ST.prog.raw[ma : ma + 4] = ST.prog.raw[mb : mb + 4]
            ST.prog.raw[mb : mb + 4] = M
            return self.js({"ok": True})
        if what == "fx":
            ST.mark("effect", j.get("_grp"))  # print an effect on a pad: a new sound, on the pad
            pad = int(j["pad"])
            key, _ = ST.pad_sound(pad)
            prm = dict(j.get("prm", {}))
            prm["_padtune"] = ST.pad_json(pad)["tune"]
            out, over = ST.derive(key, j["op"], prm)
            nk = ST.add_new(out)
            ST.assign(pad, nk)
            if over:
                d = ST.pad_json(pad)
                ST.set_pad(pad, {"tune": max(-480, d["tune"] - over)})
            return self.js(ST.info(nk))
        if what == "slices":
            ST.mark("slices on pads", j.get("_grp"))  # cuts of a sound onto pads from first_pad
            key = j["key"]
            s = ST.sound(key)
            cuts = sorted(set(int(c) for c in j["cuts"]))
            end = int(j.get("end", s.length))
            cuts = [c for c in cuts if 0 <= c < end]
            if not cuts:
                raise ValueError("no cuts")
            base = mpc_name(j.get("name") or s.name)[:13].rstrip("_-")
            pad = int(j["first_pad"])
            made = []
            for i, a0 in enumerate(cuts):
                b0 = cuts[i + 1] if i + 1 < len(cuts) else end
                if b0 - a0 < 64:
                    continue
                if pad > 63:
                    break
                t = en.trim(s, a0, b0, mpc_name(f"{base}-{len(made) + 1:02d}"))
                nk = ST.add_new(t)
                ST.assign(pad, nk)
                made.append({"pad": mp.pad_label(pad), "name": t.name})
                pad += 1
            return self.js({"made": made})
        if what == "trim_new":  # a selection as a new sound (on a pad if given)
            if j.get("pad") is not None:
                ST.mark("trim", j.get("_grp"))
            s = ST.sound(j["key"])
            t = en.trim(s, int(j["a"]), int(j["b"]), mpc_name(j.get("name") or s.name[:13] + "-T"))
            nk = ST.add_new(t)
            if j.get("pad") is not None:
                ST.assign(int(j["pad"]), nk)
            return self.js(ST.info(nk))
        if what == "pgm_name":
            ST.mark("program name", j.get("_grp"))
            ST.prog.set_name(mpc_name(j["name"]))
            return self.js({"ok": True})
        if what == "export":
            ST.mark("export")
            out = ST.export(j["part"], j["name"])
            ST.unsaved = False
            return self.js(out)
        if what == "recover":
            if j.get("yes"):
                ST.apply_recover()
            else:
                ST.recover = None
            return self.js({"ok": True})
        if what == "extract":  # files of a partition copied to the PC (the "extracted" folder)
            EXTRACT.mkdir(exist_ok=True)
            out = []
            for n in j["names"]:
                (EXTRACT / n).write_bytes(ST.img.read(j["part"], n))
                out.append(n)
            try:                                  # show the folder (Explorer / Finder)
                if IS_WIN:
                    os.startfile(EXTRACT)  # type: ignore[attr-defined]
                elif IS_MAC:
                    subprocess.Popen(["open", str(EXTRACT)])
            except OSError:
                pass
            return self.js({"ok": True, "folder": str(EXTRACT), "files": out})
        if what == "send_part":  # partitions of this image written into the card's image
            tp = Path(j["target"].strip().strip('"'))
            if tp.is_dir() and (tp / "HD0.ISO").exists():
                tp = tp / "HD0.ISO"
            if not tp.exists():
                raise ValueError(f"{tp} not found (card not plugged in?)")
            if tp.resolve() == ST.img.path.resolve():
                raise ValueError("that is the image already open: nothing to send")
            tgt = Image(tp)
            if tgt.vsize != ST.img.vsize:
                raise ValueError("the two images don't have the same partition size")
            letters = [L for L in j["letters"] if L in ST.img.letters and L in tgt.letters]
            if not letters:
                raise ValueError("no partition in common")
            SAVES.mkdir(exist_ok=True)
            stamp = time.strftime("%Y%m%d-%H%M%S")
            CH = 4 << 20
            with open(ST.img.path, "rb") as fs, open(tp, "r+b") as ft:
                for L in letters:
                    off, n = ST.img.off(L), ST.img.vsize
                    with open(SAVES / f"card-{L}-{stamp}.bin", "wb") as fb:   # the card's partition first
                        fb.write(zs.UNDO_MAGIC + struct.pack("<QI", off, n))
                        ft.seek(off)
                        left = n
                        while left:
                            b = ft.read(min(CH, left)); fb.write(b); left -= len(b)
                    fs.seek(off); ft.seek(off)
                    left = n
                    while left:
                        b = fs.read(min(CH, left)); ft.write(b); left -= len(b)
                ft.flush()
                os.fsync(ft.fileno())
            try:
                (DATA / "zulu-carte.txt").write_text(str(tp), encoding="latin-1")
            except OSError:
                pass
            return self.js({"ok": True, "letters": letters, "target": str(tp), "saves": str(SAVES)})
        raise ValueError(f"unknown: {what}")


def convert_in(fname: str, raw: bytes) -> tuple[str, str, bytes]:
    """A dropped file for a partition: (name, ext, data)."""
    stem, ext = Path(fname).stem, Path(fname).suffix.upper()
    name = mpc_name(zs.sound_name(stem))
    if ext in AUDIO_EXT:
        return name, "SND", en.to_snd(en.wav_to_sound(raw, name, filtered=not raw_conv()))
    if ext in (".SND", ".PGM", ".APS", ".SEQ", ".ALL"):
        return name, ext[1:], raw
    raise ValueError(f"{fname}: neither a WAV nor an MPC file")


AUDIO_EXT = (".WAV", ".AIF", ".AIFF")             # what the PC sends in (converted to 12 bit / 40 kHz)
PC_EXT = AUDIO_EXT + (".SND",)                     # what the Samples PC browser shows
PC_CFG = DATA / "studio-pc.json"            # the browser's last folder and favourites


def pc_sound(fname: str, raw: bytes) -> en.Sound:
    """A sound file of the PC as a new sound: WAV / AIFF converted whole (cut
    it in the editor), .SND as it is."""
    if Path(fname).suffix.upper() in AUDIO_EXT:
        return en.wav_to_sound(raw, mpc_name(Path(fname).stem), max_seconds=None, filtered=not raw_conv())
    return en.from_snd(raw)


def ui_prefs() -> dict:
    try:
        d = json.loads(UI_CFG.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def pc_prefs() -> dict:
    try:
        d = json.loads(PC_CFG.read_text(encoding="utf-8"))
        return {"last": str(d.get("last", "")), "favs": [str(x) for x in d.get("favs", [])]}
    except (OSError, ValueError):
        return {"last": "", "favs": []}


def pc_prefs_save(d: dict) -> None:
    try:
        PC_CFG.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


def pc_file(path: str) -> Path:
    """A sound file of the PC that the browser asks for (only sound files)."""
    p = Path(path.strip().strip('"'))
    if p.suffix.upper() not in PC_EXT:
        raise ValueError(f"{p.name}: neither WAV, AIFF nor SND")
    if not p.is_file():
        raise ValueError(f"{p} not found")
    return p


def nat_key(s: str):
    """Natural order, as Windows Explorer: kick 2 before kick10."""
    return [int(t) if t.isdigit() else re.sub(r"[\s_\-]+", "", t.lower()) for t in re.split(r"(\d+)", s)]


def pc_list(path: str, remember: bool = True) -> dict:
    """A folder of the PC for the Samples PC browser: its folders and sound
    files. No path: the drives (Windows) or / , with the favourites."""
    path = path.strip().strip('"')
    if not path:
        home = Path.home()
        if IS_WIN:
            dirs = [{"name": r, "path": r} for r in (f"{L}:\\" for L in "CDEFGHIJKLMNOPQRSTUVWXYZ")
                    if os.path.exists(r)]
            dirs.append({"name": "Home", "path": str(home)})
        else:                                     # Mac / Linux: the user's folders, then the disks
            dirs = [{"name": n, "path": str(home / n)} for n in ("Desktop", "Music", "Downloads", "Documents")
                    if (home / n).is_dir()]
            dirs.append({"name": "Home", "path": str(home)})
            dirs += [{"name": v.name, "path": str(v)} for v in volumes()]
            if not IS_MAC:
                dirs.append({"name": "/", "path": "/"})
        return {"path": "", "parent": None, "dirs": dirs, "files": []}
    p = Path(path)
    if not p.is_dir():
        raise ValueError(f"folder not found: {p}")
    dirs, files = [], []
    try:
        entries = list(os.scandir(p))
    except PermissionError:
        raise ValueError(f"access denied: {p}") from None
    for e in entries:
        if e.name.startswith((".", "$")) or e.name in ("System Volume Information",):
            continue
        try:
            if e.is_dir():
                dirs.append({"name": e.name, "path": str(Path(e.path))})
            elif Path(e.name).suffix.upper() in PC_EXT:
                files.append({"name": e.name, "path": str(Path(e.path)), "size": e.stat().st_size})
        except OSError:
            continue
    dirs.sort(key=lambda d: nat_key(d["name"]))
    files.sort(key=lambda d: nat_key(d["name"]))
    par = p.parent
    if remember:
        d = pc_prefs()
        d["last"] = str(p)
        pc_prefs_save(d)
    return {"path": str(p), "parent": "" if par == p else str(par), "dirs": dirs, "files": files}


CONV_CFG = DATA / "studio-conversion.txt"   # "brut": WAVs converted with no anti-aliasing filter


def raw_conv() -> bool:
    try:
        return CONV_CFG.read_text(encoding="latin-1").strip() == "brut"
    except OSError:
        return False


def volumes() -> list[Path]:
    """Disks plugged in, Mac / Linux: /Volumes (Mac), /media and /run/media (Linux).
    The Mac's own startup disk is left out."""
    out: list[Path] = []
    if IS_MAC:
        bases = [Path("/Volumes")]
    else:
        user = Path.home().name
        bases = [Path("/media") / user, Path("/run/media") / user, Path("/media")]
    for b in bases:
        try:
            for v in sorted(b.iterdir()):
                if v.is_dir() and not v.is_symlink() and v not in out:   # /Volumes/Macintosh HD is a link to /
                    out.append(v)
        except OSError:
            pass
    return out


_CARDS = [0.0, []]


def card_images() -> list[Path]:
    """The HD0.ISO of each card in a reader (looked for every 5 s at most: asking an
    empty card reader is slow on Windows)."""
    if time.time() - _CARDS[0] > 5:
        _CARDS[1] = _card_images()
        _CARDS[0] = time.time()
    return list(_CARDS[1])


def _card_images() -> list[Path]:
    """The HD0.ISO of each card in a reader: D: to Z: (Windows), /Volumes (Mac)."""
    if IS_WIN:
        cands = [Path(f"{d}:/HD0.ISO") for d in "DEFGHIJKLMNOPQRSTUVWXYZ"]
    else:
        cands = [v / "HD0.ISO" for v in volumes()]
    out = []
    for p in cands:
        try:
            if p.exists():
                out.append(p)
        except OSError:
            pass
    return out


def last_card() -> str:
    cfg = DATA / "zulu-carte.txt"
    if cfg.exists():
        return cfg.read_text(encoding="latin-1").strip()
    for p in card_images():
        try:
            if not ST.img or p.resolve() != ST.img.path.resolve():
                return str(p)
        except OSError:
            pass
    return ""


def default_image() -> str:
    cfg = DATA / "zulu-image.txt"
    if cfg.exists():
        p = cfg.read_text(encoding="latin-1").strip().strip('"')
        if p and Path(p).exists():
            return p
    found = card_images()
    return str(found[0]) if found else ""


def start_server(port: int = PORT) -> ThreadingHTTPServer:
    """Opens the default image, the autosave, and starts the server (not its loop)."""
    args = [x for x in sys.argv[1:] if not x.startswith("-")]
    if args and Path(args[0]).exists():
        ST.img = Image(Path(args[0]))
    else:
        d = default_image()
        if d:
            try:
                ST.img = Image(Path(d))
            except Exception:  # noqa: BLE001
                pass
    ST.load_recover()

    def saver():
        while True:
            time.sleep(1.5)
            ST.save_session()
    threading.Thread(target=saver, daemon=True).start()
    return LocalServer(("127.0.0.1", port), H)


class LocalServer(ThreadingHTTPServer):
    """The Studio's server, on this computer only. No name lookup at start (the standard
    one asks the network for the computer's name, and macOS then asks the user whether
    the Studio may "find devices on local networks")."""
    daemon_threads = True

    def handle_error(self, request, client_address):
        # a window closed in the middle of a request: nothing wrong, nothing to log
        if isinstance(sys.exc_info()[1], (ConnectionResetError, BrokenPipeError, ConnectionAbortedError)):
            return
        super().handle_error(request, client_address)

    def server_bind(self):
        import socketserver
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "127.0.0.1", self.server_address[1]


def main():
    srv = start_server()
    url = f"http://127.0.0.1:{PORT}/"
    print(f" MPC60XL Studio: {url}  (keep this window open; Ctrl+C to quit)")
    if "--no-browser" not in sys.argv:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
