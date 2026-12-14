#!/usr/bin/env python3
"""Put sounds straight into a partition of an MPC60 hard disk image (ZuluSCSI).

    python zulu_send.py HD0.ISO A kick.wav loop.wav FOX.SND
    python zulu_send.py HD0.ISO --list A
    python zulu_send.py --undo undo-HD0-A-20261116-1330.bin HD0.ISO

WAV files are converted as wav2snd.py does (mono 12-bit, or stereo in the
fast 0x82 form); .SND / .PGM / .APS / .SEQ files are copied as they are.

The image (Vimana 3.15 / MPC3000 style, as written by the MPC60 on a
ZuluSCSI) is a row of plain FAT12 volumes, partition A at 0, B at one
volume's size, and so on: each starts with a boot sector "MPC-60", 512-byte
sectors, 16 per cluster, 1 reserved, 2 FATs of 11 sectors, 224 root
entries, 60000 sectors (30,720,000 bytes). Files are in the root only. As on
floppies, Akai keeps characters 9-16 of a long file name in bytes 12-19 of
the directory entry (LOVEDRUM.SND + "_SNR" = LOVEDRUM_SNR.SND), so a file is
known by its 8.3 name and that tail together.

Before it changes a partition, the script saves the partition's first
sectors (boot, both FATs, root directory) to undo-<image>-<letter>-<time>.bin
next to the image; --undo puts them back, which removes everything this run
added (the sound data it wrote sits in clusters that were free).
"""

from __future__ import annotations

import argparse
import re
import struct
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import wav2snd as w2s  # noqa: E402

UNDO_MAGIC = b"MPC60-ZULU-UNDO1"
MAX_SECONDS = 26.2  # sample memory with the EXM003 expansion: 26.2 s mono, 13.1 s stereo


class Volume:
    """One FAT12 partition inside the image file, opened read/write."""

    def __init__(self, f, offset: int, head: bytes | None = None):
        """head: the partition's first bytes (boot, FATs, root) already read: nothing is
        read from the disk again (a card over USB is slow)."""
        self.f, self.off = f, offset
        if head is None:
            f.seek(offset)
            boot = f.read(512)
        else:
            boot = bytes(head[:512])
        if len(boot) < 512 or boot[510:512] != b"\x55\xaa":
            raise SystemExit(f"no partition at byte {offset:#x} (no boot sector)")
        (self.bps, self.spc, self.res, self.nfats, self.nroot, total, _media,
         self.spf) = struct.unpack_from("<HBHBHHBH", boot, 11)
        if self.bps != 512 or self.nfats < 1 or self.spc == 0:
            raise SystemExit(f"partition at {offset:#x}: not the FAT layout expected")
        self.size = total * self.bps
        self.fat_at = self.res * self.bps
        self.root_at = (self.res + self.nfats * self.spf) * self.bps
        self.data_at = self.root_at + self.nroot * 32
        self.csize = self.spc * self.bps
        self.nclusters = (self.size - self.data_at) // self.csize
        if head is None:
            f.seek(offset)
            self.head = bytearray(f.read(self.data_at))  # boot, FATs, root
        else:
            self.head = bytearray(head[: self.data_at])
        self.fat = bytearray(self.head[self.fat_at : self.fat_at + self.spf * self.bps])

    # FAT12 entries
    def get(self, c: int) -> int:
        o = c * 3 // 2
        v = self.fat[o] | self.fat[o + 1] << 8
        return v >> 4 if c & 1 else v & 0xFFF

    def put(self, c: int, val: int) -> None:
        o = c * 3 // 2
        v = self.fat[o] | self.fat[o + 1] << 8
        v = (v & 0x000F) | (val << 4) if c & 1 else (v & 0xF000) | val
        self.fat[o], self.fat[o + 1] = v & 0xFF, v >> 8

    def entries(self):
        for i in range(self.nroot):
            e = self.head[self.root_at + 32 * i : self.root_at + 32 * i + 32]
            yield i, bytes(e)

    def files(self):
        out = []
        for i, e in self.entries():
            if e[0] == 0:
                break
            if e[0] == 0xE5 or e[11] & 0x18:
                continue
            out.append((i, e))
        return out

    def chain(self, c: int) -> list[int]:
        out = []
        while 2 <= c < 0xFF8 and len(out) <= self.nclusters:
            out.append(c)
            c = self.get(c)
        return out

    def read_file(self, e: bytes) -> bytes:
        size = struct.unpack_from("<I", e, 28)[0]
        data = b""
        for c in self.chain(struct.unpack_from("<H", e, 26)[0]):
            self.f.seek(self.off + self.data_at + (c - 2) * self.csize)
            data += self.f.read(self.csize)
        return data[:size]

    def free_clusters(self) -> list[int]:
        return [c for c in range(2, self.nclusters + 2) if self.get(c) == 0]

    def add(self, key: bytes, tail: bytes, data: bytes) -> str:
        """Write a file (replacing one with the same 8.3 name and tail)."""
        replaced = ""
        slot = None
        for i, e in self.files():
            if e[:11] == key and e[12:20] == tail[1:9]:
                for c in self.chain(struct.unpack_from("<H", e, 26)[0]):
                    self.put(c, 0)
                slot, replaced = i, " (replaced)"
                break
        if slot is None:
            for i, e in self.entries():
                if e[0] in (0, 0xE5):
                    slot = i
                    break
        if slot is None:
            raise SystemExit("the partition's root directory is full (224 files)")
        need = max(1, -(-len(data) // self.csize))
        free = self.free_clusters()
        if len(free) < need:
            raise SystemExit(f"not enough room in the partition: {need * self.csize // 1024} KB "
                             f"needed, {len(free) * self.csize // 1024} KB free")
        use = free[:need]
        for a, b in zip(use, use[1:] + [0xFFF]):
            self.put(a, b)
        for n, c in enumerate(use):
            chunk = data[n * self.csize : (n + 1) * self.csize].ljust(self.csize, b"\x00")
            self.f.seek(self.off + self.data_at + (c - 2) * self.csize)
            self.f.write(chunk)
        e = key + tail + struct.pack("<HHHI", 0, 0, use[0], len(data))
        assert len(e) == 32
        self.head[self.root_at + 32 * slot : self.root_at + 32 * slot + 32] = e
        return replaced

    def flush(self) -> None:
        for n in range(self.nfats):
            a = self.fat_at + n * self.spf * self.bps
            self.head[a : a + len(self.fat)] = self.fat
        self.f.seek(self.off)
        self.f.write(self.head)
        self.f.flush()


def volume_of(f, letter: str) -> Volume:
    letter = letter.upper()
    if len(letter) != 1 or not "A" <= letter <= "Z":
        raise SystemExit(f"partition letter A-Z expected, not '{letter}'")
    first = Volume(f, 0)
    return Volume(f, (ord(letter) - 65) * first.size)


def long_name(e: bytes) -> str:
    stem, ext = e[:8].decode("ascii", "replace").rstrip(), e[8:11].decode("ascii", "replace").rstrip()
    tail = e[12:20].split(b"\x00")[0].decode("ascii", "replace").rstrip() if e[12] else ""
    return f"{stem}{tail}.{ext}"


def show(v: Volume, letter: str) -> None:
    fl = v.files()
    for _, e in fl:
        print(f"   {long_name(e):24} {struct.unpack_from('<I', e, 28)[0] // 1024:>6} KB")
    print(f"  Partition {letter.upper()}: {len(fl)} file(s), "
          f"{len(v.free_clusters()) * v.csize // 1024} KB free")


KINDS = (".WAV", ".SND", ".PGM", ".APS", ".SEQ", ".ALL")


def expand(paths: list[Path]) -> list[Path]:
    """The files given, and the WAV / MPC files in the folders given (and in
    their subfolders), in name order."""
    out = []
    for p in paths:
        if p.is_dir():
            found = sorted((q for q in p.rglob("*") if q.is_file() and q.suffix.upper() in KINDS),
                           key=lambda q: str(q).upper())
            print(f"  folder {p.name}: {len(found)} file(s)")
            out += found
        else:
            out.append(p)
    return out


def sound_name(stem: str) -> str:
    """wav2snd's name, but a number at the end of the file name is kept even
    when the words before it have to be cut (808 Kick Long Decay 01 ->
    808_KICK_LONG_01, not 808_KICK_LONG)."""
    name = w2s.snd_name(stem)
    m = re.search(r"(\d+)\W*$", stem)
    if not m or name.endswith(m.group(1)):
        return name
    num = m.group(1)[-6:]
    head = w2s.snd_name(stem[: m.start()])[: 16 - len(num) - 1].rstrip("_")
    return f"{head}_{num}" if head else num


def unique_name(name: str, ext: str, taken: set[tuple[str, str]]) -> str:
    """name (16 characters at most), numbered if it is already taken."""
    name = name[:16]
    if (name, ext) not in taken:
        taken.add((name, ext))
        return name
    k = 2
    while True:
        cand = name[: 16 - len(str(k))] + str(k)
        if (cand, ext) not in taken:
            taken.add((cand, ext))
            return cand
        k += 1


def to_files(paths: list[Path], taken: set[tuple[str, str]], replace: bool = False
             ) -> list[tuple[bytes, bytes, bytes, str]]:
    """(8.3 key, entry bytes 11-21, data, what) for each input. Names are made
    unique among themselves and (unless replace) against taken, the
    partition's files: a second KICK becomes KICK2. The name inside a sound
    is changed with its file name."""
    out = []
    batch: set[tuple[str, str]] = set()
    for p in paths:
        ext = p.suffix.upper()
        if ext not in KINDS:
            print(f"  {p.name}: skipped (neither WAV nor MPC file)")
            continue
        base = sound_name(p.stem)
        e3 = "SND" if ext == ".WAV" else ext[1:]
        pool = batch if replace else batch | taken
        name = unique_name(base, e3, pool)
        batch.add((name, e3))
        if ext == ".WAV":
            st = w2s.convert_stereo(p, True, MAX_SECONDS, 0.98)
            if st:
                _, l, r, notes = st
                data, what = w2s.encode_snd_stereo(l, r, name), f"stereo, {len(l) / w2s.RATE:.2f} s"
            else:
                _, q, notes = w2s.convert(p, True, MAX_SECONDS, 0.98)
                data, what = w2s.encode_snd(q, name), f"mono, {len(q) / w2s.RATE:.2f} s"
            what += "".join(f"; {n}" for n in notes)
        else:
            data, what = p.read_bytes(), "copie tel quel"
            if e3 == "SND" and len(data) > 18 and data[0] == 1:
                data = data[:2] + name.ljust(16).encode("ascii") + data[18:]
        if name != base:
            what += f"  (name changed: {base} already exists)"
        short = name[:8]
        key = (short.ljust(8) + e3.ljust(3)).encode("ascii")
        out.append((key, w2s.entry_tail(name), data, f"{p.name} -> {name}.{e3}: {what}"))
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("image", type=Path, nargs="?", help="the hard disk image (HD0.ISO ...)")
    ap.add_argument("partition", nargs="?", help="partition letter A-Z")
    ap.add_argument("files", nargs="*", type=Path, help="WAV or .SND/.PGM/.APS files")
    ap.add_argument("--list", metavar="LETTER", help="list a partition's files")
    ap.add_argument("--undo", type=Path, help="an undo-*.bin file: put the partition back as it was")
    ap.add_argument("--yes", action="store_true", help="write without asking")
    ap.add_argument("--replace", action="store_true",
                    help="a sound with the same name in the partition is replaced (else the new one is numbered)")
    args = ap.parse_args()

    if args.undo:
        img = args.image or ap.error("give the image too")
        blob = args.undo.read_bytes()
        if blob[:16] != UNDO_MAGIC:
            raise SystemExit("not an undo file")
        off, n = struct.unpack_from("<QI", blob, 16)
        with img.open("r+b") as f:
            f.seek(off)
            f.write(blob[28 : 28 + n])
        print(f"{img.name}: partition at {off:#x} put back as before ({args.undo.name})")
        return

    if not args.image or not args.image.exists():
        ap.error("give the image file")
    if args.list:
        with args.image.open("rb") as f:
            show(volume_of(f, args.list), args.list)
        return

    if not args.partition or not args.files:
        ap.error("give the partition letter and the files")
    with args.image.open("r+b") as f:
        v = volume_of(f, args.partition)
        letter = args.partition.upper()
        print(f"\n Partition {letter} of {args.image.name}, now:")
        show(v, letter)
        print("\n Converting ...")
        taken = {tuple(long_name(e).rsplit(".", 1)) for _, e in v.files()}
        todo = to_files(expand(args.files), taken, args.replace)
        if not todo:
            return
        # the plan: what goes in, what it replaces, and whether it fits
        old = {(e[:11], e[12:20]): e for _, e in v.files()}
        free = len(v.free_clusters())
        slots = sum(1 for _, e in v.entries() if e[0] in (0, 0xE5))
        print(f"\n To write to partition {letter}:")
        seen = set()
        for key, tail, data, what in todo:
            need = max(1, -(-len(data) // v.csize))
            e = old.get((key, tail[1:9]))
            note = ""
            if e is not None and (key, tail[1:9]) not in seen:
                free += len(v.chain(struct.unpack_from("<H", e, 26)[0]))
                note = "  (REPLACES the sound with the same name)"
            elif (key, tail[1:9]) not in seen:
                slots -= 1
            seen.add((key, tail[1:9]))
            free -= need
            print(f"  {what}, {len(data) // 1024} KB{note}")
        if free < 0:
            raise SystemExit(f"\n Not enough room in partition {letter}: "
                             f"{-free * v.csize // 1024} KB short. Nothing was written.")
        if slots < 0:
            raise SystemExit(f"\n Partition {letter} is full (224 files at most). Nothing was written.")
        print(f"\n Free space after: {free * v.csize // 1024} KB.")
        if not args.yes:
            ans = input(f" Write these {len(todo)} file(s) to partition {letter}? (Y/N): ")
            if ans.strip().upper() not in ("O", "OUI", "Y", "YES"):
                print(" Cancelled: nothing was written.")
                return
        stamp = time.strftime("%Y%m%d-%H%M%S")
        undo = args.image.parent / f"undo-{args.image.stem}-{args.partition.upper()}-{stamp}.bin"
        undo.write_bytes(UNDO_MAGIC + struct.pack("<QI", v.off, len(v.head)) + bytes(v.head))
        for key, tail, data, what in todo:
            v.add(key, tail, data)
        v.flush()
        print(f"\n Done: {len(todo)} file(s) written to partition {letter}.")
        print(f" To undo: drag {undo.name} (next to the image) onto zulu-undo.bat.")
        print(f"\n Partition {letter} now:")
        show(v, letter)


if __name__ == "__main__":
    main()
