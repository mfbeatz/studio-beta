"""MPC60 sequences (.SEQ, OS 3.15): read, and write back with the notes changed.

What the files show (VIDE / NOTE / VELO65 / TEST2 / TEST3 recorded for this
in MAME, START / T15_TEST / T21 from a partition):

  0x00  03 03 01, then the stream's length (u16 LE at 3)
  0x07  u16 LE: where the stream's logical start is, (gap + 1) mod length
  0x0B  the name, 16 characters
  0x1F  bars (u16 LE), 0x21 length in ticks (u16 LE), 0x25 tempo x 10
  0x150 the track table ...
  then a 0x10 byte, and the event stream (the last `length` bytes).

The stream is a ring as the machine edits it: a 0xFF byte marks the gap, the
logical order starts just after it and wraps round. Every event is a byte
>= 0x80 and its data, all bytes < 0x80:

  A8 bar(7+7 bits) num den      a bar starts (time signature)
  88 lo hi                      wait lo | hi << 7 ticks (96 a beat)
  98 track note vel var decay x a note: var = 64 + pitch variation / 2,
                                decay the note's (the pad's when recorded)
  others                        kept as they are, at their place in time

A rewrite keeps everything else, puts the notes back in time order with the
waits between them, each bar as long as it was, and the gap at the end (the
layout of a sequence the machine saved right after making it, VIDE).
"""

from __future__ import annotations

import struct


def _7(lo: int, hi: int) -> int:
    return (lo & 0x7F) | (hi & 0x7F) << 7


def _stream_at(data: bytes, off: int) -> tuple[int, int]:
    """(stream start, stream length) of the sequence record at `off`: the 0x10
    byte is at 0x188 + 24 x the track records (checked on every file)."""
    count = struct.unpack_from("<H", data, off + 3)[0]
    r, i = 0, off + 0x153
    while i + 24 <= len(data) and data[i] != 0xFF and data[i] == data[i + 1] and 0 < data[i] < 100:
        r += 1
        i += 24
    start = off + 0x188 + 24 * r + 1
    if start + count > len(data) or data[start - 1] != 0x10:
        raise ValueError("unreadable sequence (start of the event stream not found)")
    return start, count


def parse(data: bytes, off: int = 0) -> dict:
    """A .SEQ file, or the sequence record at `off` in a .ALL file."""
    if off == 0 and (len(data) < 0x160 or data[0] != 3 or data[1] != 3):
        raise ValueError("not an MPC60 sequence")
    start, count = _stream_at(data, off)
    stream = data[start:start + count]
    # events in physical order
    phys, i = [], 0
    while i < len(stream):
        b = stream[i]
        if b < 0x80:
            raise ValueError(f"unreadable sequence (byte {b:#x} at {start + i:#x})")
        j = i + 1
        while j < len(stream) and stream[j] < 0x80:
            j += 1
        phys.append(bytes(stream[i:j]))
        i = j
    gaps = [k for k, e in enumerate(phys) if e[0] == 0xFF]
    if len(gaps) != 1:
        raise ValueError("unreadable sequence (position mark)")
    g = gaps[0]
    logical = phys[g + 1:] + phys[:g]
    # times
    events, bars, tick, bar = [], [], 0, None
    for n, e in enumerate(logical):
        t = e[0]
        if t == 0xA8:
            if bar is not None:
                bar["len"] = tick - bar["start"]
            bar = {"start": tick, "head": e, "num": _7(e[1], e[2]) if len(e) >= 3 else len(bars) + 1}
            bars.append(bar)
        elif t == 0x88 and len(e) == 3:
            tick += _7(e[1], e[2])
        else:
            events.append({"tick": tick, "raw": e, "order": n})
    if bar is not None:
        bar["len"] = tick - bar["start"]
    if not bars:
        raise ValueError("sequence with no bars")
    notes = []
    for ev in events:
        e = ev["raw"]
        if e[0] == 0x98 and len(e) == 7:
            notes.append({"tick": ev["tick"], "track": e[1], "note": e[2], "vel": e[3],
                          "var": e[4], "decay": e[5], "x": e[6], "order": ev["order"]})
    others = [ev for ev in events if not (ev["raw"][0] == 0x98 and len(ev["raw"]) == 7)]
    name = data[off + 11:off + 27].decode("ascii", "replace").rstrip()
    tracks = _tracks(data[off:])
    head = bytearray(data[off:start])
    head[0:2] = b"\x03\x03"                   # as a .SEQ file
    head[5:7] = b"\x00\x00"
    return {"name": name, "bars": [{"start": b["start"], "len": b["len"], "num": b["num"]} for b in bars],
            "length": tick, "tempo": struct.unpack_from("<H", data, off + 0x25)[0] / 10,
            "notes": notes, "others": len(others), "tracks": tracks,
            "_bars": bars, "_others": others, "_head": bytes(head), "_end": start + count}


def all_list(data: bytes) -> list[dict]:
    """The sequences of a .ALL file (all sequences and songs): 4 bytes, then
    sequence records one after the other, then 0xFF (the songs follow)."""
    if len(data) < 8 or data[0] != 4:
        raise ValueError("not an MPC60 ALL file")
    out, off = [], 4
    while off < len(data) and data[off] != 0xFF and len(out) < 99:
        start, count = _stream_at(data, off)
        out.append({"index": len(out), "num": data[off], "off": off,
                    "name": data[off + 11:off + 27].decode("ascii", "replace").rstrip()})
        off = start + count
    return out


def _tracks(data: bytes) -> dict:
    """Track names from the table at 0x150 (records: n n kind ff ff NAME16 ...)."""
    out = {}
    i = 0x153
    while i + 24 <= len(data):
        n = data[i]
        if n == 0xFF or n == 0 or n > 99 or data[i + 1] != n:
            break
        out[n] = data[i + 5 : i + 21].decode("ascii", "replace").rstrip()
        i += 24
    return out


def build(seq: dict, notes: list[dict], name: str | None = None) -> bytes:
    """The file again with `notes` in place of its notes ({tick, track, note,
    vel, var, decay, x}); other events stay where they were in time."""
    bars = seq["_bars"]
    end = bars[-1]["start"] + bars[-1]["len"]
    items = []
    for ev in seq["_others"]:
        items.append((ev["tick"], 0, ev["order"], ev["raw"]))
    for k, n in enumerate(notes):
        t = int(n["tick"])
        if not 0 <= t < end:
            continue
        raw = bytes([0x98, int(n["track"]) & 0x7F, int(n["note"]) & 0x7F, max(1, min(127, int(n["vel"]))),
                     max(0, min(127, int(n["var"]))), max(0, min(127, int(n["decay"]))), int(n.get("x", 0)) & 0x7F])
        items.append((t, 1, n.get("order", 1 << 30) if n.get("order") is not None else (1 << 30) + k, raw))
    items.sort(key=lambda x: (x[0], x[2]))
    out = bytearray()

    def wait(d: int):
        while d > 0:
            s = min(d, 0x3FFF)
            out.extend((0x88, s & 0x7F, s >> 7))
            d -= s

    k = 0
    for b in bars:
        out.extend(b["head"])
        pos = b["start"]
        stop = b["start"] + b["len"]
        while k < len(items) and items[k][0] < stop:
            t = items[k][0]
            wait(t - pos)
            pos = t
            out.extend(items[k][3])
            k += 1
        wait(stop - pos)
    out.append(0xFF)                      # the gap at the end, as a new sequence has it
    head = bytearray(seq["_head"])
    struct.pack_into("<H", head, 3, len(out))
    struct.pack_into("<H", head, 7, 0)    # logical start: (gap + 1) mod length = 0
    if name:
        head[11:27] = name.upper()[:16].ljust(16).encode("ascii", "replace")
    return bytes(head) + bytes(out)


def logical_events(data: bytes) -> list[tuple]:
    """(tick, event bytes) in logical order, for comparing two files."""
    s = parse(data)
    return [(n["tick"], n["track"], n["note"], n["vel"], n["var"], n["decay"], n["x"]) for n in s["notes"]] + \
           [(b["start"], b["len"]) for b in s["bars"]] + [(o["tick"], o["raw"]) for o in s["_others"]]
