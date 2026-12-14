"""MPC60 Studio audio engine: sounds as the MPC60 holds them, and what it does
to them.

Everything here works on the MPC60's own data: 12-bit samples at 40 kHz,
pre-emphasised (the L4003 plays them through a de-emphasis filter), as in
sample memory and in .SND files. A WAV is converted to that once, when it
comes in (to_mpc); every edit after that (trim, slices, Rate, Boost ...)
works on those 12-bit values, in integers, the way SpodMod's renders do on
the machine. play() emulates the L4003 playing a sound on a pad (nearest
sample stepping at the 4.12 pitch, the de-emphasis filter, the envelope), for
listening on the PC.
"""

from __future__ import annotations

import io
import struct
import wave
from dataclasses import dataclass, field

import math

import numpy as np

try:
    from scipy.signal import lfilter, resample_poly
except ImportError:  # slower fallbacks
    lfilter = None
    resample_poly = None

RATE = 40000
A_POLE = 0x9E227 / (1 << 20)
B_NOW = 0x5B708 / (1 << 20)
C_PREV = 0x645D / (1 << 20)
GAIN = 19 / 16
MEMORY_SECONDS = 26.2  # the MPC60's sample memory with the EXM003 expansion
MEMORY_SAMPLES = int(MEMORY_SECONDS * RATE)
TUNE_MIN, TUNE_MAX = -480, 240  # SpodMod's voice pitch range (1/10 semitone)


# ------------------------------------------------------------------ sounds

@dataclass
class Sound:
    """A sound as the MPC60 holds it: chans = 1 or 2 int arrays, -2048..2047."""
    name: str
    chans: list
    tune: int = 0          # the sound's own tune (header), 1/10 semitone
    level: int = 100

    @property
    def stereo(self) -> bool:
        return len(self.chans) == 2

    @property
    def length(self) -> int:
        return len(self.chans[0])

    @property
    def samples(self) -> int:
        """Sample memory taken (stereo twice)."""
        return self.length * len(self.chans)

    def copy(self, name: str | None = None) -> "Sound":
        return Sound(name or self.name, [c.copy() for c in self.chans], self.tune, self.level)


def _unpack12(body: bytes, count: int) -> np.ndarray:
    b = np.frombuffer(body[: (count + 1) // 2 * 3], np.uint8).astype(np.int32)
    b = b[: len(b) // 3 * 3]
    x, y, z = b[0::3], b[1::3], b[2::3]
    a, c = (x << 4) | (y & 15), (z << 4) | (y >> 4)
    s = np.empty(len(a) * 2, np.int32)
    s[0::2], s[1::2] = a, c
    return np.where(s >= 2048, s - 4096, s)[:count].astype(np.int16)


def _pack12(s: np.ndarray) -> bytes:
    v = s.astype(np.int32) & 0xFFF
    if len(v) % 2:
        v = np.append(v, 0)
    a, b = v[0::2], v[1::2]
    body = np.empty(len(v) // 2 * 3, np.uint8)
    body[0::3] = a >> 4
    body[1::3] = ((b & 15) << 4) | (a & 15)
    body[2::3] = b >> 4
    return body.tobytes()


def from_snd(data: bytes) -> Sound:
    """An MPC60 .SND (01 01) or MPC3000 / 3.15 one (01 82, 01 02)."""
    if len(data) < 39 or data[0] != 1:
        raise ValueError("not an MPC sound")
    name = data[2:18].decode("ascii", "replace").rstrip(" \x00")
    if data[1] & 0x7F == 2:
        level, tune, stereo = data[19], struct.unpack_from("<b", data, 20)[0], data[21]
        n = struct.unpack_from("<I", data, 30)[0]
        if data[1] & 0x80:
            s = _unpack12(data[38:], n * (2 if stereo else 1))
            chans = [s[:n], s[n : 2 * n]] if stereo else [s]
        else:  # 16-bit 44.1 kHz (MPC3000): to the MPC60's form
            s = np.frombuffer(data[38 : 38 + n * 2 * (2 if stereo else 1)], "<i2").astype(np.float64)
            chs = [s[:n], s[n : 2 * n]] if stereo else [s]
            chans = [_to12(preemph(resample(c / 32768.0, 44100))) for c in chs]
        return Sound(name, chans, tune, level or 100)
    count = struct.unpack_from("<I", data, 19)[0]
    level, tune = data[31], struct.unpack_from("<h", data, 32)[0]   # as the MPC60 writes them
    return Sound(name, [_unpack12(data[39:], count)], max(-480, min(240, tune)), level or 100)


def to_snd(s: Sound) -> bytes:
    """The .SND 3.15 loads fastest: 01 82 (12-bit packed, 40 kHz), mono or
    stereo, with the sound's tune; a mono sound as the MPC60's own 01 01, its
    tune and level where the MPC60 puts them (checked against a .SND the
    machine saved)."""
    name = s.name.upper().ljust(16)[:16].encode("ascii")
    n = s.length
    if not s.stereo:   # the MPC60's own form, level at 31 and tune (int16) at 32 as it writes them
        c = s.chans[0]
        count = n + (n % 2)
        head = (b"\x01\x01" + name + b"\x00" + struct.pack("<IHH", count, 0, min(count // 40, 0xFFFF))
                + b"\x00\x00\x14\x00" + bytes([min(100, max(0, s.level))]) + struct.pack("<h", s.tune)
                + bytes(4) + b"\x64")
        return head + _pack12(c)
    head = (b"\x01\x82" + name + b"\x00" + bytes([min(100, max(0, s.level)), s.tune & 0xFF, 1 if s.stereo else 0])
            + struct.pack("<IIII", 0, n, n, 0))
    return head + _pack12(np.concatenate(s.chans))


# ------------------------------------------------------------------ WAV in

def resample(x: np.ndarray, rate: int, filtered: bool = True) -> np.ndarray:
    """To 40 kHz. filtered=False: no anti-aliasing filter at all, each 40 kHz
    sample is the source sample at or just before its time (drop-sample, as
    the old samplers): what lies above 20 kHz folds back down (aliasing)."""
    if rate == RATE:
        return x
    if not filtered:
        idx = (np.arange(int(len(x) * RATE / rate)) * rate) // RATE
        return x[np.minimum(idx, len(x) - 1)]
    if resample_poly is not None:
        from math import gcd
        g = gcd(RATE, rate)
        return resample_poly(x, RATE // g, rate // g)
    t = np.arange(int(len(x) * RATE / rate)) * rate / RATE
    return np.interp(t, np.arange(len(x)), x)


def preemph(y: np.ndarray) -> np.ndarray:
    """The exact inverse of the L4003's de-emphasis (as wav2snd.preemphasis)."""
    b = [1 / (GAIN * B_NOW), -A_POLE / (GAIN * B_NOW)]
    a = [1, C_PREV / B_NOW]
    if lfilter is not None:
        return lfilter(b, a, y)
    u = np.empty_like(y)
    s_prev = 0.0
    for i, v in enumerate(y.tolist()):
        s = (v / GAIN - C_PREV * s_prev) / B_NOW
        u[i] = s - A_POLE * s_prev
        s_prev = s
    return u


def deemph(u: np.ndarray) -> np.ndarray:
    if lfilter is not None:
        return lfilter([GAIN * B_NOW, GAIN * C_PREV], [1, -A_POLE], u)
    out = np.empty_like(u)
    p = 0.0
    for i, v in enumerate(u.tolist()):
        s = v + A_POLE * p
        out[i] = GAIN * (B_NOW * s + C_PREV * p)
        p = s
    return out


def _to12(u: np.ndarray, peak: float | None = None, level: float = 0.98) -> np.ndarray:
    m = float(np.abs(u).max()) if peak is None else peak
    g = 2047 * level / m if m > 0 else 0
    return np.clip(np.round(u * g), -2048, 2047).astype(np.int16)


def read_wav(data: bytes) -> tuple[list[np.ndarray], int]:
    """Channels (float, -1..1) and rate of a WAV (8/16/24/32-bit int, 32-bit
    float)."""
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise ValueError("not a WAV file")
    pos, fmt, raw = 12, None, None
    while pos + 8 <= len(data):
        cid, size = data[pos : pos + 4], struct.unpack_from("<I", data, pos + 4)[0]
        body = data[pos + 8 : pos + 8 + size]
        if cid == b"fmt ":
            fmt = struct.unpack_from("<HHIIHH", body)
        elif cid == b"data":
            raw = body
        pos += 8 + size + (size & 1)
    if fmt is None or raw is None:
        raise ValueError("WAV incomplet")
    tag, ch, rate, _, align, bits = fmt
    if tag == 0xFFFE:
        tag = 3 if bits == 32 and struct.unpack_from("<H", data, data.find(b"fmt ") + 8 + 24)[0] == 3 else 1
    n = len(raw) // align
    raw = raw[: n * align]
    if tag == 3:
        x = np.frombuffer(raw, "<f4" if bits == 32 else "<f8").astype(np.float64)
    elif bits == 8:
        x = (np.frombuffer(raw, np.uint8).astype(np.float64) - 128) / 128
    elif bits == 16:
        x = np.frombuffer(raw, "<i2").astype(np.float64) / 32768
    elif bits == 24:
        b = np.frombuffer(raw, np.uint8).reshape(-1, 3).astype(np.int32)
        v = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
        x = np.where(v >= 1 << 23, v - (1 << 24), v).astype(np.float64) / (1 << 23)
    elif bits == 32:
        x = np.frombuffer(raw, "<i4").astype(np.float64) / (1 << 31)
    else:
        raise ValueError(f"{bits}-bit WAV not supported")
    x = x.reshape(-1, ch)
    return [x[:, i] for i in range(ch)], rate


def _ext80(b: bytes) -> float:
    """An AIFF sample rate: an 80-bit IEEE extended float."""
    exp = ((b[0] & 0x7F) << 8) | b[1]
    mant = int.from_bytes(b[2:10], "big")
    if exp == 0 and mant == 0:
        return 0.0
    v = mant * 2.0 ** (exp - 16383 - 63)
    return -v if b[0] & 0x80 else v


def read_aiff(data: bytes) -> tuple[list[np.ndarray], int]:
    """Channels (float, -1..1) and rate of an AIFF / AIFF-C (8/16/24/32-bit
    big-endian, 'sowt' little-endian, 32/64-bit float)."""
    if data[:4] != b"FORM" or data[8:12] not in (b"AIFF", b"AIFC"):
        raise ValueError("not an AIFF file")
    pos, comm, raw, comp = 12, None, None, b"NONE"
    while pos + 8 <= len(data):
        cid, size = data[pos : pos + 4], struct.unpack_from(">I", data, pos + 4)[0]
        body = data[pos + 8 : pos + 8 + size]
        if cid == b"COMM":
            comm = struct.unpack_from(">hIh", body)
            rate = _ext80(body[8:18])
            if data[8:12] == b"AIFC" and len(body) >= 22:
                comp = body[18:22]
        elif cid == b"SSND":
            off = struct.unpack_from(">I", body)[0]
            raw = body[8 + off :]
        pos += 8 + size + (size & 1)
    if comm is None or raw is None:
        raise ValueError("AIFF incomplet")
    ch, _, bits = comm
    comp = comp.upper()
    if comp in (b"FL32", b"FL64"):
        w = 4 if comp == b"FL32" else 8
        n = len(raw) // (w * ch) * w * ch
        x = np.frombuffer(raw[:n], ">f4" if w == 4 else ">f8").astype(np.float64)
    elif comp in (b"NONE", b"TWOS", b"SOWT"):
        w = (bits + 7) // 8
        n = len(raw) // (w * ch) * w * ch
        raw = raw[:n]
        le = comp == b"SOWT"
        if w == 1:
            x = np.frombuffer(raw, np.int8).astype(np.float64) / 128
        elif w == 2:
            x = np.frombuffer(raw, "<i2" if le else ">i2").astype(np.float64) / 32768
        elif w == 3:
            b = np.frombuffer(raw, np.uint8).reshape(-1, 3).astype(np.int32)
            v = (b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)) if le else ((b[:, 0] << 16) | (b[:, 1] << 8) | b[:, 2])
            x = np.where(v >= 1 << 23, v - (1 << 24), v).astype(np.float64) / (1 << 23)
        elif w == 4:
            x = np.frombuffer(raw, "<i4" if le else ">i4").astype(np.float64) / (1 << 31)
        else:
            raise ValueError(f"{bits}-bit AIFF not supported")
    else:
        raise ValueError(f"compressed AIFF ({comp.decode('latin-1')}) not supported")
    x = x.reshape(-1, ch)
    return [x[:, i] for i in range(ch)], int(round(rate))


def read_audio(data: bytes) -> tuple[list[np.ndarray], int]:
    """A WAV or an AIFF, by its header."""
    if data[:4] == b"FORM":
        return read_aiff(data)
    return read_wav(data)


def wav_to_sound(data: bytes, name: str, max_seconds: float | None = MEMORY_SECONDS,
                 filtered: bool = True) -> Sound:
    """A WAV as the MPC60 would hold it: 40 kHz, pre-emphasised, 12-bit, its
    peak at 98 % (as wav2snd.py / envoyer-zulu). Two channels that differ
    stay stereo. filtered=False: converted with no anti-aliasing filter.
    max_seconds=None: kept whole (to be cut in the editor before going to
    the MPC, whose memory holds MEMORY_SECONDS)."""
    chans, rate = read_audio(data)
    if len(chans) > 2:
        chans = chans[:2]
    if len(chans) == 2 and np.allclose(chans[0], chans[1], atol=1e-4):
        chans = [chans[0]]
    lim = None if max_seconds is None else int(max_seconds * RATE / len(chans))
    us = [preemph(resample(c, rate, filtered))[:lim] for c in chans]
    peak = max(float(np.abs(u).max()) for u in us) or 1.0
    return Sound(name, [_to12(u, peak) for u in us])


def wav_bytes(chans: list[np.ndarray], rate: int = RATE) -> bytes:
    """Float channels (-1..1) as a 16-bit WAV."""
    m = max(float(np.abs(c).max()) if len(c) else 0.0 for c in chans)
    g = 1.0 if m <= 0.999 else 0.999 / m
    pcm = np.stack([np.clip(np.round(c * g * 32767), -32768, 32767) for c in chans], axis=1)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(len(chans))
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.astype("<i2").tobytes())
    return buf.getvalue()


def export_wav(s: Sound) -> bytes:
    """The sound as the MPC60 plays it at Tune 0 (de-emphasised), 40 kHz."""
    return wav_bytes([deemph(c.astype(np.float64) / 2048) for c in s.chans])


# ------------------------------------------------------------------ playback

def pitch(tune: int) -> int:
    """SpodMod's res_pitch: the 4.12 pitch for a tune (1/10 semitone), from
    3.15's table (= round(4096 x 2^(t/120)), t in -120 .. +60) and octave
    shifts, rounded as the machine does."""
    t = max(TUNE_MIN, min(TUNE_MAX, int(tune)))
    octs = 0
    while t < -120:
        t += 120
        octs -= 1
    while t > 60:
        t -= 120
        octs += 1
    p = round(4096 * 2 ** (t / 120))
    if octs < 0:
        k = -octs
        return (p + (1 << (k - 1))) >> k
    return p << octs


def _step_read(c: np.ndarray, p: int) -> np.ndarray:
    """The L4003 / SpodMod render reading: sample k at floor(k x p / 4096),
    nearest, no interpolation."""
    n = (len(c) * 4096 + p - 1) // p
    idx = (np.arange(n, dtype=np.int64) * p) >> 12
    return c[np.minimum(idx, len(c) - 1)]


def play(s: Sound, tune: int = 0, attack: int = 0, decay: int = 6, dcymd: int = 0,
         level: int = 100, start: int = 0, end: int | None = None) -> bytes:
    """A pad hit, as WAV: the sound read at its pitch (sound + pad tune) the
    way the L4003 steps through it, de-emphasised, with the pad's Attack
    (ms, 3.15's time table) and, in Dcy md START, its Decay. Approximate
    envelope; exact stepping."""
    p = pitch(s.tune + tune)
    out = []
    for c in s.chans:
        c = c[start:end]
        x = _step_read(c, p).astype(np.float64) / 2048
        y = deemph(x)
        n = len(y)
        env = np.ones(n)
        a = int((attack * attack + 1) // 2 * RATE / 1000)
        if a > 1:
            m = min(a, n)
            env[:m] = np.linspace(0, 1, a)[:m]
        if dcymd == 1:  # START: decays from the start
            d = max(1, int(((decay * decay + 1) // 2) * RATE / 100))
            env *= np.clip(1 - np.arange(n) / d, 0, 1)
        out.append(y * env * level / 100)
    if len(out) == 1:
        out = [out[0], out[0]]
    return wav_bytes(out)


# ------------------------------------------------------------------ edits

def rate_steps_khz(n: int) -> float:
    return 40.0 * 2 ** (-n / 120)


def fx_rate(s: Sound, n: int, bits: int = 12) -> tuple[Sound, int]:
    """SpodMod's Compress page (T86), bit for bit: the sound read n steps
    faster with the sound's own tune baked in (res_pitch(T + n)), nearest
    sample, no filter, no level pass; the new sound's tune 0, so it plays
    higher, as before T83 (detuning the pad after adds aliasing). Returns it
    and 0 (the pad's Tune is not touched)."""
    p = pitch(s.tune + n)
    bits = max(1, min(12, int(bits)))
    mask = np.int16(-(1 << (12 - bits)))  # T84's write mask 0xFFFF << (16 - bits), on 12 bits
    chans = [_step_read(c, p) & mask for c in s.chans]
    out = Sound(s.name, chans, 0, s.level)    # T86: tune 0, it plays n steps higher
    return out, 0                              # and the pad's Tune is left alone


def fx_channel(s: Sound, which: str) -> Sound:
    """A stereo sound kept as one side (L / R) or both mixed (MIX: (L + R) / 2,
    in integers): a mono sound, half the memory."""
    if not s.stereo:
        raise ValueError("this sound is already mono")
    l, r = s.chans
    if which == "L":
        c = l.copy()
    elif which == "R":
        c = r.copy()
    else:
        c = ((l.astype(np.int32) + r.astype(np.int32)) >> 1).astype(np.int16)
    return Sound(s.name, [c], s.tune, s.level)


WIDE_TYPES = ["HAAS", "DETUNE"]


def fx_wide(s: Sound, kind: str = "DETUNE", amount: float = 8.0) -> Sound:
    """A mono sound made stereo (twice the memory), in the way 80s / 90s
    racks did it, on the 12-bit values in integers:
    HAAS    the right side late by `amount` ms (1-40): the sound opens to one
            side, the classic delay trick;
    DETUNE  left `amount` cents up, right as much down (1-50), each mixed half
            with the dry sound: the SPX90 / H3000 micro-pitch "wide" trick, the
            pitch read nearest sample as the MPC60 does."""
    if s.stereo:
        raise ValueError("this sound is already stereo")
    x = s.chans[0].astype(np.int32)
    n = len(x)
    if kind == "HAAS":
        d = max(1, int(round(min(40.0, max(1.0, amount)) * RATE / 1000)))
        l = np.concatenate([x, np.zeros(d, np.int32)])
        r = np.concatenate([np.zeros(d, np.int32), x])
    else:
        cents = min(50.0, max(1.0, amount))
        out = []
        for sign in (1, -1):
            p = int(round(4096 * 2 ** (sign * cents / 1200)))
            idx = (np.arange(n, dtype=np.int64) * p) >> 12
            wet = np.where(idx < n, x[np.minimum(idx, n - 1)], 0)
            out.append((x + wet) >> 1)
        l, r = out
    return Sound(s.name, [np.clip(l, -2048, 2047).astype(np.int16),
                          np.clip(r, -2048, 2047).astype(np.int16)], s.tune, s.level)


STRETCH_MODES = ["RAW", "SMOOTH"]


def _cyclic(y: np.ndarray, pct: float, dtime_ms: float, mode: str) -> np.ndarray:
    """The MPC60XL Stretch page's render (S950-style cyclic stretch): the sound is cut
    into grains of D-Time ms; grain k of the result starts at k x G x 100 / Stretch in
    the source (16.16 step), so 200 % plays each stretch of sound twice and 50 % skips
    every other one, at the same pitch. RAW splices the grains straight; SMOOTH fades
    each new grain in over the continuation of the one before (a quarter of a grain,
    10 ms at most)."""
    n = len(y)
    g = max(1, int(dtime_ms * RATE / 1000))
    step = int(g * 100 * 65536 / pct)                    # source step a grain, 16.16
    m = int(n * pct / 100)
    i = np.arange(m, dtype=np.int64)
    k, j = i // g, i % g
    src = ((k * step) >> 16) + j
    x = y.astype(np.int32)
    new = np.where(src < n, x[np.minimum(src, n - 1)], 0)
    if mode != "SMOOTH":
        return new.astype(np.int16)
    f = min(g // 4, RATE // 100)
    if f < 1:
        return new.astype(np.int16)
    old_src = (((k - 1) * step) >> 16) + g + j           # where the grain before would go on
    old = np.where((k > 0) & (old_src < n), x[np.clip(old_src, 0, n - 1)], 0)
    fade = (j < f) & (k > 0)
    out = np.where(fade, old + (new - old) * j // f, new)
    return np.clip(out, -2048, 2047).astype(np.int16)


def stretch_sync(seconds: float, bpm: float, bars: int = 0) -> tuple[float, int, float]:
    """Sync: the Stretch % that brings a loop of `seconds` to `bpm`, for `bars` bars of
    4 beats (0 = AUTO: 1, 2, 4, 8 or 16, the one needing the least stretch).
    Returns (stretch %, bars, the loop's own BPM)."""
    best = None
    for b in ([bars] if bars else [1, 2, 4, 8, 16]):
        loop_bpm = b * 240.0 / max(1e-6, seconds)
        pct = 100.0 * loop_bpm / bpm
        if best is None or abs(math.log(pct / 100)) < abs(math.log(best[0] / 100)):
            best = (pct, b, loop_bpm)
    return best


def fx_stretch(s: Sound, pad_tune: int = 0, pct: float = 100.0, dtime_ms: float = 60.0,
               mode: str = "SMOOTH") -> Sound:
    """Time stretch, as the MPC60XL's Stretch page (Type STRETCH): Stretch 50-200 %,
    D-Time 10-500 ms, Mode RAW / SMOOTH. The pad's Tune is baked in (the sound is read
    at its pitch, nearest sample), as "Do it" does on the MPC."""
    pct = min(200.0, max(50.0, round(pct * 10) / 10))
    dt = min(500.0, max(10.0, dtime_ms))
    p = pitch(s.tune + pad_tune)
    return Sound(s.name, [_cyclic(_step_read(c, p), pct, dt, mode) for c in s.chans], 0, s.level)


def fx_pitch(s: Sound, pad_tune: int = 0, semitones: int = 0, dtime_ms: float = 60.0,
             mode: str = "SMOOTH") -> Sound:
    """Pitch shift, as the Stretch page's Type PITCH (-12 .. +12 semitones, the S950 way):
    the sound is read at the shifted pitch (Tune + 10 x semitones), then stretched by
    shifted / plain pitch with the same grains, so it keeps its length."""
    st = int(min(12, max(-12, round(semitones))))
    dt = min(500.0, max(10.0, dtime_ms))
    plain = pitch(s.tune + pad_tune)
    shifted = pitch(s.tune + pad_tune + 10 * st)
    ratio = (shifted << 14) // plain                     # x 16384, as res_ssqp
    pct = ratio * 100 / 16384
    return Sound(s.name, [_cyclic(_step_read(c, shifted), pct, dt, mode) for c in s.chans], 0, s.level)


EMPH_TYPES = ["EMPH+", "EMPH-"]


def fx_emphasis(s: Sound, kind: str = "EMPH+") -> Sound:
    """Emphasis, as the MPC60XL's page (the TX16W Typhoon's Emph+ / Emph-), on the 16-bit
    word (the 12 bits at the top), in integers. EMPH+: e = x - s, s = e / 2, y = e + s
    (treble up to +9.5 dB at the top); EMPH-: t = x / 3, y = 2t + the last t (its exact
    inverse). Held at full scale."""
    chans = []
    for c in s.chans:
        x = (c.astype(np.int64) << 4).tolist()
        y = [0] * len(x)
        if kind == "EMPH+":
            st = 0
            for i, v in enumerate(x):
                e = v - st
                st = e >> 1
                y[i] = e + st
        else:
            last = 0
            for i, v in enumerate(x):
                t = (v * 0x5555) >> 16
                y[i] = 2 * t + last
                last = t
        out = np.clip(np.array(y, dtype=np.int64), -32768, 32767) >> 4
        chans.append(out.astype(np.int16))
    return Sound(s.name, chans, s.tune, s.level)


def fx_reverse(s: Sound) -> Sound:
    return Sound(s.name, [c[::-1].copy() for c in s.chans], s.tune, s.level)


def fx_normalize(s: Sound, level: float = 0.98) -> Sound:
    m = max(int(np.abs(c.astype(np.int32)).max()) for c in s.chans) or 1
    g = int(round(2047 * level)) * 4096 // m  # 4.12, as res_f_level
    return Sound(s.name, [np.clip((c.astype(np.int32) * g) >> 12, -2048, 2047).astype(np.int16)
                          for c in s.chans], s.tune, s.level)


BOOST_TYPES = ["SOFT", "WARM", "HARD"]


def fx_boost(s: Sound, drive_db: float, kind: str = "SOFT") -> Sound:
    """Boost, in the ASR-10 spirit: gain, then the peaks rounded (SOFT),
    rounded unevenly for even harmonics (WARM) or cut (HARD), on the 12-bit
    values, in integers (a 4096-entry curve looked up, as a 1990 sampler
    would), then back to 98 % peak."""
    g = 10 ** (drive_db / 20)
    x = np.arange(-2048, 2048, dtype=np.float64) / 2048 * g
    if kind == "HARD":
        y = np.clip(x, -1, 1)
    elif kind == "WARM":
        t = np.tanh(x)
        y = t + 0.12 * t * t  # the squared part: even harmonics
    else:
        y = np.tanh(x)
    curve = np.round(y / max(1e-9, np.abs(y).max()) * 2007).astype(np.int16)
    chans = [curve[c.astype(np.int32) + 2048] for c in s.chans]
    return Sound(s.name, chans, s.tune, s.level)


def trim(s: Sound, a: int, b: int, name: str | None = None) -> Sound:
    return Sound(name or s.name, [c[a:b].copy() for c in s.chans], s.tune, s.level)


def zero_cross(c: np.ndarray, i: int, win: int = 400) -> int:
    """The nearest zero crossing to i within win samples (i if none)."""
    lo, hi = max(1, i - win), min(len(c) - 1, i + win)
    seg = c[lo - 1 : hi].astype(np.int32)
    z = np.nonzero((seg[:-1] <= 0) & (seg[1:] > 0) | (seg[:-1] >= 0) & (seg[1:] < 0))[0] + lo
    if not len(z):
        return i
    return int(z[np.argmin(np.abs(z - i))])


def transients(s: Sound, sensitivity: float = 0.5, min_gap_ms: float = 60) -> list[int]:
    """Attack positions (samples): blocks of 64 samples whose energy jumps
    over the recent level; sensitivity 0..1 (1 = the most cuts); each moved
    to the attack's first sample and 5 ms before it (as SpodMod's transient
    chop, T71)."""
    c = np.abs(s.chans[0].astype(np.float64))
    if s.stereo:
        c = np.maximum(c, np.abs(s.chans[1].astype(np.float64)))
    B = 64
    nb = len(c) // B
    if nb < 4:
        return [0]
    e = c[: nb * B].reshape(nb, B).max(axis=1)
    # the recent level: a slow follower of the block peaks
    slow = np.empty(nb)
    acc = e[0]
    for k in range(nb):
        slow[k] = acc
        acc = max(e[k], acc * 0.86)
    thr = 1.25 + (1 - sensitivity) * 3.0
    floor = 40 + (1 - sensitivity) * 300
    gap = int(min_gap_ms * RATE / 1000 / B)
    cuts, last = [0], -gap
    for k in range(1, nb):
        if e[k] > floor and e[k] > slow[k] * thr and k - last >= gap:
            cuts.append(k)
            last = k
    out = [0]
    pre = int(0.005 * RATE)
    for k in cuts[1:]:
        a = k * B
        seg = c[max(0, a - B) : a + 8 * B]  # the attack's peak, then its first sample
        lvl = seg.max() * 0.3
        first = max(0, a - B) + int(np.argmax(seg > lvl))
        out.append(max(0, first - pre))
    return sorted(set(out))


def peaks(s: Sound, a: int, b: int, cols: int) -> list:
    """Min / max per column of [a, b) (chan 0, and 1 if stereo), for drawing."""
    res = []
    for c in s.chans:
        seg = c[a:b].astype(np.int32)
        if len(seg) == 0:
            res.append([[0, 0]] * cols)
            continue
        edges = np.linspace(0, len(seg), cols + 1).astype(int)
        mn = [int(seg[edges[i]:max(edges[i] + 1, edges[i + 1])].min()) for i in range(cols)]
        mx = [int(seg[edges[i]:max(edges[i] + 1, edges[i + 1])].max()) for i in range(cols)]
        res.append([mn, mx])
    return res
