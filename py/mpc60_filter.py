"""SpodMod's Filter page (T85, res_filter) on the PC, bit for bit.

The same integer arithmetic as the machine's render (floppy_test_t85.asm:
res_f_plan, res_f_run1, res_f_mod, res_f_coef, res_f_stage, res_f_level):
the sound read at its pitch (sound tune + pad tune, nearest sample, 4.12),
halved into 16.16, through 1-3 zero-delay state variable stages with 32-bit
saturating sums, the cutoff moved every 8 samples by the envelope and the
LFO, then the level pass (KEEP / NORM / OFF), each channel on its own as the
machine does. The tables are the machine's (filter_table.inc,
filter_mod3.inc).
"""

from __future__ import annotations

import numpy as np

CHUNK = 8                         # FILT_CHUNK
G = (
    13, 14, 15, 15, 16, 17, 19, 20, 21, 22,
    24, 25, 27, 28, 30, 32, 34, 36, 38, 41,
    43, 46, 49, 52, 55, 58, 62, 66, 70, 74,
    79, 84, 89, 95, 101, 107, 114, 121, 128, 136,
    145, 154, 164, 174, 185, 196, 208, 221, 235, 250,
    266, 282, 300, 319, 339, 360, 383, 407, 432, 459,
    488, 519, 552, 587, 624, 663, 705, 750, 798, 850,
    904, 963, 1025, 1092, 1164, 1240, 1323, 1412, 1507, 1610,
    1722, 1843, 1974, 2118, 2275, 2447, 2638, 2850, 3087, 3354,
    3657, 4007, 4413, 4895, 5475, 6193, 7108, 8321, 10023, 12606,
)                      # res_f_g: g = tan(pi fc / 40000), 4.12, Cutoff 0-99
LST = (
    168, 177, 187, 197, 208, 219, 231, 244, 257, 272,
    287, 302, 319, 336, 355, 374, 395, 417, 440, 464,
    489, 516, 545, 575, 606, 639, 675, 712, 751, 792,
    836, 882, 930, 981, 1035, 1092, 1152, 1215, 1282, 1353,
    1427, 1505, 1588, 1676, 1768, 1865, 1967, 2076, 2190, 2310,
    2437, 2571, 2712, 2861, 3019, 3185, 3360, 3545, 3739, 3945,
    4162, 4391, 4632, 4887, 5155, 5439, 5738, 6053, 6386, 6737,
    7107, 7498, 7910, 8345, 8804, 9288, 9799, 10337, 10906, 11505,
    12138, 12805, 13509, 14252, 15035, 15862, 16734, 17654, 18624, 19648,
    20728, 21868, 23070, 24338, 25677, 27088, 28577, 30148, 31806, 33554,
)                  # res_f_lst: LFO phase step x 128 per chunk, Rate 0-99
CHZ = (
    10, 11, 11, 12, 12, 13, 14, 15, 15, 16,
    17, 18, 19, 20, 21, 22, 24, 25, 26, 28,
    29, 31, 32, 34, 36, 38, 40, 42, 45, 47,
    50, 53, 55, 58, 62, 65, 69, 72, 76, 81,
    85, 90, 95, 100, 105, 111, 117, 124, 131, 138,
    145, 153, 162, 171, 180, 190, 200, 211, 223, 235,
    248, 262, 276, 291, 307, 324, 342, 361, 381, 402,
    424, 447, 471, 497, 525, 554, 584, 616, 650, 686,
    723, 763, 805, 849, 896, 945, 997, 1052, 1110, 1171,
    1236, 1303, 1375, 1451, 1530, 1615, 1703, 1797, 1896, 2000,
)                  # res_f_chz: Rate 0-99 in 1/100 Hz
TIM = (
    0, 10, 11, 12, 13, 14, 15, 16, 17, 19,
    20, 22, 23, 25, 27, 30, 32, 35, 37, 40,
    44, 47, 51, 55, 60, 64, 70, 75, 81, 88,
    95, 102, 111, 120, 129, 140, 151, 163, 176, 191,
    206, 223, 240, 260, 281, 303, 328, 354, 383, 414,
    447, 483, 522, 564, 610, 659, 712, 770, 832, 899,
    971, 1050, 1134, 1226, 1325, 1431, 1547, 1672, 1806, 1952,
    2110, 2280, 2464, 2662, 2877, 3109, 3360, 3631, 3923, 4240,
    4582, 4951, 5351, 5782, 6248, 6752, 7297, 7885, 8521, 9209,
    9951, 10754, 11621, 12558, 13571, 14665, 15848, 17126, 18507, 20000,
)                  # res_f_tim: Attack / Decay / Delay 0-99, in chunks
Q = (512, 256, 128, 64, 32, 16, 8, 4, 2, 1)   # res_f_q: tempo locks, in 128ths
SYNC = ("4bars", "2bars", "1bar", "1/2", "1/4", "1/8", "1/16", "1/32", "1/64", "1/128")
SLOPES = ("12dB", "24dB", "S950")
TYPES = ("LP", "HP", "BP")
SHAPES = ("TRI", "SIN", "SQR", "SAW", "S&H")
LEVELS = ("KEEP", "NORM", "OFF")
DEFAULTS = dict(cutoff=60, reso=0, slope=0, type=0, env=0, attack=0, decay=40, sustain=0,
                shape=0, rate=50, depth=0, delay=0, level=0, bpm=90.0)

M32 = 0xFFFFFFFF
MAX32, MIN32 = 0x7FFFFFFF, -0x80000000


def rate_text(rate: int) -> str:
    if rate > 99:
        return SYNC[rate - 100]
    h = CHZ[rate]
    return f"{h / 100:.2f}Hz" if h < 1000 else f"{h / 100:.1f}Hz"


def cutoff_hz(c: int) -> float:
    """What the Cutoff 0-99 means: 40 Hz to 16 kHz (from g = tan(pi fc / 40000))."""
    import math
    return 40000 / math.pi * math.atan(G[c] / 4096)


def _s32(x: int) -> int:
    x &= M32
    return x - (1 << 32) if x & 0x80000000 else x


def _add(a: int, b: int) -> int:
    """32-bit add with res_f_sat on overflow."""
    r = a + b
    if r > MAX32:
        return MAX32
    if r < MIN32:
        return MIN32
    return r


def _dbl(a: int) -> int:
    r = a * 2
    if r > MAX32:
        return MAX32
    if r < MIN32:
        return MIN32
    return r


def _mulq(a: int, s: int) -> int:
    """res_f_mulq: a (0.15, unsigned) x s (16.16): the high word times a,
    doubled, plus the low word times a >> 15, 32-bit wrap."""
    lo = s & 0xFFFF
    hi = s >> 16
    return _s32(((hi * a) << 1) + ((lo * a) >> 15))


def _kpow(k: int, reso: int) -> int:
    for _ in range(reso):
        k = (k * 31849 * 2 >> 16) & 0xFFFF
    return max(k, 340)


def _coef(c: int, k: int) -> tuple[int, int]:
    """res_f_coef: (a1, g / 4 as 0.15) for cutoff c and damping k (4.12)."""
    g = G[c]
    d = ((g * ((k + g) & 0xFFFF) >> 12) + 4096) & 0xFFFF
    a1 = (1 << 27) // d if d else 0xFFFF
    a1 = min(a1, 32767)      # (past 0xFFFF the 186 would fault: S950 at Cutoff 99 only)
    return a1, (g << 1) & 0xFFFF


def _stages(slope: int, reso: int) -> list[int]:
    if slope == 1:
        return [5793, _kpow(5793, reso)]
    if slope == 2:
        return [7913, 5793, _kpow(2121, reso)]
    return [_kpow(5793, reso)]


def _lfo_step(rate: int, bpm: float) -> int:
    if rate <= 99:
        return LST[rate]
    cx = Q[rate - 100]
    v = (int(round(bpm * 10)) & 0xFFFF) * 22906 >> 8
    return 0xFFFF if (v >> 16) >= cx else v // cx


class _Lfo:
    def __init__(self):
        self.rnd, self.sh, self.phl = 0x1234, 0, 0

    def wave(self, shape: int, ph: int) -> int:
        """res_f_wave: the shape at phase ph (16 bits), -128 .. 127."""
        if shape == 0:
            d = (ph << 1) & 0xFFFF
            if ph & 0x8000:
                d = ~d & 0xFFFF
            return (d >> 8) - 128
        if shape == 3:
            return (ph >> 8) - 128
        if shape == 2:
            return -128 if ph & 0x8000 else 127
        if shape == 1:
            x = ((ph >> 8) - 128) & 0xFF
            x = x - 256 if x & 0x80 else x
            v = ((128 - abs(x)) * x) >> 5
            return min(v, 127)
        wrapped = ph < self.phl
        self.phl = ph
        if wrapped:
            self.rnd = (self.rnd * 25173 + 13849) & 0xFFFF
            self.sh = self.rnd >> 8
        return self.sh - 256 if self.sh & 0x80 else self.sh


def _cut(p: dict, n: int, lfo: _Lfo, ph: int) -> int:
    """res_f_mod: this chunk's cutoff 0-99 (chunk n, LFO phase ph)."""
    env = 0
    if p["env"]:
        at = TIM[p["attack"]]
        if n < at:
            env = (n * 256) // at
        else:
            m = n - at
            dc = TIM[p["decay"]]
            s = (p["sustain"] * 256) // 99
            env = s
            if m < dc:
                env = 256 - ((256 - s) * m) // dc
    bx = (p["env"] * env) >> 8
    if p["depth"]:
        v = (p["depth"] * lfo.wave(p["shape"], ph)) >> 7
        dl = TIM[p["delay"]]
        if dl and n < dl:
            q = v * n
            v = abs(q) // dl * (1 if q >= 0 else -1)     # idiv: toward zero
        bx += v
    return max(0, min(99, p["cutoff"] + bx))


def _channel(c: np.ndarray, pitch: int, p: dict, lfo: _Lfo) -> np.ndarray:
    """res_f_run1 + res_f_level, one channel. c: 12-bit values."""
    ln = len(c)
    n_out = (ln * 4096 + pitch - 1) // pitch            # res_f_scale (rounded up)
    src = c.astype(np.int64).tolist()
    ks = _stages(p["slope"], p["reso"])
    ns = len(ks)
    a1 = [0] * ns
    g4 = [0] * ns
    ic1 = [0] * ns
    ic2 = [0] * ns
    typ = p["type"]
    k4 = [(k << 2) & 0xFFFF for k in ks]
    step = _lfo_step(p["rate"], p.get("bpm", 90.0))
    out = [0] * n_out
    pin = pout = 0
    cc = -1
    acc = 0
    ph = 0
    posi = posf = 0
    done = 0
    chunk = 0
    while done < n_out:
        cut = _cut(p, chunk, lfo, ph)
        if cut != cc:
            cc = cut
            for i in range(ns):
                a1[i], g4[i] = _coef(cut, ks[i])
        end = min(n_out, done + CHUNK)
        for j in range(done, end):
            s = (src[posi] if posi < ln else 0) << 4      # 12 bits at the top
            a = abs(s)
            if a > pin:
                pin = a
            posf += pitch
            posi += posf >> 12
            posf &= 0xFFF
            x = (s >> 1) << 16                            # 16.16, headroom
            for i in range(ns):
                v0 = x
                v3 = _add(x, -ic2[i])
                t = _dbl(_mulq(g4[i], v3))
                t = MAX32 if t == MAX32 else MIN32 if t == MIN32 else _dbl(t)
                t = _add(t, ic1[i])
                v1 = _mulq(a1[i], t)
                v2 = _dbl(_mulq(g4[i], v1))
                v2 = v2 if v2 in (MAX32, MIN32) else _dbl(v2)
                v2 = _add(v2, ic2[i])
                ic1[i] = _add(_dbl(v1), -ic1[i])
                ic2[i] = _add(_dbl(v2), -ic2[i])
                if typ == 0:
                    x = v2
                else:
                    kv = _dbl(_mulq(k4[i], v1))
                    x = kv if typ == 2 else _add(v0, -_add(kv, v2))
            hi = x >> 16
            o = hi * 2
            if o > 32767 or o < -32768:                   # shl ax,1 overflowed
                o = 0x7FF0 if hi >= 0 else -0x8000
            a = abs(o)
            if a > 32767:
                a = 32767
            if a > pout:
                pout = a
            out[j] = (o & 0xFFF0) - (0x10000 if o & 0x8000 else 0)
        chunk += 1
        acc = (acc + step) & M32
        ph = (acc >> 7) & 0xFFFF
        done = end
    o16 = np.array(out, dtype=np.int64)
    lvl = p["level"]
    if lvl != 2 and pout >= 16:
        tgt = 0x7FF0 if lvl == 1 else pin
        num = tgt << 12
        g = 0xFFFF if (num >> 16) >= pout else num // pout
        if not (4096 - 40 <= g <= 4096 + 40):
            sg = o16 < 0
            m = np.abs(o16) * g
            v = np.where(m >> 16 >= 0x0800, 0x7FF0, np.minimum(m >> 12, 0x7FF0))
            v = np.where(sg, -v, v)
            o16 = v - (v & 0xF)                           # and 0xFFF0 (after neg)
    return (o16 >> 4).astype(np.int16)


def render(chans: list[np.ndarray], pitch: int, prm: dict) -> list[np.ndarray]:
    p = {**DEFAULTS, **{k: v for k, v in prm.items() if v is not None}}
    for k in ("cutoff", "reso", "attack", "decay", "sustain", "depth", "delay"):
        p[k] = max(0, min(99, int(p[k])))
    p["env"] = max(-99, min(99, int(p["env"])))
    p["rate"] = max(0, min(109, int(p["rate"])))
    for k, n in (("slope", 3), ("type", 3), ("shape", 5), ("level", 3)):
        p[k] = int(p[k]) % n
    lfo = _Lfo()
    return [_channel(c, pitch, p, lfo) for c in chans]
