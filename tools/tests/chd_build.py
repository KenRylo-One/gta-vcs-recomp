"""Test-only CHD v5 writer: builds small CHDs the way MAME's chdman lays them out, so tools/chd.py can be checked
without game data. Not a general chdman: one compressed map with fixed 4-bit codes, codecs chosen per hunk.

Formats followed: MAME src/lib/util/chd.cpp (v5 header, compressed map), chdcodec.cpp (zlib / lzma / CD codecs),
huffman.cpp (the map's tree, RLE form), cdrom.h (2448-byte CD frames: 2352 sector + 96 subcode).
"""
import binascii
import lzma
import struct
import zlib

CD_FRAME = 2448
CD_SECTOR = 2352
CD_SUB = 96

# map entry types (chd.cpp)
TYPE0, TYPE1, TYPE2, TYPE3, NONE, SELF = 0, 1, 2, 3, 4, 5


class BitWriter:
    def __init__(self):
        self.bits = []

    def write(self, value, count):
        for i in range(count - 1, -1, -1):
            self.bits.append((value >> i) & 1)

    def data(self):
        bits = self.bits + [0] * (-len(self.bits) % 8)
        return bytes(int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8))


def crc16(data):
    return binascii.crc_hqx(data, 0xFFFF)


def deflate(data):
    c = zlib.compressobj(9, zlib.DEFLATED, -15)
    return c.compress(data) + c.flush()


def lzma_raw(data):
    return lzma.compress(data, format=lzma.FORMAT_RAW,
                         filters=[{"id": lzma.FILTER_LZMA1, "dict_size": 1 << 16, "lc": 3, "lp": 0, "pb": 2}])


def flac_frames(samples, blocksize):
    """Interleaved 16-bit stereo `samples` as FLAC frames with VERBATIM subframes (no stream header, as in a CHD)."""
    out = b""
    frames = len(samples) // 2
    for num, start in enumerate(range(0, frames, blocksize)):
        n = min(blocksize, frames - start)
        bw = BitWriter()
        bw.write(0x3FFE, 14)
        bw.write(0, 1)
        bw.write(0, 1)               # fixed block size
        bw.write(7, 4)               # block size: 16 bits at the end of the header
        bw.write(9, 4)               # 44.1 kHz
        bw.write(1, 4)               # two independent channels
        bw.write(4, 3)               # 16 bits per sample
        bw.write(0, 1)
        bw.write(num, 8)             # frame number (UTF-8, < 0x80)
        bw.write(n - 1, 16)
        header = bw.data()
        crc8 = 0
        for b in header:
            crc8 ^= b
            for _ in range(8):
                crc8 = ((crc8 << 1) ^ 0x07) & 0xFF if crc8 & 0x80 else (crc8 << 1) & 0xFF
        bw.write(crc8, 8)
        for ch in range(2):
            bw.write(0, 1)
            bw.write(1, 6)           # VERBATIM
            bw.write(0, 1)
            for i in range(n):
                bw.write(samples[(start + i) * 2 + ch] & 0xFFFF, 16)
        body = bw.data()
        crc = 0
        for b in body:
            crc ^= b << 8
            for _ in range(8):
                crc = ((crc << 1) ^ 0x8005) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
        out += body + struct.pack(">H", crc)
    return out


def _rice(bw, values, k):
    for r in values:
        u = 2 * r if r >= 0 else -2 * r - 1
        for _ in range(u >> k):
            bw.write(0, 1)
        bw.write(1, 1)
        bw.write(u & ((1 << k) - 1), k)


def _subframe(bw, s, bps, spec):
    """spec: {"kind": "constant" | "verbatim" | "fixed" | "lpc", "order": n (fixed), "coefs": [...], "shift": n,
    "precision": n (lpc), "wasted": n (optional)}."""
    kind = spec["kind"]
    wasted = spec.get("wasted", 0)
    if wasted:
        assert all(v % (1 << wasted) == 0 for v in s)
        s = [v >> wasted for v in s]
        bps -= wasted
    bw.write(0, 1)
    if kind == "constant":
        assert len(set(s)) == 1
        bw.write(0, 6)
    elif kind == "verbatim":
        bw.write(1, 6)
    elif kind == "fixed":
        bw.write(8 + spec["order"], 6)
    else:
        bw.write(31 + len(spec["coefs"]), 6)
    bw.write(1 if wasted else 0, 1)
    if wasted:  # unary: wasted - 1 zeros, then a one
        for _ in range(wasted - 1):
            bw.write(0, 1)
        bw.write(1, 1)
    mask = (1 << bps) - 1
    if kind == "constant":
        bw.write(s[0] & mask, bps)
        return
    if kind == "verbatim":
        for v in s:
            bw.write(v & mask, bps)
        return
    if kind == "fixed":
        coefs, shift = [[], [1], [2, -1], [3, -3, 1], [4, -6, 4, -1]][spec["order"]], 0
    else:
        coefs, shift = spec["coefs"], spec["shift"]
    order = len(coefs)
    res = [s[i] - (sum(c * s[i - 1 - j] for j, c in enumerate(coefs)) >> shift) for i in range(order, len(s))]
    for v in s[:order]:
        bw.write(v & mask, bps)
    if kind == "lpc":
        prec = spec["precision"]
        bw.write(prec - 1, 4)
        bw.write(shift & 0x1F, 5)
        for c in coefs:
            bw.write(c & ((1 << prec) - 1), prec)
    # residual: method 0, partition order 1 (two partitions, each with its own Rice parameter)
    bw.write(0, 2)
    bw.write(1, 4)
    split = (len(s) >> 1) - order
    for part in (res[:split], res[split:]):
        mean = sum(abs(v) for v in part) // max(1, len(part))
        k = min(14, mean.bit_length())
        bw.write(k, 4)
        _rice(bw, part, k)


def flac_encode(samples, blocksize, plans):
    """Interleaved 16-bit stereo `samples` as FLAC frames; frame i uses plans[i % len(plans)] = (channel assignment,
    spec of the first subframe, spec of the second). Assignment 1: left / right; 8: left / side; 9: side / right;
    10: mid / side. Covers what tools/chd.py decodes: CONSTANT, VERBATIM, FIXED 0-4, LPC, wasted bits, Rice
    partitions. The CRCs are written as zero (tools/chd.py doesn't check them)."""
    out = b""
    frames = len(samples) // 2
    for num, start in enumerate(range(0, frames, blocksize)):
        chan, spec0, spec1 = plans[num % len(plans)]
        n = min(blocksize, frames - start)
        left = [samples[(start + i) * 2] for i in range(n)]
        right = [samples[(start + i) * 2 + 1] for i in range(n)]
        side = [l - r for l, r in zip(left, right)]
        chans = {1: [(left, 16), (right, 16)], 8: [(left, 16), (side, 17)], 9: [(side, 17), (right, 16)],
                 10: [([(l + r) >> 1 for l, r in zip(left, right)], 16), (side, 17)]}[chan]
        bw = BitWriter()
        bw.write(0x3FFE, 14)
        bw.write(0, 2)
        bw.write(7, 4)
        bw.write(9, 4)
        bw.write(chan, 4)
        bw.write(4, 3)
        bw.write(0, 1)
        bw.write(num, 8)
        bw.write(n - 1, 16)
        bw.write(0, 8)
        for (s, bps), spec in zip(chans, (spec0, spec1)):
            _subframe(bw, s, bps, spec)
        out += bw.data() + b"\0\0"
    return out


def raw_mode1_frames(sectors, seed=0):
    """MODE1_RAW CD frames: sync, header, the 2048 data bytes, then EDC / ECC bytes (made up: nothing checks them
    but the CRC16 of the frames) and 96 bytes of subcode."""
    import random
    rng = random.Random(seed)
    out = []
    for lba, data in enumerate(sectors):
        header = bytes([lba // 4500 % 100, lba // 75 % 60, lba % 75, 1])
        tail = bytes(rng.randrange(256) for _ in range(CD_SECTOR - 16 - 2048))
        out.append(b"\x00" + b"\xff" * 10 + b"\x00" + header + data + tail + bytes(CD_SUB))
    return out


def cd_compress(codec, hunk, frames, ecc_frames=(), flac_plans=None):
    """ecc_frames: frames of this hunk whose sync header (0-11) and EDC / ECC (2064-2351) the compressor removed, as
    chdman does for raw sectors with valid ECC (the reader puts the sync back; the hunk's CRC16 is of the full
    frames). flac_plans: flac_encode's plans for cdfl (default: VERBATIM)."""
    base = bytearray(b"".join(hunk[i * CD_FRAME:i * CD_FRAME + CD_SECTOR] for i in range(frames)))
    sub = b"".join(hunk[i * CD_FRAME + CD_SECTOR:(i + 1) * CD_FRAME] for i in range(frames))
    if codec == b"cdfl":
        samples = list(struct.unpack(">%dh" % (len(base) // 2), bytes(base)))
        audio = flac_encode(samples, 1176, flac_plans) if flac_plans else flac_frames(samples, 1176)
        return audio + deflate(sub)
    ecc = bytearray((frames + 7) // 8)
    for i in ecc_frames:
        ecc[i // 8] |= 1 << (i % 8)
        base[i * CD_SECTOR:i * CD_SECTOR + 12] = bytes(12)
        base[i * CD_SECTOR + 2064:(i + 1) * CD_SECTOR] = bytes(CD_SECTOR - 2064)
    comp = lzma_raw(bytes(base)) if codec == b"cdlz" else deflate(bytes(base))
    return bytes(ecc) + struct.pack(">H", len(comp)) + comp + deflate(sub)


def compress(codec, hunk, frames, ecc_frames=(), flac_plans=None):
    if codec == b"zlib":
        return deflate(hunk)
    if codec == b"lzma":
        return lzma_raw(hunk)
    if codec in (b"cdzl", b"cdlz", b"cdfl"):
        return cd_compress(codec, hunk, frames, ecc_frames, flac_plans)
    return b"\x00" * 7  # an unknown codec's payload: the reader must refuse it by name, not decode it


def build_chd(hunks, hunk_bytes, unit_bytes, compressors, plan, metadata, logical_bytes=None, break_crc=None,
              break_map_crc=False, ecc_frames=(), flac_plans=None):
    """hunks: the raw hunk data. plan: per hunk, ("c", codec index) / ("none",) / ("self", hunk number).
    metadata: [(tag, bytes)]. ecc_frames: frame numbers (whole disc) stored with sync / ECC removed (cd_compress).
    Returns the CHD file's bytes."""
    frames = hunk_bytes // CD_FRAME if unit_bytes == CD_FRAME else 0
    header_len = 124
    payloads, entries = [], []
    for n, (hunk, how) in enumerate(zip(hunks, plan)):
        if how[0] == "c":
            mine = [f - n * frames for f in ecc_frames if frames and n * frames <= f < (n + 1) * frames]
            data = compress(compressors[how[1]], hunk, frames, mine, flac_plans)
            crc = crc16(hunk) ^ (1 if break_crc == n else 0)
            entries.append((how[1], len(data), crc))
            payloads.append(data)
        elif how[0] == "none":
            entries.append((NONE, hunk_bytes, crc16(hunk)))
            payloads.append(hunk)
        else:
            entries.append((SELF, how[1], None))
    max_len = max([e[1] for e in entries if e[0] != SELF] + [1])
    lengthbits = max(1, max_len.bit_length())
    selfbits = max(1, (len(hunks) - 1).bit_length())

    bw = BitWriter()
    for _ in range(16):
        bw.write(4, 4)  # every code 4 bits long: symbol s is the 4-bit value s
    for t, _, _ in entries:
        bw.write(t, 4)
    for t, val, crc in entries:
        if t == SELF:
            bw.write(val, selfbits)
        elif t == NONE:
            bw.write(crc, 16)
        else:
            bw.write(val, lengthbits)
            bw.write(crc, 16)
    mapbits = bw.data()

    meta_blob = b""
    meta_offset = header_len
    for i, (tag, data) in enumerate(metadata):
        here = meta_offset + len(meta_blob)
        nxt = here + 16 + len(data) if i + 1 < len(metadata) else 0
        meta_blob += tag + struct.pack(">I", len(data)) + struct.pack(">Q", nxt) + data
    map_offset = header_len + len(meta_blob)
    first = map_offset + 16 + len(mapbits)

    raw_map = b""
    cur = first
    for t, val, crc in entries:
        if t == SELF:
            raw_map += struct.pack(">B", SELF) + b"\0\0\0" + val.to_bytes(6, "big") + b"\0\0"
        else:
            length = val
            raw_map += struct.pack(">B", t) + length.to_bytes(3, "big") + cur.to_bytes(6, "big") + struct.pack(">H", crc)
            cur += length
    map_crc = crc16(raw_map) ^ (1 if break_map_crc else 0)
    map_header = struct.pack(">I", len(mapbits)) + first.to_bytes(6, "big") + struct.pack(">H", map_crc) + \
        bytes([lengthbits, selfbits, 0, 0])

    header = bytearray(header_len)
    header[0:8] = b"MComprHD"
    struct.pack_into(">II", header, 8, header_len, 5)
    for i, c in enumerate(compressors[:4]):
        header[16 + 4 * i:20 + 4 * i] = c
    logical = logical_bytes if logical_bytes is not None else len(hunks) * hunk_bytes
    struct.pack_into(">QQQ", header, 32, logical, map_offset, meta_offset if metadata else 0)
    struct.pack_into(">II", header, 56, hunk_bytes, unit_bytes)
    return bytes(header) + meta_blob + map_header + mapbits + b"".join(payloads)
