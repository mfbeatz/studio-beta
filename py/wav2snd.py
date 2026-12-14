#!/usr/bin/env python3
"""Convert WAV files to MPC60 .SND sounds, and optionally put them on a disk.

    python wav2snd.py loop.wav kick.wav -o out/          # writes LOOP.SND, KICK.SND
    python wav2snd.py loop.wav --img sons.img            # 720 KB disk with the sounds
    python wav2snd.py loop.wav --img t32-loop.img --test T32   # same, with a test build
    python wav2snd.py --decode DRE_KIK.SND -o kick.wav   # .SND back to WAV (check)

Any PCM WAV (8/16/24/32-bit integer or 32-bit float, mono or stereo, any rate)
is mixed to mono, resampled to 40 kHz, pre-emphasised (see below), normalised
and stored as 12-bit two's complement.

A stereo WAV (two channels that differ) becomes a stereo sound instead, with
the MPC3000 .SND header, which Vimana 3.15 loads itself (E6D2:0007: byte 1 &
0x7F = 2 goes to its MPC3000 loader, E6D2:036C, which makes a stereo sound
when byte 21 is 1). With byte 1 = 0x82 (bit 7 set) that loader takes the
data as MPC60 12-bit packed at 40 kHz and copies it straight into sample
memory (E6D2:08CE, the way 3.15 itself handles its own stereo sounds) with no
+17 tune: fast to load, and 12-bit on disk. Plain 02 (16-bit 44.1 kHz, as
an MPC3000 writes it) also loads, but 3.15 converts it sample by sample
(about 2 minutes for 1.6 s of stereo). --mono mixes stereo WAVs to mono.
Layout (38-byte header):

  0  01, 82   1  type          2  name, 16 bytes   18  00
  19 level (100)   20 tune (0)   21 0 mono / 1 stereo
  22 start, u32    26 loop end, u32 (3.15: Soft end)   30 end, u32 (length)
  34 loop length, u32 (0)
  38 12-bit packed samples (as below), 40 kHz, pre-emphasised: the whole
     left, then the whole right

.SND layout, worked out from MPC60 sounds and confirmed against RX5_TEST.SND,
sampled and saved by a real MPC60 on Vimana 3.15 (2026-11-14):

  0      01           type ID (anything else: "internally corrupted")
  1      01           (00 and 02 are refused / garbled by 3.15)
  2      name, 16 bytes, space padded
  18     00
  19     sample count, u32 LE (40 kHz samples)
  23     u16 LE, small (0 or 1): probably the soft start in ms
  25     u16 LE, about count / 40: probably the soft end in ms
  27     00 00 14 00 64 00 00 00 00 00 00 64   (as the MPC60 writes it)
  39     samples, 12-bit two's complement, 2 per 3 bytes:
         A>>4,  (B & 15) << 4 | (A & 15),  B>>4

On disk, Akai keeps characters 9-16 of a long file name in bytes 12-19 of the
FAT directory entry (DRE_SNRC.SND + "LP" = DRE_SNRCLP.SND); programs refer to
sounds by that long name, so it is kept here (entry_tail()).

The converted sounds play at the right pitch and length on a real MPC60
(2026-11-14). MAME 0.289 plays every MPC60 sound an octave low and only its
first half: its L4003 reads sample memory with byte addresses, so each word
is read twice. examples/mpc60/windows/outils/correctif-son.lua works round it.

Emphasis: MAME's L4003 plays MPC60 samples through a filter that is a
decompile of the MPC3000's MPC60-import code (src/devices/sound/l4003.cpp):
a gentle de-emphasis, about -0.4 dB at 1 kHz, -6 dB at 5 kHz, -12 dB at
10 kHz. MPC60 sample data is therefore stored pre-emphasised. The encoder
applies the exact inverse of that filter so the sound comes out as the WAV.
--no-emphasis turns it off (brighter, the raw data is the WAV).

Needs numpy. The MPC60 holds about 13 s of sound (26 s with the EXM003);
one 720 KB disk holds about 11 s next to a test build.
"""

from __future__ import annotations

import argparse
import re
import unicodedata
import struct
import sys
from pathlib import Path

import numpy as np

RATE = 40000
HEADER_TAIL = bytes.fromhex("0000140064000000000000" "64")  # bytes 27..38
A_POLE = 0x9E227 / (1 << 20)
B_NOW = 0x5B708 / (1 << 20)
C_PREV = 0x645D / (1 << 20)
GAIN = 19 / 16


# ---------------------------------------------------------------- WAV in/out

def read_wav(path: Path) -> tuple[np.ndarray, int]:
    """Mono float samples in -1..1, and the rate."""
    x, rate = read_wav_ch(path)
    return x.mean(axis=1), rate


def read_wav_ch(path: Path) -> tuple[np.ndarray, int]:
    """Float samples in -1..1, frames x channels, and the rate."""
    data = path.read_bytes()
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise ValueError(f"{path.name}: not a WAV file")
    fmt = pcm = None
    i = 12
    while i + 8 <= len(data):
        cid, size = data[i : i + 4], struct.unpack_from("<I", data, i + 4)[0]
        body = data[i + 8 : i + 8 + size]
        if cid == b"fmt ":
            fmt = body
        elif cid == b"data":
            pcm = body
        i += 8 + size + (size & 1)
    if fmt is None or pcm is None:
        raise ValueError(f"{path.name}: no fmt or data chunk")
    tag, channels, rate = struct.unpack_from("<HHI", fmt, 0)
    bits = struct.unpack_from("<H", fmt, 14)[0]
    if tag == 0xFFFE and len(fmt) >= 26:  # WAVE_FORMAT_EXTENSIBLE
        tag = struct.unpack_from("<H", fmt, 24)[0]
    width = bits // 8
    frames = len(pcm) // (width * channels)
    pcm = pcm[: frames * width * channels]
    if tag == 3 and bits == 32:
        x = np.frombuffer(pcm, "<f4").astype(np.float64)
    elif tag == 3 and bits == 64:
        x = np.frombuffer(pcm, "<f8").astype(np.float64)
    elif tag == 1 and bits == 8:
        x = (np.frombuffer(pcm, np.uint8).astype(np.float64) - 128) / 128
    elif tag == 1 and bits == 16:
        x = np.frombuffer(pcm, "<i2").astype(np.float64) / 32768
    elif tag == 1 and bits == 24:
        b = np.frombuffer(pcm, np.uint8).reshape(-1, 3).astype(np.int32)
        v = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
        x = np.where(v >= 1 << 23, v - (1 << 24), v).astype(np.float64) / (1 << 23)
    elif tag == 1 and bits == 32:
        x = np.frombuffer(pcm, "<i4").astype(np.float64) / (1 << 31)
    else:
        raise ValueError(f"{path.name}: unsupported WAV format (tag {tag}, {bits} bits)")
    return x.reshape(-1, channels), rate


def write_wav(path: Path, x: np.ndarray, rate: int) -> None:
    pcm = np.clip(np.round(x * 32767), -32768, 32767).astype("<i2").tobytes()
    head = struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + len(pcm), b"WAVE", b"fmt ", 16,
                       1, 1, rate, rate * 2, 2, 16, b"data", len(pcm))
    path.write_bytes(head + pcm)


# ---------------------------------------------------------------- DSP

def resample(x: np.ndarray, src: int, dst: int, taps: int = 32) -> np.ndarray:
    """Windowed-sinc resampler (Kaiser), band-limited to the lower Nyquist."""
    if src == dst:
        return x.copy()
    n_out = int(len(x) * dst / src)
    cutoff = min(1.0, dst / src) * 0.95
    t = np.arange(n_out) * (src / dst)
    out = np.empty(n_out)
    k = np.arange(-taps + 1, taps + 1)
    win = np.kaiser(2 * taps, 8.6)
    pad = np.concatenate([np.zeros(taps), x, np.zeros(taps + 1)])
    for s in range(0, n_out, 8192):
        tt = t[s : s + 8192]
        base = np.floor(tt).astype(np.int64)
        frac = tt - base
        idx = base[:, None] + k[None, :] + taps
        arg = (k[None, :] - frac[:, None]) * cutoff
        h = cutoff * np.sinc(arg) * win[None, :]
        out[s : s + 8192] = (pad[idx] * h).sum(axis=1)
    return out


def deemphasis(u: np.ndarray) -> np.ndarray:
    """MAME's L4003 playback filter (float form, unit input scale)."""
    y = np.empty_like(u)
    s_prev = 0.0
    for n, v in enumerate(u):
        s = v + A_POLE * s_prev
        y[n] = GAIN * (B_NOW * s + C_PREV * s_prev)
        s_prev = s
    return y


def preemphasis(x: np.ndarray) -> np.ndarray:
    """Exact inverse of deemphasis(): deemphasis(preemphasis(x)) == x."""
    u = np.empty_like(x)
    s_prev = 0.0
    for n, v in enumerate(x):
        s = (v / GAIN - C_PREV * s_prev) / B_NOW
        u[n] = s - A_POLE * s_prev
        s_prev = s
    return u


# ---------------------------------------------------------------- .SND

def snd_name(stem: str) -> str:
    """MPC60 sound name (16 characters) from a file name, cut at a word end."""
    # accents dropped first (é -> E), the same on Windows and on a Mac, whose
    # file names come decomposed (e + accent)
    stem = "".join(c for c in unicodedata.normalize("NFKD", stem) if not unicodedata.combining(c))
    words = [w for w in re.split(r"[^A-Z0-9#]+", stem.upper()) if w]
    name = ""
    for w in words:
        if len(name) + len(w) + (1 if name else 0) > 16:
            break
        name = f"{name}_{w}" if name else w
    return name or (words[0][:16] if words else "SOUND")


def file_name83(name: str, taken: set[str]) -> str:
    base = re.sub(r"[^A-Z0-9_#\-]", "", name)[:8] or "SOUND"
    cand, n = base, 1
    while cand in taken:
        suffix = str(n)
        cand, n = base[: 8 - len(suffix)] + suffix, n + 1
    taken.add(cand)
    return cand


def encode_snd(samples12: np.ndarray, name: str) -> bytes:
    s = samples12.astype(np.int64)
    if len(s) % 2:
        s = np.append(s, 0)
    count = len(s)
    v = s & 0xFFF
    a, b = v[0::2], v[1::2]
    body = np.empty(count // 2 * 3, np.uint8)
    body[0::3] = a >> 4
    body[1::3] = ((b & 15) << 4) | (a & 15)
    body[2::3] = b >> 4
    head = (b"\x01\x01" + name.ljust(16).encode("ascii") + b"\x00"
            + struct.pack("<IHH", count, 0, min(count // 40, 0xFFFF)) + HEADER_TAIL)
    assert len(head) == 39
    return head + body.tobytes()


def pack12(s: np.ndarray) -> bytes:
    v = s.astype(np.int64) & 0xFFF
    a, b = v[0::2], v[1::2]
    body = np.empty(len(v) // 2 * 3, np.uint8)
    body[0::3] = a >> 4
    body[1::3] = ((b & 15) << 4) | (a & 15)
    body[2::3] = b >> 4
    return body.tobytes()


def encode_snd_stereo(left: np.ndarray, right: np.ndarray, name: str) -> bytes:
    """Stereo .SND, MPC3000 header with byte 1 = 0x82: 12-bit packed at
    40 kHz, the left then the right (3.15's own fast path)."""
    n = len(left)
    head = (b"\x01\x82" + name.ljust(16).encode("ascii") + b"\x00"
            + bytes([100, 0, 1]) + struct.pack("<IIII", 0, n, n, 0))
    assert len(head) == 38
    return head + pack12(np.concatenate([left, right]))


def convert_stereo(path: Path, emphasis: bool, max_seconds: float, level: float):
    """(name, left, right, notes), 12-bit at 40 kHz, or None for a mono WAV
    (or two channels the same)."""
    x, rate = read_wav_ch(path)
    if x.shape[1] < 2:
        return None
    l, r = x[:, 0], x[:, 1]
    if np.allclose(l, r, atol=1e-4):
        return None
    notes = []
    l, r = resample(l, rate, RATE), resample(r, rate, RATE)
    limit = int(max_seconds * RATE / 2)               # twice the memory
    if len(l) > limit:
        notes.append(f"cut to {max_seconds / 2:.2f} s (stereo takes twice the memory; was {len(l) / RATE:.2f} s)")
        l, r = l[:limit], r[:limit]
    if len(l) % 2:
        l, r = np.append(l, 0.0), np.append(r, 0.0)
    if emphasis:
        l, r = preemphasis(l), preemphasis(r)
    peak = max(np.abs(l).max(), np.abs(r).max())
    g = 2047 * level / peak if peak > 0 else 0
    q = lambda v: np.clip(np.round(v * g), -2048, 2047).astype(np.int64)
    return snd_name(path.stem), q(l), q(r), notes


def decode_snd(data: bytes) -> tuple[str, np.ndarray]:
    name = data[2:18].decode("ascii", "replace").rstrip()
    count = struct.unpack_from("<I", data, 19)[0]
    body = np.frombuffer(data[39 : 39 + (count + 1) // 2 * 3], np.uint8).astype(np.int64)
    body = body[: len(body) // 3 * 3]
    x, y, z = body[0::3], body[1::3], body[2::3]
    a, b = (x << 4) | (y & 15), (z << 4) | (y >> 4)
    s = np.empty(len(a) * 2, np.int64)
    s[0::2], s[1::2] = a, b
    s = np.where(s >= 2048, s - 4096, s)[:count]
    return name, s


def convert(path: Path, emphasis: bool, max_seconds: float, level: float) -> tuple[str, np.ndarray, list[str]]:
    notes = []
    x, rate = read_wav(path)
    x = resample(x, rate, RATE)
    limit = int(max_seconds * RATE)
    if len(x) > limit:
        notes.append(f"cut to {max_seconds:.2f} s (was {len(x) / RATE:.2f} s)")
        x = x[:limit]
    if emphasis:
        x = preemphasis(x)
    peak = np.abs(x).max()
    if peak > 0:
        x = x * (2047 * level / peak)
    q = np.clip(np.round(x), -2048, 2047).astype(np.int64)
    return snd_name(path.stem), q, notes


# ---------------------------------------------------------------- disk

def read_fat12(image: bytes) -> list[tuple[bytes, bytes, bytes]]:
    """(8.3 name, data, bytes 11-21 of the entry) for each file in the root of a
    FAT12 image. Akai keeps characters 9-16 of a long name in bytes 12-19."""
    bps, spc, res, nfats, nroot = struct.unpack_from("<HBHBH", image, 11)
    spf = struct.unpack_from("<H", image, 22)[0]
    fat = image[res * bps : (res + spf) * bps]
    root = (res + nfats * spf) * bps
    first_data, cluster = root + nroot * 32, spc * bps
    out = []
    for i in range(nroot):
        e = image[root + 32 * i : root + 32 * i + 32]
        if e[0] in (0, 0xE5) or e[11] & 0x18:
            continue
        c, size, data = struct.unpack_from("<H", e, 26)[0], struct.unpack_from("<I", e, 28)[0], b""
        while 2 <= c < 0xFF8 and len(data) < size:
            data += image[first_data + (c - 2) * cluster : first_data + (c - 1) * cluster]
            o = c * 3 // 2
            v = fat[o] | fat[o + 1] << 8
            c = v >> 4 if c & 1 else v & 0xFFF
        out.append((e[:11], data[:size], e[11:22]))
    return out


def entry_tail(long_name: str, attr: int = 0) -> bytes:
    """Bytes 11-21 of a directory entry: attribute, then name characters 9-16."""
    rest = long_name[8:16]
    return bytes([attr]) + (rest.ljust(8).encode("ascii") + b"\x00\x00" if rest else bytes(10))


def fat12_720k(files: list[tuple]) -> bytes:
    """720 KB DOS image with ``files`` in the root (as make_floppy_test.fat12_720k,
    kept here so this script runs on its own)."""
    sector, per_cluster, reserved, fats, root_entries, sectors, media, fat_sectors = 512, 2, 1, 2, 112, 1440, 0xF9, 3
    if len(files) > root_entries:
        raise ValueError("too many files")
    img = bytearray(sectors * sector)
    boot = bytearray(sector)
    boot[0:3], boot[3:11] = b"\xeb\x3c\x90", b"MPC3KFRG"
    struct.pack_into("<HBHBHHBHHH", boot, 11, sector, per_cluster, reserved, fats, root_entries,
                     sectors, media, fat_sectors, 9, 2)
    boot[510:512] = b"\x55\xaa"
    img[0:sector] = boot
    entries = [0xFF0 | media & 0xF, 0xFFF]
    root = (reserved + fats * fat_sectors) * sector
    first_data, cluster = root + root_entries * 32, per_cluster * sector
    for n, f in enumerate(files):
        name83, data = f[0], f[1]
        tail = f[2] if len(f) > 2 else bytes([0x20]) + bytes(10)
        first = len(entries)
        clusters = max(1, (len(data) + cluster - 1) // cluster)
        entries += [first + k + 1 for k in range(clusters - 1)] + [0xFFF]
        img[root + n * 32 : root + n * 32 + 32] = struct.pack("<11s11sHHHI", name83, tail, 0, 0x21, first, len(data))
        at = first_data + (first - 2) * cluster
        if at + len(data) > len(img) or len(entries) > (fat_sectors * sector * 2) // 3:
            raise ValueError("files don't fit on a 720 KB disk")
        img[at : at + len(data)] = data
    fat = bytearray(fat_sectors * sector)
    for i, v in enumerate(entries):
        off = i * 3 // 2
        if i % 2 == 0:
            fat[off] = v & 0xFF
            fat[off + 1] = (fat[off + 1] & 0xF0) | (v >> 8)
        else:
            fat[off] = (fat[off] & 0x0F) | ((v & 0xF) << 4)
            fat[off + 1] = v >> 4
    for n in range(fats):
        start = (reserved + n * fat_sectors) * sector
        img[start : start + len(fat)] = fat
    return bytes(img)


# ---------------------------------------------------------------- main

def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("wavs", nargs="*", type=Path, help="WAV files")
    ap.add_argument("-o", "--out", type=Path, help="folder for the .SND files (or the WAV with --decode)")
    ap.add_argument("--img", type=Path, help="also write a 720 KB disk image with the sounds")
    ap.add_argument("--test", help="put this test build on the disk too (e.g. T32), so it boots it (needs nasm)")
    ap.add_argument("--base", type=Path, help="start the disk from the files of this image (e.g. t32.img)")
    ap.add_argument("--no-emphasis", action="store_true", help="store the WAV as is (no pre-emphasis)")
    ap.add_argument("--level", type=float, default=0.98, help="peak level, 0..1 of 12-bit full scale (default 0.98)")
    ap.add_argument("--max-seconds", type=float, default=13.0, help="cut longer sounds (default 13, standard memory)")
    ap.add_argument("--mono", action="store_true", help="mix stereo WAVs to mono (else they become stereo sounds)")
    ap.add_argument("--decode", type=Path, help=".SND file to turn back into a WAV (as MAME plays it)")
    args = ap.parse_args()

    if args.decode:
        name, s = decode_snd(args.decode.read_bytes())
        y = deemphasis(s / 2048.0) if not args.no_emphasis else s / 2048.0
        out = args.out or args.decode.with_suffix(".wav")
        write_wav(out, y / max(1.0, np.abs(y).max()), RATE)
        print(f"{args.decode.name}: '{name}', {len(s)} samples, {len(s) / RATE:.3f} s -> {out}")
        return
    if not args.wavs and not args.img:
        ap.error("give WAV files, or --decode")

    files, taken = [], set()
    for w in args.wavs:
        st = None if args.mono else convert_stereo(w, not args.no_emphasis, args.max_seconds, args.level)
        if st:
            name, l, r, notes = st
            fn = file_name83(name, taken) + ".SND"
            data = encode_snd_stereo(l, r, name)
            files.append((fn, data, name))
            print(f"{w.name} -> {fn} '{name}', STEREO, {len(l) / RATE:.2f} s, {len(data)} bytes"
                  + "".join(f"; {n}" for n in notes))
            if args.out:
                args.out.mkdir(parents=True, exist_ok=True)
                (args.out / fn).write_bytes(data)
            continue
        name, q, notes = convert(w, not args.no_emphasis, args.max_seconds, args.level)
        fn = file_name83(name, taken) + ".SND"
        data = encode_snd(q, name)
        files.append((fn, data, name))
        print(f"{w.name} -> {fn} '{name}', {len(q) / RATE:.2f} s, {len(data)} bytes"
              + "".join(f"; {n}" for n in notes))
        if args.out:
            args.out.mkdir(parents=True, exist_ok=True)
            (args.out / fn).write_bytes(data)

    if args.img:
        disk = read_fat12(args.base.read_bytes()) if args.base else []
        if args.test:
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            import make_floppy_test as mft
            ours = mft.test_files(args.test)
            names = {n for n, _ in ours} | {b"SPODMOD BIN"}
            disk = [f for f in disk if not f[0].endswith(b"SYS") and f[0] not in names]
            disk = [(n, d) for n, d in ours] + disk
        for fn, data, name in files:
            stem, _, ext = fn.partition(".")
            key = (stem.ljust(8) + ext.ljust(3)).encode("ascii")
            long_name = stem + name[len(stem):] if name.startswith(stem) else stem
            disk = [f for f in disk if f[0] != key] + [(key, data, entry_tail(long_name))]
        first = lambda f: f[0].endswith(b"SYS") or f[0] == b"SPODMOD BIN"
        disk = [f for f in disk if first(f)] + [f for f in disk if not first(f)]
        try:
            image = fat12_720k(disk)
        except ValueError:
            sys.exit("the sounds don't fit on one 720 KB disk: use fewer or shorter WAVs")
        args.img.parent.mkdir(parents=True, exist_ok=True)
        args.img.write_bytes(image)
        print(f"wrote {args.img}" + (f" (with {args.test})" if args.test else ""))


if __name__ == "__main__":
    main()
