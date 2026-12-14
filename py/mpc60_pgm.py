"""MPC60 (Vimana 3.15) .PGM program files: read, and write back changed.

A .PGM is 4608 bytes (checked on files saved by 3.15):

  0x0000  2     07 00 (kept as read)
  0x0002  2176  128 sound names, 17 bytes each (16 characters, 0); an empty
                slot is 17 zeros. A note's sound is an index into this list.
  0x0882  512   128 x 4 bytes, one per sound name: its length in samples (u32)
  0x0A82  62    the program header, as in memory at [AB9F] (0x3E bytes):
                +0 name (16) and 0, +0x12 / +0x13 the Note Var slider's
                low / high (signed, 1/10 semitone), the rest kept as read
  0x0AC0  1536  64 note records, 24 bytes each, notes 35 ... 98
  0x10C0  256   64 x 4 bytes, one per note: level (0-100, Pad Assign's
                L050 ..., checked on the machine), pan? (50), 2 bytes kept
  0x11C0  64    pad -> note: pads A01-A16, B01 ... D16

A note record (Sounds -> 2, read off 3.15's Env page code, DC360-DC560):
  +0x00  sound (index in the names, FF none)
  +0x01  Assign Mode (0 = VEL SW, checked); +0x02 / +0x04 "If over" 44 / 88,
         +0x03 / +0x05 "use" note as +7 (22 OFF): Sounds -> 1, checked
  +0x06  Poly: 0 POLY, 1 MONO, 2 NOTE OFF
  +0x07  Cutoff 1 (Spod: mute group): 22 OFF, 1E-21 MG1-MG4 (SpodMod), 23+ a note (35 + n)
  +0x08  Cutoff 2 (Spod: control group): as +7
  +0x09  Tune, signed word, 1/10 semitone (-120 .. +60 on 3.15, SpodMod -480 .. +120)
  +0x0B  Attack 0-100
  +0x0C  Decay 0-100
  +0x0D  Dcy md: 0 END, 1 START
  +0x10  Offset 0-250 ms of the +3 sound in Mode SIMULT, +0x11 of the +5
         sound (SpodMod T89C: that sound plays that much after the pad; 0 in
         every program 3.15 saves, and a stock OS ignores them)
  +0x13  Volume (velocity to volume) 0-100
  +0x14  Velocity to Attack 0-100
  +0x15  Velocity to Soft start 0-100
  the others kept as read.
"""

from __future__ import annotations

import struct

SIZE = 4608
NAMES_AT, NAME_LEN, NSOUNDS = 0x0002, 17, 128
LENS_AT = 0x0882
HEAD_AT, HEAD_LEN = 0x0A82, 0x3E
REC_AT, REC_LEN, NNOTES = 0x0AC0, 24, 64
MIX_AT = 0x10C0
PADS_AT = 0x11C0
FIRST_NOTE = 35

POLY = ["POLY", "MONO", "NOTE OFF"]
DCYMD = ["END", "START"]


def pad_label(i: int) -> str:
    return f"{'ABCD'[i // 16]}{i % 16 + 1:02d}"


class Program:
    def __init__(self, data: bytes):
        if len(data) != SIZE:
            raise ValueError(f"not an MPC60 program ({len(data)} bytes, {SIZE} expected)")
        self.raw = bytearray(data)

    # names
    def sound_names(self) -> list[str]:
        out = []
        for i in range(NSOUNDS):
            b = self.raw[NAMES_AT + i * NAME_LEN : NAMES_AT + i * NAME_LEN + 16]
            out.append("" if b[0] == 0 else b.decode("ascii", "replace").rstrip())
        return out

    @property
    def name(self) -> str:
        return self.raw[HEAD_AT : HEAD_AT + 16].decode("ascii", "replace").rstrip("\x00 ")

    def pad_note(self, pad: int) -> int:
        return self.raw[PADS_AT + pad]

    def rec(self, note: int) -> int:
        return REC_AT + (note - FIRST_NOTE) * REC_LEN

    def note(self, note: int) -> dict:
        r = self.rec(note)
        b = self.raw
        m = MIX_AT + (note - FIRST_NOTE) * 4
        snd = b[r]
        names = self.sound_names()
        return {
            "sound": snd,
            "sound_name": names[snd] if snd < NSOUNDS and names[snd] else "",
            "poly": b[r + 6],
            "cut1": b[r + 7],
            "cut2": b[r + 8],
            "tune": struct.unpack_from("<h", b, r + 9)[0],
            "attack": b[r + 0x0B],
            "decay": b[r + 0x0C],
            "dcymd": b[r + 0x0D],
            "offset": b[r + 0x10] if b[r + 0x10] <= 250 else 0,
            "offset2": b[r + 0x11] if b[r + 0x11] <= 250 else 0,
            "bend": struct.unpack_from("<b", b, r + 0x16)[0] if -24 <= struct.unpack_from("<b", b, r + 0x16)[0] <= 24 else 0,
            "bend_rate": b[r + 0x12] if b[r + 0x12] <= 250 else 0,
            "vel_volume": b[r + 0x13],
            "vel_attack": b[r + 0x14],
            "vel_softst": b[r + 0x15],
            "level": b[m],
            "pan": b[m + 1],
            "raw": bytes(b[r : r + REC_LEN]),
        }


def cut_text(v: int, prog: Program | None = None) -> str:
    if v == 0x22:
        return "OFF"
    if 0x1E <= v <= 0x21:
        return f"MG{v - 0x1D}"
    if v >= 0x23:
        n = FIRST_NOTE + v - 0x23
        if prog:
            for p in range(64):
                if prog.pad_note(p) == n:
                    return f"{n}/{pad_label(p)}"
        return str(n)
    return f"?{v:02X}"


SQ = [(r * r + 1) // 2 for r in range(15)]  # Attack / Decay as 3.15 shows them


def sq_raw(shown: int) -> int:
    """The stored value for a shown Attack / Decay (nearest)."""
    return min(range(15), key=lambda r: abs(SQ[r] - shown))


def _set_rec(self, note: int, **kw) -> None:
    r = self.rec(note)
    b = self.raw
    m = MIX_AT + (note - FIRST_NOTE) * 4
    for k, v in kw.items():
        if k == "tune":
            struct.pack_into("<h", b, r + 9, max(-480, min(240, int(v))))
        elif k == "level":
            b[m] = max(0, min(100, int(v)))
        elif k in ("offset", "offset2"):
            b[r + (0x10 if k == "offset" else 0x11)] = max(0, min(250, int(v)))
        elif k == "bend":
            struct.pack_into("<b", b, r + 0x16, max(-24, min(24, int(v))))
        elif k == "bend_rate":
            b[r + 0x12] = max(0, min(250, int(v)))
        else:
            off = {"sound": 0, "poly": 6, "attack": 0x0B, "decay": 0x0C, "dcymd": 0x0D,
                   "vel_volume": 0x13, "vel_attack": 0x14, "vel_softst": 0x15}[k]
            b[r + off] = int(v) & 0xFF


def _sound_slot(self, name: str, length: int) -> int:
    """The index of this sound name in the program, added if it is not there."""
    names = self.sound_names()
    for i, n in enumerate(names):
        if n.upper() == name.upper():
            struct.pack_into("<I", self.raw, LENS_AT + i * 4, length)
            return i
    for i, n in enumerate(names):
        if not n:
            at = NAMES_AT + i * NAME_LEN
            self.raw[at : at + NAME_LEN] = name.upper().ljust(16)[:16].encode("ascii") + b"\x00"
            struct.pack_into("<I", self.raw, LENS_AT + i * 4, length)
            return i
    raise ValueError("the program already has 128 sounds")


def _set_name(self, name: str) -> None:
    self.raw[HEAD_AT : HEAD_AT + 16] = name.upper().ljust(16)[:16].encode("ascii")


Program.set = _set_rec
Program.sound_slot = _sound_slot
Program.set_name = _set_name
Program.data = lambda self: bytes(self.raw)


# A new, empty program: the header and defaults of programs saved by 3.15
HEAD_TAIL = bytes.fromhex("0022883c0c2d0014ce3200003200003232326400c8002c01" + "00" * 22)
EMPTY_REC = bytes.fromhex("ff002c225822002222000000060064000000006400000000")
PAD_MAP = bytes.fromhex("25242a5228262e2c302f2d2b31373335" "36455150 41424c4d383e3f40494a4727".replace(" ", "")
                        + "34393a3b3c3d434446484b4e4f232932" "535455565758595a5b5c5d5e5f606162")


def blank(name: str = "NEW_PROGRAM") -> bytes:
    b = bytearray(SIZE)
    b[0:2] = b"\x07\x00"
    b[HEAD_AT : HEAD_AT + 16] = name.ljust(16)[:16].encode("ascii")
    b[HEAD_AT + 16 : REC_AT] = HEAD_TAIL
    for i in range(NNOTES):
        b[REC_AT + i * REC_LEN : REC_AT + (i + 1) * REC_LEN] = EMPTY_REC
        b[MIX_AT + i * 4 : MIX_AT + i * 4 + 4] = b"\x64\x32\x00\x00"
    b[PADS_AT : PADS_AT + 64] = PAD_MAP
    return bytes(b)


def _rename_sound(self, old: str, new: str) -> None:
    for i, n in enumerate(self.sound_names()):
        if n.upper() == old.upper():
            at = NAMES_AT + i * NAME_LEN
            self.raw[at : at + 16] = new.upper().ljust(16)[:16].encode("ascii")


Program.rename_sound = _rename_sound


def _prune(self) -> None:
    """Clear the sound names no note uses (3.15 would look for them on load)."""
    used = {self.raw[self.rec(n)] for n in range(FIRST_NOTE, FIRST_NOTE + NNOTES)}
    for i in range(NSOUNDS):
        if i not in used:
            at = NAMES_AT + i * NAME_LEN
            self.raw[at : at + NAME_LEN] = bytes(NAME_LEN)
            struct.pack_into("<I", self.raw, LENS_AT + i * 4, 0)


Program.prune = _prune


# --- .APS ("Save all programs and sounds"), read only -------------------------
# Checked on APTEST.APS saved by 3.15 (T85) in MAME, 18/11:
#   0x0000  0x143  header: 0A 00, the program count?, ..., +7 the file's name
#                  (16) and 0, then globals kept as read
#   0x0143  1918 per program: the .PGM's 0x0A82 ... 0x1200 as they are (header
#                  0x3E, 64 note records, 64 x 4 mix, 64 pad -> note)
#   after   2176   128 sound names, 17 bytes each, as the .PGM's: a note's
#                  sound byte indexes this list (APTEST: 3 -> BD_LXNN with
#                  its Tune +50; A02 909HH, A03 909SD heard in MAME). No
#                  lengths: taken from the .SND files.
APS_HEAD = 0x143
APS_BLOCK = 0x1200 - HEAD_AT


def aps_count(data: bytes) -> int:
    n = (len(data) - APS_HEAD - NSOUNDS * NAME_LEN) // APS_BLOCK
    if n < 1 or APS_HEAD + n * APS_BLOCK + NSOUNDS * NAME_LEN != len(data):
        raise ValueError(f".APS file not recognized ({len(data)} bytes)")
    return n


def aps_to_pgm(data: bytes, idx: int) -> bytes:
    n = aps_count(data)
    if not 0 <= idx < n:
        raise ValueError(f"program {idx + 1} missing (the .APS has {n})")
    names = data[APS_HEAD + n * APS_BLOCK:]
    block = data[APS_HEAD + idx * APS_BLOCK: APS_HEAD + (idx + 1) * APS_BLOCK]
    raw = b"\x07\x00" + names + bytes(4 * NSOUNDS) + block
    assert len(raw) == SIZE
    return raw


def aps_programs(data: bytes) -> list[dict]:
    """Each program: index, name, how many notes have a sound."""
    out = []
    for i in range(aps_count(data)):
        p = Program(aps_to_pgm(data, i))
        used = sum(1 for nt in range(FIRST_NOTE, FIRST_NOTE + NNOTES) if p.raw[p.rec(nt)] != 0xFF)
        out.append({"idx": i, "name": p.name, "used": used})
    return out
