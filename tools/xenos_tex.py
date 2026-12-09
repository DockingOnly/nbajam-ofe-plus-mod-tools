#!/usr/bin/env python3
"""Convert PS3 textures (EA's GTF and DDS) to Xbox 360 XPR2 textures, as the game's 360 build
stores them. Standard library only.

The 360 GPU (Xenos) reads textures tiled in 32x32-block tiles, with 16-bit (DXT) or 32-bit
(8888) byte swapping, and the mip levels after the base stored from the fetch constant's mip
address, the smallest packed together into one tile. The tiling and packing math is the SDK's
(src/graphics/pipeline/texture/util.cpp: GetTiledOffset2D, GetPackedMipOffset,
GetGuestTextureLayout), which is xenia's.

A PS3 GTF texture is a linear chain of mip levels in the same block formats (DXT blocks are
stored little-endian on both consoles; the 360 swaps them back when it reads), so converting is
re-laying out the same blocks. For a texture the mod didn't change, the result is byte-identical
to the 360 game's own file; tools/mod_import.py uses that to keep the base game's copy.

    python tools/xenos_tex.py info FILE...     describe an XPR2, GTF or DDS texture, or list an
                                               archive's (.ast) textures
    python tools/xenos_tex.py export FILE... [-o DIR] [--only TEXT]
                                               an XPR2 (or GTF, DDS) texture as a PNG beside it,
                                               or in DIR (the base level, at its real size). An
                                               archive (.ast): all its textures (those whose
                                               name has TEXT), into DIR, each named as a mod's
                                               textures folder replaces it
    python tools/xenos_tex.py dds PNG... [-o DIR] [--format dxt1|dxt5]
                                               a PNG as a DDS, DXT-compressed (DXT5 if it has
                                               transparency), for a mod's textures folder
    python tools/xenos_tex.py import PNG --like ORIGINAL.xpr -o OUT.xpr [--format F]
                                               a PNG back to an XPR2 laid out like ORIGINAL:
                                               the same format (or dxt1/dxt3/dxt5/argb8), mip
                                               count, name and sampler bits; mips are made by
                                               halving. The PNG must be ORIGINAL's size unless
                                               --resize is given

Together with tools/bgfa.py (extract, then rebuild) this changes a texture inside an archive:

    python tools/bgfa.py extract ARCHIVE -o x
    python tools/xenos_tex.py export x/NAME.xpr          edit x/NAME.png
    python tools/xenos_tex.py import x/NAME.png --like x/NAME.xpr -o x/NAME.xpr
    python tools/bgfa.py rebuild ARCHIVE x -o mods/<id>/<the archive's path>

A mod can also replace a texture without touching the archive: the game loads
mods/<id>/textures/<name>.png (or .dds) in its place (src/nbajam_textures.cpp). The name is the
texture's own for in-game textures (kobe_bryant_home_head_dif), and for the front end's, whose
textures are all named "strName", the CRC-32 of the archive entry as eight hex digits
(texture_name). `export` on an archive writes PNGs named that way:

    python tools/xenos_tex.py export game/extracted/data/xenon/bigs/ge_player_big.ast --only kobe -o x
    (edit x/kobe_bryant_home_head_dif.png, then copy it to mods/<id>/textures/)

DXT compression here is a plain, quick encoder: fine for art, a little softer than EA's.
"""
import argparse
import array
import math
import operator
import os
import struct
import sys
import zlib

# Our format names -> (Xenos format, block size in texels, bytes per block, endian, swizzle)
#   endian: 1 = 8in16 (DXT), 2 = 8in32 (8888)
XENOS = {
    "dxt1": (0x12, 4, 8, 1, 0xD10),
    "dxt3": (0x13, 4, 16, 1, 0xD10),
    "dxt5": (0x14, 4, 16, 1, 0xD10),
    "argb8": (0x06, 1, 4, 2, 0xC14),
}
XENOS_BY_FMT = {v[0]: k for k, v in XENOS.items()}

# GTF (CELL_GCM_TEXTURE_*) format byte, without the LN (0x20) / UN (0x40) flags.
GTF_FORMATS = {0x86: "dxt1", 0x87: "dxt3", 0x88: "dxt5", 0x85: "argb8"}
DDS_FOURCC = {b"DXT1": "dxt1", b"DXT3": "dxt3", b"DXT5": "dxt5"}

TILE = 32          # tile size in blocks
SUBRES_ALIGN = 4096


class Texture:
    """A 2D texture as a list of mip levels, each level's blocks in row-major order, with
    blocks in the canonical (little-endian, PC) byte order."""

    def __init__(self, fmt, width, height, levels):
        self.fmt = fmt
        self.width = width
        self.height = height
        self.levels = levels

    @property
    def block(self):
        return XENOS[self.fmt][1]

    @property
    def bpb(self):
        return XENOS[self.fmt][2]

    def level_blocks(self, level):
        b = self.block
        w = max(1, self.width >> level)
        h = max(1, self.height >> level)
        return (w + b - 1) // b, (h + b - 1) // b

    def level_size(self, level):
        wb, hb = self.level_blocks(level)
        return wb * hb * self.bpb


def log2_ceil(v):
    return (v - 1).bit_length() if v > 1 else 0


def next_pow2(v):
    return 1 << log2_ceil(v)


def align(v, a):
    return (v + a - 1) // a * a


# ---------------------------------------------------------------- reading PS3 / PC textures

def read_gtf(data):
    """EA's PS3 texture: a CellGtf header (big-endian) over the linear mip chain."""
    ver, size, num = struct.unpack_from(">III", data, 0)
    if num != 1:
        raise ValueError("GTF with %d textures" % num)
    _tid, off, tsize = struct.unpack_from(">III", data, 12)
    fmt_b, mips, dim, cube, _remap, w, h, depth, _loc, _pad, pitch, _o = struct.unpack_from(
        ">BBBBIHHHBBII", data, 24)
    if dim != 2 or cube or depth != 1:
        raise ValueError("GTF dimension %d cube %d depth %d not supported" % (dim, cube, depth))
    linear = bool(fmt_b & 0x20)
    fmt = GTF_FORMATS.get(fmt_b & ~0x60)
    if fmt is None:
        raise ValueError("GTF format 0x%02x not supported" % fmt_b)
    tex = Texture(fmt, w, h, [])
    pos = off
    for level in range(mips):
        wb, hb = tex.level_blocks(level)
        row = wb * tex.bpb
        if fmt == "argb8":
            # Uncompressed: linear (LN) rows are `pitch` bytes apart at every level; a swizzled
            # (non-LN) texture would need deswizzling, which we haven't met.
            if not linear:
                raise ValueError("swizzled GTF argb8 not supported")
            p = pitch or row
            lvl = b"".join(data[pos + y * p:pos + y * p + row] for y in range(hb))
            # PS3 stores A,R,G,B bytes (big-endian 0xAARRGGBB); canonical (PC) order is B,G,R,A.
            lvl = bytes(_swap32(lvl))
            pos += p * hb
        else:
            lvl = data[pos:pos + row * hb]
            pos += row * hb
        if len(lvl) != row * hb:
            raise ValueError("GTF data short at level %d" % level)
        tex.levels.append(lvl)
    return tex


def read_dds(data):
    if data[:4] != b"DDS ":
        raise ValueError("not a DDS file")
    (size, flags, h, w, pitch, depth, mips) = struct.unpack_from("<7I", data, 4)
    pf_flags, fourcc, bits, rmask, gmask, bmask, amask = struct.unpack_from("<I4s5I", data, 0x50)
    if pf_flags & 4:
        fmt = DDS_FOURCC.get(fourcc)
        if fmt is None:
            raise ValueError("DDS fourcc %r not supported" % fourcc)
    elif bits == 32 and (rmask, gmask, bmask, amask) == (0xFF0000, 0xFF00, 0xFF, 0xFF000000):
        fmt = "argb8"
    else:
        raise ValueError("DDS pixel format not supported (flags %x bits %d)" % (pf_flags, bits))
    tex = Texture(fmt, w, h, [])
    pos = 4 + size
    for level in range(max(1, mips)):
        n = tex.level_size(level)
        tex.levels.append(data[pos:pos + n])
        if len(tex.levels[-1]) != n:
            raise ValueError("DDS data short at level %d" % level)
        pos += n
    return tex


def read_ps3(data):
    if data[:4] == b"DDS ":
        return read_dds(data)
    return read_gtf(data)


def _swap16(b):
    a = bytearray(b)
    a[0::2], a[1::2] = b[1::2], b[0::2]
    return a


def _swap32(b):
    a = bytearray(b)
    a[0::4], a[1::4], a[2::4], a[3::4] = b[3::4], b[2::4], b[1::4], b[0::4]
    return a


# ---------------------------------------------------------------- decoding (for comparisons)
#
# Plain Python is slow a texel at a time, so DXT is decoded a block at a time: a block's palette
# becomes a translate table (entry p's RGBA at bytes 4p to 4p + 3), its 2-bit indices a pattern
# of those byte positions (looked up two rows at a time), and bytes.translate writes the block's
# 64 bytes. Comparisons work on whole images at once (_diff_stats).

def _rgb565(c):
    r, g, b = (c >> 11) & 31, (c >> 5) & 63, c & 31
    return ((r << 3) | (r >> 2), (g << 2) | (g >> 4), (b << 3) | (b >> 2))


_EXPAND5 = [v << 3 | v >> 2 for v in range(32)]
_EXPAND6 = [v << 2 | v >> 4 for v in range(64)]
_PAD240 = bytes(240)


def _color_table(ep, dxt1):
    """The translate table of a colour block whose endpoints are the 4 bytes ep (_rgb565's
    colours, written out for speed)."""
    c0, c1 = ep[0] | ep[1] << 8, ep[2] | ep[3] << 8
    r0, g0, b0 = _EXPAND5[c0 >> 11], _EXPAND6[c0 >> 5 & 63], _EXPAND5[c0 & 31]
    r1, g1, b1 = _EXPAND5[c1 >> 11], _EXPAND6[c1 >> 5 & 63], _EXPAND5[c1 & 31]
    if c0 > c1 or not dxt1:
        return bytes((r0, g0, b0, 255, r1, g1, b1, 255,
                      (2 * r0 + r1) // 3, (2 * g0 + g1) // 3, (2 * b0 + b1) // 3, 255,
                      (r0 + 2 * r1) // 3, (g0 + 2 * g1) // 3, (b0 + 2 * b1) // 3, 255)) + _PAD240
    return bytes((r0, g0, b0, 255, r1, g1, b1, 255,
                  (r0 + r1) // 2, (g0 + g1) // 2, (b0 + b1) // 2, 255, 0, 0, 0, 0)) + _PAD240


_alpha_tables = {}


def _alpha_table(ends):
    """The translate table of a DXT5 alpha block whose first two bytes are ends: its eight
    alpha values."""
    t = _alpha_tables.get(ends)
    if t is None:
        a0, a1 = ends[0], ends[1]
        if a0 > a1:
            pal = [a0, a1] + [((6 - i) * a0 + (1 + i) * a1) // 7 for i in range(6)]
        else:
            pal = [a0, a1] + [((4 - i) * a0 + (1 + i) * a1) // 5 for i in range(4)] + [0, 255]
        t = _alpha_tables[ends] = bytes(pal) + bytes(248)
    return t


_patterns = None


def _index_patterns():
    """(colour, alpha): for 16 bits of colour indices (two rows of a block), the 32 bytes that
    pick each texel's RGBA from a colour table; for 12 bits of DXT5 alpha indices (one row),
    the 4 bytes that pick each texel's alpha."""
    global _patterns
    if _patterns is None:
        row = [bytes(4 * ((v >> 2 * j) & 3) + c for j in range(4) for c in range(4))
               for v in range(256)]
        color = [row[v & 255] + row[v >> 8] for v in range(65536)]
        alpha = [bytes((v >> 3 * j) & 7 for j in range(4)) for v in range(4096)]
        _patterns = color, alpha
    return _patterns


_NIBBLE_LO = bytes((v & 15) * 17 for v in range(256))
_NIBBLE_HI = bytes((v >> 4) * 17 for v in range(256))


def _decode_blocks(tex, level=0):
    """RGBA8 texels of one level of a DXT texture, a block after another (64 bytes each: its
    four rows of four)."""
    color_pat, alpha_pat = _index_patterns()
    data = tex.levels[level]
    dxt1 = tex.fmt == "dxt1"
    tables = {}
    out = []
    for ep, lo, hi in struct.iter_unpack("<4sHH" if dxt1 else "<8x4sHH", data):
        t = tables.get(ep)
        if t is None:
            t = tables[ep] = _color_table(ep, dxt1)
        out.append((color_pat[lo] + color_pat[hi]).translate(t))
    rgba = bytearray().join(out)
    if dxt1:
        return bytes(rgba)
    alpha = bytearray(len(rgba) // 4)
    if tex.fmt == "dxt3":
        # 4 bits a texel, low nibble first.
        for k in range(8):
            col = data[k::16]
            alpha[2 * k::16] = col.translate(_NIBBLE_LO)
            alpha[2 * k + 1::16] = col.translate(_NIBBLE_HI)
    else:
        blocks = {}
        parts = []
        for (blk,) in struct.iter_unpack("<8s8x", data):
            a = blocks.get(blk)
            if a is None:
                bits = int.from_bytes(blk[2:], "little")
                a = blocks[blk] = (alpha_pat[bits & 0xFFF] + alpha_pat[bits >> 12 & 0xFFF]
                                   + alpha_pat[bits >> 24 & 0xFFF] + alpha_pat[bits >> 36]
                                   ).translate(_alpha_table(blk[:2]))
            parts.append(a)
        alpha = b"".join(parts)
    rgba[3::4] = alpha
    return bytes(rgba)


def decode_rgba(tex, level=0):
    """RGBA8 pixels of one level (padded to whole blocks): (bytes, width, height)."""
    wb, hb = tex.level_blocks(level)
    data = tex.levels[level]
    if tex.fmt == "argb8":
        w, h = wb, hb
        out = bytearray(len(data))
        out[0::4], out[1::4], out[2::4], out[3::4] = data[2::4], data[1::4], data[0::4], data[3::4]
        return bytes(out), w, h
    w, h = wb * 4, hb * 4
    blocks = _decode_blocks(tex, level)
    out = bytearray(len(blocks))
    row = w * 4
    for by in range(hb):
        src = blocks[by * wb * 64:(by + 1) * wb * 64]
        top = by * 4 * row
        # Byte k of every block in this row of blocks goes to texel row k // 16 of the image,
        # 16 bytes apart.
        for k in range(64):
            r, j = divmod(k, 16)
            out[top + r * row + j:top + (r + 1) * row:16] = src[k::64]
    return bytes(out), w, h


def pixels(tex, level=0):
    """RGBA8 pixels of one level at its real size: (bytes, width, height)."""
    data, pw, ph = decode_rgba(tex, level)
    w, h = max(1, tex.width >> level), max(1, tex.height >> level)
    if (w, h) != (pw, ph):
        data = b"".join(data[y * pw * 4:y * pw * 4 + w * 4] for y in range(h))
    return data, w, h


def crop(tex, width, height):
    """The top-left width x height of a single-level texture, cut on block boundaries."""
    b = tex.block
    if width % b or height % b or width > tex.width or height > tex.height:
        raise ValueError("can't crop %dx%d to %dx%d" % (tex.width, tex.height, width, height))
    wb, _hb = tex.level_blocks(0)
    row = (width // b) * tex.bpb
    src = tex.levels[0]
    lvl = b"".join(src[y * wb * tex.bpb:y * wb * tex.bpb + row] for y in range(height // b))
    return Texture(tex.fmt, width, height, [lvl])


_NEGATE = bytes((256 - v) & 255 for v in range(256))
_ONE_TO_FF = bytes(255 if v == 1 else 0 for v in range(256))
_OVER_48 = bytes(1 if v > 48 else 0 for v in range(256))


def _diff_stats(pa, pb):
    """(pixels with a channel off by more than 48, the largest channel difference) between two
    RGBA8 images of the same length and layout. A whole image at a time: as big integers with
    a 16-bit lane per channel, a + 256 - b is one subtraction that never borrows across lanes."""
    n = len(pa)
    if n != len(pb):
        raise ValueError("images of different sizes")
    if not n:
        return 0, 0
    wa = bytearray(2 * n)
    wa[0::2] = pa
    wa[1::2] = b"\x01" * n
    wb = bytearray(2 * n)
    wb[0::2] = pb
    v = (int.from_bytes(wa, "little") - int.from_bytes(wb, "little")).to_bytes(2 * n, "little")
    low, high = v[0::2], v[1::2]        # a - b + 256 = high * 256 + low, high 0 or 1
    ahead = int.from_bytes(high.translate(_ONE_TO_FF), "little")      # where a >= b
    d = ((ahead & int.from_bytes(low, "little"))
         | (~ahead & int.from_bytes(low.translate(_NEGATE), "little"))).to_bytes(n, "little")
    f = d.translate(_OVER_48)
    over = (int.from_bytes(f[0::4], "little") | int.from_bytes(f[1::4], "little")
            | int.from_bytes(f[2::4], "little") | int.from_bytes(f[3::4], "little"))
    return over.bit_count(), max(d)


def compare(a, b):
    """How different two textures' base levels look: (share of pixels off by more than 48 in
    some channel, largest difference), or None when their sizes differ."""
    if (a.width, a.height) != (b.width, b.height) or a.fmt is None or b.fmt is None:
        return None
    if a.block == b.block == 4:
        pa, pb = _decode_blocks(a), _decode_blocks(b)     # the same block order in both
    elif a.block == b.block:
        pa, pb = decode_rgba(a)[0], decode_rgba(b)[0]
    else:
        pa, pb = pixels(a)[0], pixels(b)[0]
    big, worst = _diff_stats(pa, pb)
    return big / max(1, len(pa) // 4), worst


def looks_same(a, b):
    """True when b is a re-compression of a: EA's PS3 front-end art was compressed separately
    from the 360's, so unchanged images differ slightly. Measured over the three published mods:
    unchanged images never had more than 0.3% of pixels off by over 48, or any pixel off by
    more than 64; edited ones had at least 0.8% and a difference near 255."""
    if a.levels == b.levels and (a.width, a.height) == (b.width, b.height):
        return True
    c = compare(a, b)
    return c is not None and c[0] <= 0.004 and c[1] <= 96


# ---------------------------------------------------------------- Xenos layout

def tiled_offset_2d(x, y, pitch, log2_bpb):
    """Byte offset of block (x, y) in a tiled surface `pitch` blocks wide (SDK GetTiledOffset2D)."""
    pitch = align(pitch, TILE)
    macro = ((x >> 5) + (y >> 5) * (pitch >> 5)) << (log2_bpb + 7)
    micro = ((x & 7) + ((y & 0xE) << 2)) << log2_bpb
    offset = macro + ((micro & ~0xF) << 1) + (micro & 0xF) + ((y & 1) << 4)
    return (((offset & ~0x1FF) << 3) + ((y & 16) << 7) + ((offset & 0x1C0) << 2)
            + (((((y & 8) >> 2) + (x >> 3)) & 3) << 6) + (offset & 0x3F))


_offset_cache = {}


def _offsets(wb, hb, x0, y0, pitch, log2_bpb):
    key = (wb, hb, x0, y0, pitch, log2_bpb)
    t = _offset_cache.get(key)
    if t is None:
        t = [tiled_offset_2d(x0 + x, y0 + y, pitch, log2_bpb) for y in range(hb) for x in range(wb)]
        if len(_offset_cache) > 256:
            _offset_cache.clear()
        _offset_cache[key] = t
    return t


def packed_mip_level(width, height):
    s = log2_ceil(min(width, height))
    return s - 4 if s > 4 else 0


def packed_mip_offset(width, height, level, block):
    """Block offset of `level` inside the packed mip tail (SDK GetPackedMipOffset), or None."""
    lw, lh = log2_ceil(width), log2_ceil(height)
    ls = min(lw, lh)
    if ls > 4 + level:
        return None
    base = ls - 4 if ls > 4 else 0
    pm = level - base
    if pm < 3:
        if lw > lh:
            x, y = 0, 16 >> pm
        else:
            x, y = 16 >> pm, 0
    else:
        if lw > lh:
            x, y = (1 << (lw - base)) >> (pm - 2), 0
        else:
            x, y = 0, (1 << (lh - base)) >> (pm - 2)
    return x // block, y // block


def layout(tex, packed=True):
    """Where each level goes: (base_size, mips_size, [(region, region_offset, pitch_blocks,
    x_blocks, y_blocks)]) with region 0 = base, 1 = mips."""
    block, bpb = tex.block, tex.bpb
    max_level = len(tex.levels) - 1
    plevel = packed_mip_level(tex.width, tex.height) if packed else 1 << 30
    # Base: pitch from the texture width, rows tile-aligned.
    base_pitch = align(align(tex.width, block) // block, TILE)
    base_rows = align(align(tex.height, block) // block, TILE)
    base_size = align(base_pitch * base_rows * bpb, SUBRES_ALIGN)
    places = []
    mip_off = {}
    mip_pitch = {}
    pos = 0
    if plevel == 0:
        # The whole chain fits one packed tail: EA's tool stores just that tail at the base,
        # every level at its packed offset, with no separate mips (mip address 0).
        for level in range(max_level + 1):
            x, y = packed_mip_offset(tex.width, tex.height, level, block)
            places.append((0, 0, base_pitch, x, y))
        return base_size, 0, places
    # Mips: levels 1 .. packed level, each in its own tile-aligned slot.
    for level in range(1, min(max_level, plevel) + 1):
        pw = max(next_pow2(tex.width) >> level, 1)
        ph = max(next_pow2(tex.height) >> level, 1)
        pitch = align(align(pw, block) // block, TILE)
        rows = align(align(ph, block) // block, TILE)
        mip_off[level] = pos
        mip_pitch[level] = pitch
        pos += align(pitch * rows * bpb, SUBRES_ALIGN)
    mips_size = pos
    for level in range(max_level + 1):
        if level == 0:
            region, off, pitch = 0, 0, base_pitch
        else:
            lv = min(level, plevel)
            region, off, pitch = 1, mip_off[lv], mip_pitch[lv]
        xy = packed_mip_offset(tex.width, tex.height, level, block) if level >= plevel else None
        x, y = xy if xy else (0, 0)
        places.append((region, off, pitch, x, y))
    return base_size, mips_size, places


# Moving blocks one at a time is most of the work in plain Python, so tile and read_xpr2 view
# the data as 8-byte items (4-byte for argb8; a 16-byte block is two) and move them all with
# one operator.itemgetter, whose index list is worked out once per layout and kept.

def _items(bpb):
    """(array typecode, item size, items per block) for blocks of bpb bytes."""
    return ("I", 4, 1) if bpb == 4 else ("Q", 8, bpb // 8)


def _getter(idx):
    """An itemgetter for the indices idx that returns a tuple even for one index."""
    if len(idx) == 1:
        i = idx[0]
        return lambda v: (v[i],)
    return operator.itemgetter(*idx)


_gather_cache = {}


def _gather(buf, start, wb, hb, x0, y0, pitch, log2_bpb):
    """A level's blocks in row order, taken from the tiled surface at buf[start:], or None when
    the surface isn't whole (then the caller copies them a block at a time)."""
    code, size, per = _items(1 << log2_bpb)
    key = (wb, hb, x0, y0, pitch, log2_bpb)
    got = _gather_cache.get(key)
    if got is None:
        offs = _offsets(*key)
        idx = [o // size + k for o in offs for k in range(per)]
        if len(_gather_cache) > 256:
            _gather_cache.clear()
        got = _gather_cache[key] = _getter(idx), max(idx) + 1
    get, n = got
    if start % size or start + n * size > len(buf):
        return None
    return array.array(code, get(memoryview(buf)[start:start + n * size].cast(code))).tobytes()


_scatter_cache = {}


def tile(tex, packed=True):
    """Lay the texture out as the 360 stores it: returns (data, base_size, mips_size)."""
    base_size, mips_size, places = layout(tex, packed)
    bpb = tex.bpb
    log2_bpb = bpb.bit_length() - 1
    endian = XENOS[tex.fmt][3]
    code, size, per = _items(bpb)
    sizes = [tex.level_size(level) for level in range(len(places))]
    if all(len(lvl) == n for lvl, n in zip(tex.levels, sizes)):
        # Every item of the output says which item of the levels (one after another, then a
        # zero item for the padding) it is.
        key = (tex.fmt, tex.width, tex.height, len(places), packed)
        get = _scatter_cache.get(key)
        if get is None:
            zero = sum(sizes) // size
            idx = [zero] * ((base_size + mips_size) // size)
            src = 0
            for level, (region, off, pitch, x0, y0) in enumerate(places):
                wb, hb = tex.level_blocks(level)
                start = ((0 if region == 0 else base_size) + off) // size
                for o in _offsets(wb, hb, x0, y0, pitch, log2_bpb):
                    for k in range(per):
                        idx[start + o // size + k] = src
                        src += 1
            if len(_scatter_cache) > 64:
                _scatter_cache.clear()
            get = _scatter_cache[key] = _getter(idx)
        src = b"".join(_swap16(lvl) if endian == 1 else _swap32(lvl) if endian == 2 else lvl
                       for lvl in tex.levels) + bytes(size)
        return array.array(code, get(memoryview(src).cast(code))).tobytes(), base_size, mips_size
    out = bytearray(base_size + mips_size)
    for level, (region, off, pitch, x0, y0) in enumerate(places):
        wb, hb = tex.level_blocks(level)
        src = tex.levels[level]
        src = _swap16(src) if endian == 1 else _swap32(src) if endian == 2 else src
        start = (0 if region == 0 else base_size) + off
        offs = _offsets(wb, hb, x0, y0, pitch, log2_bpb)
        mv = memoryview(src)
        for i, o in enumerate(offs):
            d = start + o
            out[d:d + bpb] = mv[i * bpb:(i + 1) * bpb]
    return bytes(out), base_size, mips_size


def read_xpr2(data):
    """Decode a 360 texture back to a Texture (every level, canonical block order)."""
    x = Xpr2(data)
    if x.fmt is None or not x.tiled:
        raise ValueError("XPR2 format 0x%x tiled=%d not supported" % (x.xformat, x.tiled))
    levels = [b""] * (x.max_level + 1)
    tex = Texture(x.fmt, x.width, x.height, levels)
    base_size, _mips_size, places = layout(tex, x.packed)
    body = data[x.data_start:]
    mip_base = x.mip_address
    bpb = tex.bpb
    log2_bpb = bpb.bit_length() - 1
    endian = XENOS[x.fmt][3]
    for level, (region, off, pitch, x0, y0) in enumerate(places):
        if level == 0:
            pitch = align(x.pitch // tex.block, TILE)
        wb, hb = tex.level_blocks(level)
        start = (0 if region == 0 else mip_base) + off
        out = _gather(body, start, wb, hb, x0, y0, pitch, log2_bpb)
        if out is None:
            out = bytearray(wb * hb * bpb)
            for i, o in enumerate(_offsets(wb, hb, x0, y0, pitch, log2_bpb)):
                out[i * bpb:(i + 1) * bpb] = body[start + o:start + o + bpb]
        levels[level] = bytes(_swap16(out) if endian == 1 else _swap32(out) if endian == 2 else out)
    return tex


def same_texture(a, b):
    return (a.fmt, a.width, a.height, a.levels) == (b.fmt, b.width, b.height, b.levels)


# ---------------------------------------------------------------- XPR2

class Xpr2:
    """One-texture XPR2 resource: header fields kept so a texture can be rebuilt like it."""

    def __init__(self, data):
        if data[:4] != b"XPR2":
            raise ValueError("not XPR2")
        self.hsz, self.dsz, n = struct.unpack_from(">III", data, 4)
        if n != 1:
            raise ValueError("XPR2 with %d resources" % n)
        self.rtype, self.ro, self.rs, self.rn = struct.unpack_from(">4sIII", data, 16)
        self.name = data[12 + self.rn:12 + self.ro].split(b"\0")[0]
        hdr = data[12 + self.ro:12 + self.ro + self.rs]
        self.d3d = struct.unpack_from(">7I", hdr, 0)
        self.fetch = list(struct.unpack_from(">6I", hdr, 0x1C))
        self.raw = data
        f = self.fetch
        self.tiled = bool(f[0] >> 31)
        self.pitch = ((f[0] >> 22) & 0x1FF) * 32
        self.xformat = f[1] & 0x3F
        self.fmt = XENOS_BY_FMT.get(self.xformat)
        self.width = (f[2] & 0x1FFF) + 1
        self.height = ((f[2] >> 13) & 0x1FFF) + 1
        self.max_level = (f[4] >> 6) & 0xF
        self.packed = bool(f[5] & 0x800)
        self.mip_address = (f[5] >> 12) << 12
        self.data_start = 12 + self.hsz

    @property
    def fe_style(self):
        """Front-end textures were written by a different tool: "strName", no header padding,
        data size counting the header, and the file padded to 2 KB."""
        return self.hsz == self.ro + self.rs


def build_xpr2(tex, like=None, name=b"", fe_style=False):
    """An XPR2 for `tex`. `like` (an Xpr2) supplies the name, the style and the fetch bits we
    don't derive (filters, clamps, signs); without it, the base game's usual values are used."""
    if like is not None:
        name, fe_style = like.name, like.fe_style
    xfmt, block, bpb, endian, swizzle = XENOS[tex.fmt]
    max_level = len(tex.levels) - 1
    packed = max_level > 0 or (like is not None and like.packed)
    data, base_size, mips_size = tile(tex, packed)
    pitch_blocks = align(align(tex.width, block) // block, TILE)
    pitch_texels = pitch_blocks * block
    f = list(like.fetch) if like is not None else [0x2, 0, 0, swizzle, 0, 0x8 | (1 << 9)]
    f[0] = (f[0] & 0x003FFFFF) | ((pitch_texels // 32) << 22) | (1 << 31)
    f[1] = (f[1] & ~0xFF & ~0xFFFFF000) | xfmt | (endian << 6)
    f[2] = (tex.width - 1) | ((tex.height - 1) << 13)
    if like is None or like.fmt != tex.fmt:
        f[3] = (f[3] & ~0x1FFE) | (swizzle & 0x1FFE)
    f[4] = (f[4] & ~0x3FC) | (max_level << 6)
    mip_addr = base_size if mips_size else 0
    f[5] = (f[5] & 0x7FF) | (0x800 if packed else 0) | mip_addr
    if like is None:
        f[5] |= 0x8 if max_level > 0 else 0   # tri_clamp, as the base game's mipped textures
    if fe_style:
        name = name or b"strName"
    ro = 0x18 + len(name) + 1
    ro = align(ro, 16) if not fe_style else align(ro, 8)
    rs = 0x34
    hsz = ro + rs if fe_style else ro + rs + 12
    d3d = (3, 1, 0, 0, 0, 0xFFFF0000, 0xFFFF0000)
    hdr = bytearray()
    hdr += b"XPR2"
    dsz = len(data) + (12 + hsz if fe_style else 0)
    hdr += struct.pack(">III", hsz, dsz, 1)
    hdr += struct.pack(">4sIII", b"TX2D", ro, rs, 0x18)
    hdr += bytes(12 + 0x18 - len(hdr))
    hdr += name + b"\0"
    hdr += bytes(12 + ro - len(hdr))
    hdr += struct.pack(">7I", *d3d)
    hdr += struct.pack(">6I", *f)
    hdr += bytes(12 + hsz - len(hdr))
    out = bytes(hdr) + data
    if fe_style:
        out += bytes(align(len(out), 2048) - len(out))
    return out


# ---------------------------------------------------------------- PNG

def write_png(path, rgba, width, height):
    """8-bit RGBA PNG, standard library only."""
    row = width * 4
    raw = b"".join(b"\0" + bytes(rgba[y * row:(y + 1) * row]) for y in range(height))

    def chunk(tag, body):
        return (struct.pack(">I", len(body)) + tag + body +
                struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF))
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" +
                chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)) +
                chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def read_png(path):
    """(RGBA bytes, width, height) of an 8-bit, non-interlaced PNG of any colour type."""
    with open(path, "rb") as f:
        d = f.read()
    if d[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("%s isn't a PNG" % path)
    pos, idat, plte, trns, ihdr = 8, [], b"", b"", None
    while pos + 8 <= len(d):
        n, tag = struct.unpack_from(">I4s", d, pos)
        body = d[pos + 8:pos + 8 + n]
        pos += 12 + n
        if tag == b"IHDR":
            ihdr = struct.unpack(">IIBBBBB", body)
        elif tag == b"PLTE":
            plte = body
        elif tag == b"tRNS":
            trns = body
        elif tag == b"IDAT":
            idat.append(body)
        elif tag == b"IEND":
            break
    w, h, depth, ctype, _comp, _filt, interlace = ihdr
    if depth != 8 or interlace or ctype not in (0, 2, 3, 4, 6):
        raise ValueError("%s: only 8-bit, non-interlaced PNGs (save it as 8-bit RGBA)" % path)
    ch = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[ctype]
    raw = zlib.decompress(b"".join(idat))
    stride = w * ch
    pix = bytearray(h * stride)
    prev = bytearray(stride)
    p = 0
    for y in range(h):
        ft = raw[p]
        line = bytearray(raw[p + 1:p + 1 + stride])
        p += 1 + stride
        if ft == 1:
            for i in range(ch, stride):
                line[i] = (line[i] + line[i - ch]) & 255
        elif ft == 2:
            line = bytearray((a + b) & 255 for a, b in zip(line, prev))
        elif ft == 3:
            for i in range(stride):
                left = line[i - ch] if i >= ch else 0
                line[i] = (line[i] + ((left + prev[i]) >> 1)) & 255
        elif ft == 4:
            for i in range(stride):
                a = line[i - ch] if i >= ch else 0
                b = prev[i]
                c = prev[i - ch] if i >= ch else 0
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        pix[y * stride:(y + 1) * stride] = line
        prev = line
    if ctype == 6:
        return bytes(pix), w, h
    out = bytearray(w * h * 4)
    out[3::4] = b"\xff" * (w * h)
    if ctype == 2:
        out[0::4], out[1::4], out[2::4] = pix[0::3], pix[1::3], pix[2::3]
    elif ctype == 0:
        out[0::4] = out[1::4] = out[2::4] = pix
    elif ctype == 4:
        out[0::4] = out[1::4] = out[2::4] = pix[0::2]
        out[3::4] = pix[1::2]
    else:
        for i, v in enumerate(pix):
            out[i * 4:i * 4 + 3] = plte[v * 3:v * 3 + 3]
            if v < len(trns):
                out[i * 4 + 3] = trns[v]
    return bytes(out), w, h


# ---------------------------------------------------------------- encoding

def half(rgba, w, h):
    """The next mip level: each pixel the average of up to 2x2 (box filter)."""
    nw, nh = max(1, w // 2), max(1, h // 2)
    out = bytearray(nw * nh * 4)
    for y in range(nh):
        y0, y1 = min(2 * y, h - 1), min(2 * y + 1, h - 1)
        for x in range(nw):
            x0, x1 = min(2 * x, w - 1), min(2 * x + 1, w - 1)
            a, b = (y0 * w + x0) * 4, (y0 * w + x1) * 4
            c, d = (y1 * w + x0) * 4, (y1 * w + x1) * 4
            o = (y * nw + x) * 4
            for k in range(4):
                out[o + k] = (rgba[a + k] + rgba[b + k] + rgba[c + k] + rgba[d + k] + 2) >> 2
    return bytes(out), nw, nh


def _q565(r, g, b):
    return ((r * 31 + 127) // 255) << 11 | ((g * 63 + 127) // 255) << 5 | ((b * 31 + 127) // 255)


def _encode_color(px, dxt1):
    """One BC1 colour block (8 bytes, little-endian) for 16 (r, g, b, a) pixels."""
    punch = dxt1 and any(p[3] < 128 for p in px)
    solid = [p for p in px if not punch or p[3] >= 128]
    if not solid:
        return struct.pack("<HHI", 0, 0xFFFF, 0xFFFFFFFF)
    n = len(solid)
    mean = [sum(p[k] for p in solid) / n for k in range(3)]
    # Principal axis by a few power iterations on the covariance.
    cov = [[sum((p[i] - mean[i]) * (p[j] - mean[j]) for p in solid) for j in range(3)]
           for i in range(3)]
    axis = [1.0, 1.0, 1.0]
    for _ in range(6):
        v = [sum(cov[i][j] * axis[j] for j in range(3)) for i in range(3)]
        m = max(abs(x) for x in v)
        if m < 1e-9:
            break
        axis = [x / m for x in v]
    proj = [sum((p[k] - mean[k]) * axis[k] for k in range(3)) for p in solid]
    lo, hi = solid[proj.index(min(proj))], solid[proj.index(max(proj))]
    # Inset the ends a little, as most encoders do, to spend the range on the bulk of the block.
    inset = [(hi[k] - lo[k]) / 16 for k in range(3)]
    hi = [min(255, max(0, round(hi[k] - inset[k]))) for k in range(3)]
    lo = [min(255, max(0, round(lo[k] + inset[k]))) for k in range(3)]
    c0, c1 = _q565(*hi), _q565(*lo)
    if punch:
        c0, c1 = min(c0, c1), max(c0, c1)       # c0 <= c1: three colours and transparent
    elif c0 < c1:
        c0, c1 = c1, c0
    p0, p1 = _rgb565(c0), _rgb565(c1)
    if c0 > c1:
        pal = [p0, p1, tuple((2 * a + b) // 3 for a, b in zip(p0, p1)),
               tuple((a + 2 * b) // 3 for a, b in zip(p0, p1))]
    elif punch:
        pal = [p0, p1, tuple((a + b) // 2 for a, b in zip(p0, p1))]
    else:
        pal = [p0]                              # c0 == c1: one colour
    idx = 0
    for i, p in enumerate(px):
        if punch and p[3] < 128:
            k = 3
        else:
            k = min(range(len(pal)), key=lambda j: (p[0] - pal[j][0]) ** 2 +
                    (p[1] - pal[j][1]) ** 2 + (p[2] - pal[j][2]) ** 2)
        idx |= k << (2 * i)
    return struct.pack("<HHI", c0, c1, idx)


def _encode_alpha5(px):
    al = [p[3] for p in px]
    a0, a1 = max(al), min(al)
    if a0 == a1:
        return bytes((a0, a1)) + bytes(6)
    pal = [a0, a1] + [((6 - i) * a0 + (1 + i) * a1) // 7 for i in range(6)]
    bits = 0
    for i, a in enumerate(al):
        bits |= min(range(8), key=lambda j: abs(a - pal[j])) << (3 * i)
    return bytes((a0, a1)) + bits.to_bytes(6, "little")


def encode_level(fmt, rgba, w, h):
    """One mip level's blocks, row-major, canonical byte order."""
    if fmt == "argb8":
        out = bytearray(len(rgba))
        out[0::4], out[1::4], out[2::4], out[3::4] = rgba[2::4], rgba[1::4], rgba[0::4], rgba[3::4]
        return bytes(out)
    wb, hb = (w + 3) // 4, (h + 3) // 4
    out = bytearray()
    for by in range(hb):
        for bx in range(wb):
            px = []
            for i in range(16):
                x, y = min(bx * 4 + i % 4, w - 1), min(by * 4 + i // 4, h - 1)
                o = (y * w + x) * 4
                px.append(tuple(rgba[o:o + 4]))
            if fmt == "dxt1":
                out += _encode_color(px, True)
            elif fmt == "dxt5":
                out += _encode_alpha5(px) + _encode_color(px, False)
            else:
                a = 0
                for i, p in enumerate(px):
                    a |= ((p[3] * 15 + 127) // 255) << (4 * i)
                out += a.to_bytes(8, "little") + _encode_color(px, False)
    return bytes(out)


def encode(fmt, rgba, w, h, levels):
    """A Texture of `levels` mip levels from RGBA pixels."""
    out = []
    for level in range(levels):
        if level:
            rgba, w, h = half(rgba, w, h)
        out.append(encode_level(fmt, rgba, w, h))
    return out


def read_any(data):
    return read_xpr2(data) if data[:4] == b"XPR2" else read_ps3(data)


def resize(rgba, w, h, nw, nh):
    """Nearest-neighbour resize (only for --resize)."""
    out = bytearray(nw * nh * 4)
    for y in range(nh):
        sy = y * h // nh
        for x in range(nw):
            o = (sy * w + x * w // nw) * 4
            out[(y * nw + x) * 4:(y * nw + x) * 4 + 4] = rgba[o:o + 4]
    return bytes(out)


def texture_name(data):
    """The name a mod's textures folder replaces this XPR2 texture by: its own (lower case), or
    for the front end's, all named "strName", the CRC-32 of the whole entry as eight hex digits
    (src/nbajam_textures.cpp works it out the same way)."""
    name = Xpr2(data).name.decode("latin1")
    if name and name != "strName":
        return name.lower()
    return "%08x" % zlib.crc32(data)


def archive_textures(path, only=None):
    """(entry, data, name) for each texture in an .ast archive whose name has `only`."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import bgfa
    for e in bgfa.Archive.load(path).entries:
        if only and only.lower() not in (e.name or "").lower() and e.name:
            continue
        data = e.data
        if data[:4] != b"XPR2":
            continue
        try:
            name = texture_name(data)
        except ValueError:
            continue
        if only and only.lower() not in name:
            continue
        yield e, data, name


def is_archive(path):
    with open(path, "rb") as f:
        return f.read(8) == b"BGFA1.05"


def describe(data):
    if data[:4] == b"XPR2":
        x = Xpr2(data)
        return ("XPR2 %s %dx%d tiled=%d max_level=%d packed=%d mip_addr=0x%x hsz=0x%x dsz=0x%x "
                "len=0x%x name=%r fetch=%s; a mod replaces it with textures/%s.png" % (
                    x.fmt or hex(x.xformat), x.width, x.height, x.tiled, x.max_level, x.packed,
                    x.mip_address, x.hsz, x.dsz, len(data), x.name,
                    " ".join("%08x" % v for v in x.fetch), texture_name(data)))
    t = read_ps3(data)
    return "%s %s %dx%d levels=%d" % ("DDS" if data[:4] == b"DDS " else "GTF", t.fmt, t.width,
                                      t.height, len(t.levels))


def cmd_info(args):
    for path in args.files:
        if is_archive(path):
            n = 0
            for _e, data, name in archive_textures(path, args.only):
                x = Xpr2(data)
                print("%-40s %4dx%-4d %s" % (name, x.width, x.height, x.fmt or hex(x.xformat)))
                n += 1
            sys.stdout.flush()
            print("(%s: %d textures)" % (path, n), file=sys.stderr)
            continue
        with open(path, "rb") as f:
            print("%s: %s" % (path, describe(f.read())))
    return 0


def write_texture_png(tex, out):
    data, w, h = pixels(tex)
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    write_png(out, data, w, h)


def cmd_export(args):
    bad = 0
    for path in args.files:
        if is_archive(path):
            out_dir = args.out or os.path.splitext(os.path.basename(path))[0]
            n = 0
            for _e, data, name in archive_textures(path, args.only):
                try:
                    tex = read_xpr2(data)
                except ValueError as ex:
                    print("skip %s: %s" % (name, ex))
                    bad += 1
                    continue
                out = os.path.join(out_dir, name + ".png")
                write_texture_png(tex, out)
                print("%s %dx%d -> %s" % (tex.fmt, tex.width, tex.height, out))
                n += 1
            print("%s: %d textures" % (path, n))
            continue
        with open(path, "rb") as f:
            data = f.read()
        try:
            tex = read_any(data)
        except ValueError as ex:
            print("skip %s: %s" % (path, ex))
            bad += 1
            continue
        name = os.path.splitext(os.path.basename(path))[0] + ".png"
        out = os.path.join(args.out or os.path.dirname(os.path.abspath(path)), name)
        write_texture_png(tex, out)
        hint = ""
        if data[:4] == b"XPR2":
            hint = "; a mod replaces it with textures/%s.png" % texture_name(data)
        print("%s: %s %dx%d -> %s%s" % (path, tex.fmt, tex.width, tex.height, out, hint))
    return 1 if bad else 0


def write_dds(path, tex):
    """A DDS of `tex`'s levels (DXT1/3/5 or argb8)."""
    fourcc = {"dxt1": b"DXT1", "dxt3": b"DXT3", "dxt5": b"DXT5"}.get(tex.fmt)
    flags = 0x1 | 0x2 | 0x4 | 0x1000 | (0x20000 if len(tex.levels) > 1 else 0)
    flags |= 0x80000 if fourcc else 0x8
    first = len(tex.levels[0])
    pitch_or_size = first if fourcc else tex.width * 4
    hdr = struct.pack("<4s7I44x", b"DDS ", 124, flags, tex.height, tex.width, pitch_or_size, 0,
                      len(tex.levels))
    if fourcc:
        pf = struct.pack("<II4s5I", 32, 0x4, fourcc, 0, 0, 0, 0, 0)
    else:
        pf = struct.pack("<II4s5I", 32, 0x41, b"\0\0\0\0", 32, 0xFF0000, 0xFF00, 0xFF, 0xFF000000)
    caps = 0x1000 | (0x400008 if len(tex.levels) > 1 else 0)
    hdr += pf + struct.pack("<5I", caps, 0, 0, 0, 0)
    assert len(hdr) == 128
    with open(path, "wb") as f:
        f.write(hdr)
        for level in tex.levels:
            f.write(level)


def cmd_dds(args):
    to_file = bool(args.out) and args.out.lower().endswith(".dds")  # -o NAME.dds: that file
    if to_file and len(args.pngs) > 1:
        raise SystemExit("-o %s names one file, for one PNG; give a folder for several" % args.out)
    for png in args.pngs:
        rgba, w, h = read_png(png)
        fmt = args.format or ("dxt5" if any(a != 255 for a in rgba[3::4]) else "dxt1")
        levels = 1 + int(math.log2(max(w, h))) if w and h else 1
        tex = Texture(fmt, w, h, encode(fmt, rgba, w, h, levels))
        out = args.out if to_file else os.path.join(
            args.out or os.path.dirname(os.path.abspath(png)), os.path.splitext(os.path.basename(png))[0] + ".dds")
        os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
        write_dds(out, tex)
        print("%s: %s %dx%d, %d levels -> %s" % (png, fmt, w, h, len(tex.levels), out))
    return 0


def cmd_import(args):
    with open(args.like, "rb") as f:
        like = Xpr2(f.read())
    rgba, w, h = read_png(args.png)
    if (w, h) != (like.width, like.height):
        if not args.resize:
            raise SystemExit("%s is %dx%d but %s is %dx%d (--resize to scale it)" % (
                args.png, w, h, args.like, like.width, like.height))
        rgba, w, h = resize(rgba, w, h, like.width, like.height), like.width, like.height
    fmt = args.format or like.fmt
    if fmt not in XENOS:
        raise SystemExit("%s's format 0x%x isn't one we write; pick --format" % (
            args.like, like.xformat))
    tex = Texture(fmt, w, h, encode(fmt, rgba, w, h, like.max_level + 1))
    data = build_xpr2(tex, like=like)
    with open(args.out, "wb") as f:
        f.write(data)
    print("%s: %s %dx%d, %d levels, %d bytes" % (args.out, fmt, w, h, len(tex.levels), len(data)))
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("info"); p.add_argument("files", nargs="+")
    p.add_argument("--only", help="an archive's textures whose name has this")
    p.set_defaults(fn=cmd_info)
    p = sub.add_parser("export"); p.add_argument("files", nargs="+")
    p.add_argument("-o", "--out", help="folder for the PNGs (default: beside each texture; for "
                   "an archive, a folder named after it)")
    p.add_argument("--only", help="an archive's textures whose name has this")
    p.set_defaults(fn=cmd_export)
    p = sub.add_parser("dds"); p.add_argument("pngs", nargs="+")
    p.add_argument("-o", "--out", help="the DDS file (NAME.dds, for one PNG) or a folder for them "
                   "(default: beside each PNG)")
    p.add_argument("--format", choices=["dxt1", "dxt3", "dxt5"])
    p.set_defaults(fn=cmd_dds)
    p = sub.add_parser("import"); p.add_argument("png")
    p.add_argument("--like", required=True, help="the XPR2 it replaces")
    p.add_argument("-o", "--out", required=True)
    p.add_argument("--format", choices=sorted(XENOS))
    p.add_argument("--resize", action="store_true", help="scale the PNG to the original's size")
    p.set_defaults(fn=cmd_import)
    args = ap.parse_args()
    return args.fn(args) or 0


if __name__ == "__main__":
    sys.exit(main())
