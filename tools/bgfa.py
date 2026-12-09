#!/usr/bin/env python3
"""Read, list, extract and rebuild EA BGFA1.05 archives (the game's .ast files).

Layout (all integers little-endian):

    0x00  "BGFA1.05"
    0x08  u32  n1            entry count plus a small extra (kept as found)
    0x0C  u32  count         number of entries
    0x10  u32  header size   0x40
    0x14  u32  0
    0x18  u32  table size    type list + entries; data follows the table
    0x1C  u32  0
    0x20  u8[8] widths       [flag, type, id, offset, csize, usize-csize, offset shift, 0]
    0x28  u32  type count
    0x2C  u32  name length   fixed name field per entry, 0 when entries are unnamed
    0x30  16 bytes of zeros
    0x40  u32[type count]    type tags (e.g. "RPX." = XPR2 texture, "FTG." = PS3 GTF texture)
          entries            u8 flags (bit 0: zlib, bit 1: RefPack), then type index, id,
                             offset >> shift, compressed size and (uncompressed - compressed)
                             size, each in its width in bytes, then the name
          data               each entry's blob, zlib-compressed when flags bit 0 is set and
                             RefPack-compressed (tools/refpack.py) when bit 1 is: only
                             attribdb_big.ast's two entries are

Front-end archives have no names: an entry's id is (archive hash << 32) | index, and the
archive hash differs between platforms.

    python tools/bgfa.py list ARCHIVE
    python tools/bgfa.py extract ARCHIVE -o DIR
    python tools/bgfa.py check ARCHIVE...      rebuild in memory and compare with the original
    python tools/bgfa.py rebuild ARCHIVE DIR -o OUT
                                               ARCHIVE with the entries DIR has changed: DIR is
                                               a folder from `extract` (only the files changed
                                               need to be there), each compressed as before

For a mod, put OUT at the archive's own path inside the mod folder (mods/README.md).
"""
import argparse
import concurrent.futures
import os
import struct
import sys
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import refpack  # noqa: E402

MAGIC = b"BGFA1.05"
HEADER_SIZE = 0x40

# Known type tags, as stored (bytes) -> short label.
TYPE_LABELS = {
    b"RPX.": "xpr2",      # Xbox 360 texture (XPR2)
    b"FTG.": "gtf",       # PS3 texture (GTF)
    b"\x01\x01\xc0\xea": "geo",
    b"\x30\x01\xc0\xea": "mesh",
    b"\x53\x33\x23\x6c": "dds",
    b"\xd9\xb6\xe5\x8f": "xml",
    b"\xd3\x23\x49\x26": "fe_tex",    # front end texture: XPR2 on 360, DDS on PS3
    b"\xd2\x23\x49\x26": "fe_geo",
    b"\xd5\x23\x49\x26": "apt_const",
    b"\xd6\x23\x49\x26": "apt",
    b"\xbe\x92\x74\x1f": "shader",
    b"\x85\x19\x05\x18": "shader_src",
}


def type_label(tag):
    return TYPE_LABELS.get(tag, tag.hex())


class Entry:
    __slots__ = ("flags", "type", "id", "name", "_stored", "_level", "usize_field", "_data", "order",
                 "gap")

    def __init__(self, flags, type_index, ident, name, stored, usize_field=None, order=0):
        self.flags = flags
        self.type = type_index
        self.id = ident
        self.name = name
        self._stored = stored           # bytes exactly as in the archive (compressed or raw)
        self._level = 9                 # zlib level for set_data's pending compression
        self.usize_field = usize_field  # the archive's (uncompressed - compressed) field
        self._data = None
        self.order = order              # position of the blob in the data area
        self.gap = b""                  # bytes after the blob up to the next one, as found

    @property
    def stored(self):
        """The bytes exactly as in the archive (compressed or raw)."""
        if self._stored is None:
            self._stored = zlib.compress(self._data, self._level)
        return self._stored

    @stored.setter
    def stored(self, value):
        self._stored = value

    @property
    def compressed(self):
        return bool(self.flags & 1)

    @property
    def refpacked(self):
        return bool(self.flags & 2) and not self.flags & 1

    @property
    def data(self):
        if self._data is None:
            if self.compressed:
                self._data = zlib.decompress(self.stored)
            elif self.refpacked:
                self._data = refpack.decompress(self.stored)
            else:
                self._data = self.stored
        return self._data

    def set_data(self, data, level=9):
        """Replace the contents, compressing as the original entry was."""
        self._data = data
        if self.compressed:
            # Compressed when first needed; Archive.build compresses all the pending ones at
            # once, on every core (zlib lets go of Python's lock while it works).
            self._stored = None
            self._level = level
        elif self.refpacked:
            self.stored = refpack.compress(data)
        else:
            self.stored = data
        self.usize_field = None
        self.gap = None                 # recomputed: zero padding to the alignment

    @property
    def key(self):
        """Name, or for unnamed entries the index half of the id (stable across platforms)."""
        return self.name if self.name else "#%08x" % (self.id & 0xFFFFFFFF)


class Archive:
    def __init__(self):
        self.n1_extra = 1
        self.widths = bytearray(8)
        self.namelen = 0
        self.types = []
        self.entries = []
        self.pad_after_table = b""
        self.align = 16
        self.trailer = b""

    # ---- reading ----
    @classmethod
    def load(cls, path):
        with open(path, "rb") as f:
            return cls.parse(f.read())

    @classmethod
    def parse(cls, d):
        if d[:8] != MAGIC:
            raise ValueError("not a BGFA1.05 archive (magic %r)" % d[:8])
        a = cls()
        n1, count, hsz, _z0, tbl, _z1 = struct.unpack_from("<6I", d, 8)
        a.n1_extra = n1 - count
        a.widths = bytearray(d[0x20:0x28])
        ntypes, a.namelen = struct.unpack_from("<II", d, 0x28)
        w = a.widths
        o = hsz
        a.types = [d[o + 4 * i:o + 4 * i + 4] for i in range(ntypes)]
        o += 4 * ntypes
        raw = []
        for _ in range(count):
            flags = d[o]; o += 1
            vals = []
            for k in (1, 2, 3, 4, 5):
                vals.append(int.from_bytes(d[o:o + w[k]], "little")); o += w[k]
            t, ident, off, cs, us = vals
            name = d[o:o + a.namelen].split(b"\0")[0].decode("latin1"); o += a.namelen
            raw.append((flags, t, ident, off << w[6], cs, us, name))
        table_end = hsz + tbl
        assert o == table_end, (o, table_end)
        by_off = sorted(range(count), key=lambda i: raw[i][3])
        order = {i: n for n, i in enumerate(by_off)}
        for i, (flags, t, ident, off, cs, us, name) in enumerate(raw):
            a.entries.append(Entry(flags, t, ident, name, d[off:off + cs], us, order[i]))
        first = raw[by_off[0]][3] if count else len(d)
        a.pad_after_table = d[table_end:first]
        for n, i in enumerate(by_off):
            end = raw[i][3] + raw[i][4]
            nxt = raw[by_off[n + 1]][3] if n + 1 < count else end
            a.entries[i].gap = d[end:max(end, nxt)]
        last = max((r[3] + r[4] for r in raw), default=table_end)
        a.trailer = d[last:]
        # Alignment: the largest power of two (up to 2 KB) every blob starts on.
        offs = [r[3] for r in raw]
        a.align = 1 << w[6]
        while a.align < 2048 and all(x % (a.align * 2) == 0 for x in offs):
            a.align *= 2
        return a

    # ---- writing ----
    def type_index(self, tag):
        if tag not in self.types:
            self.types.append(tag)
        return self.types.index(tag)

    def compress_pending(self):
        """Compress every entry set_data left pending, on as many threads as there are cores."""
        pending = [e for e in self.entries if e._stored is None]
        if len(pending) > 1:
            with concurrent.futures.ThreadPoolExecutor() as pool:
                done = pool.map(lambda e: zlib.compress(e._data, e._level), pending)
                for e, stored in zip(pending, done):
                    e._stored = stored

    def build(self):
        self.compress_pending()
        w = self.widths
        count = len(self.entries)
        # Widths must hold the values; grow them if a rebuilt archive needs more room.
        for e in self.entries:
            if e.usize_field is None:
                e.usize_field = len(e.data) - len(e.stored)
        need = {
            1: max([e.type for e in self.entries] + [0]),
            2: max([e.id for e in self.entries] + [0]),
            4: max([len(e.stored) for e in self.entries] + [0]),
            5: max([e.usize_field for e in self.entries] + [0]),
        }
        for k, v in need.items():
            while v >= (1 << (8 * w[k])) and not (k == 1 and w[k] == 0 and v == 0):
                w[k] += 1
        if any(e.type for e in self.entries) and w[1] == 0:
            w[1] = 1
        if any(e.name for e in self.entries):
            self.namelen = max(self.namelen, max(len(e.name) + 1 for e in self.entries))
        ent_size = 1 + sum(w[1:6]) + self.namelen
        table = 4 * len(self.types) + ent_size * count
        table_end = HEADER_SIZE + table
        # Data layout in blob order.
        pos = table_end + len(self.pad_after_table)
        offsets = {}
        unit = 1 << w[6]
        for e in sorted(self.entries, key=lambda e: e.order):
            a = unit if e.gap is not None else self.align
            pos = (pos + a - 1) & ~(a - 1)
            offsets[id(e)] = pos
            pos += len(e.stored) + len(e.gap or b"")
        # Offsets must fit their field after the shift.
        while (max(offsets.values(), default=0) >> w[6]) >= (1 << (8 * w[3])):
            w[3] += 1
            return self.build()
        out = bytearray()
        out += MAGIC
        out += struct.pack("<6I", count + self.n1_extra, count, HEADER_SIZE, 0, table, 0)
        out += bytes(w)
        out += struct.pack("<II", len(self.types), self.namelen)
        out += bytes(16)
        for t in self.types:
            out += t
        for e in self.entries:
            off = offsets[id(e)]
            assert off & ((1 << w[6]) - 1) == 0
            out.append(e.flags)
            for k, v in ((1, e.type), (2, e.id), (3, off >> w[6]), (4, len(e.stored)), (5, e.usize_field)):
                out += v.to_bytes(w[k], "little")
            nb = e.name.encode("latin1")
            out += nb + bytes(self.namelen - len(nb))
        out += self.pad_after_table
        for e in sorted(self.entries, key=lambda e: e.order):
            off = offsets[id(e)]
            out += bytes(off - len(out))
            out += e.stored
            out += e.gap or b""
        out += self.trailer
        return bytes(out)

    def save(self, path):
        data = self.build()
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        return len(data)

    # ---- helpers ----
    def type_tag(self, e):
        return self.types[e.type]

    def find(self, key):
        for e in self.entries:
            if e.key == key:
                return e
        return None

    def add(self, tag, ident, name, data, flags=0x11):
        e = Entry(flags, self.type_index(tag), ident, name, b"", order=len(self.entries) + 1 + max((x.order for x in self.entries), default=0))
        e.set_data(data)
        self.entries.append(e)
        return e


def ext_for(data):
    for magic, ext in ((b"XPR2", ".xpr"), (b"DDS ", ".dds"), (b"RSF\0", ".rsf"), (b"Apt ", ".apt"),
                       (b"<?xm", ".xml"), (b"<roo", ".xml"), (b"<par", ".xml"), (b"<!--", ".xml"),
                       (b"\x01\x05\x00\x00", ".gtf")):
        if data.startswith(magic):
            return ext
    return ".bin"


def cmd_list(args):
    a = Archive.load(args.archive)
    print("%d entries, types %s, widths %s, align %d" % (
        len(a.entries), [type_label(t) for t in a.types], a.widths.hex(), a.align))
    for e in a.entries:
        print("%-10s %016x %02x %9d %9d  %s" % (type_label(a.type_tag(e)), e.id, e.flags,
                                                len(e.stored), len(e.stored) + e.usize_field, e.key))


def cmd_extract(args):
    a = Archive.load(args.archive)
    os.makedirs(args.out, exist_ok=True)
    for e in a.entries:
        data = e.data
        name = entry_file_name(e, data)
        with open(os.path.join(args.out, name), "wb") as f:
            f.write(data)
    print("extracted %d entries to %s" % (len(a.entries), args.out))


def entry_file_name(e, data):
    return e.key.replace("#", "id_") + ext_for(data)


def cmd_rebuild(args):
    a = Archive.load(args.archive)
    by_stem = {}
    for e in a.entries:
        by_stem[e.key.replace("#", "id_").lower()] = e
    changed = same = 0
    unknown = []
    for name in sorted(os.listdir(args.dir)):
        path = os.path.join(args.dir, name)
        if not os.path.isfile(path):
            continue
        e = by_stem.get(os.path.splitext(name)[0].lower())
        if e is None:
            unknown.append(name)
            continue
        with open(path, "rb") as f:
            data = f.read()
        if data == e.data:
            same += 1
            continue
        if args.verbose:
            print("replace %s (%d -> %d bytes)" % (e.key, len(e.data), len(data)))
        e.set_data(data)
        changed += 1
    for name in unknown:
        print("warning: %s isn't an entry of %s (names are as `extract` writes them); skipped"
              % (name, os.path.basename(args.archive)))
    size = a.save(args.out)
    # Read it back: every entry must come out as it went in.
    b = Archive.load(args.out)
    assert [(e.key, e.data) for e in b.entries] == [(e.key, e.data) for e in a.entries]
    print("%s: %d entries replaced, %d unchanged, %d bytes" % (args.out, changed, same, size))
    return 1 if unknown and args.strict else 0


def cmd_check(args):
    bad = 0
    for p in args.archives:
        d = open(p, "rb").read()
        try:
            out = Archive.parse(d).build()
        except Exception as ex:  # report and continue
            print("FAIL %s: %s" % (p, ex)); bad += 1; continue
        if out != d:
            n = next((i for i in range(min(len(out), len(d))) if out[i] != d[i]), min(len(out), len(d)))
            print("DIFF %s at 0x%x (sizes %d vs %d)" % (p, n, len(out), len(d))); bad += 1
        elif args.verbose:
            print("ok   %s" % p)
    print("%d of %d archives differ" % (bad, len(args.archives)))
    return 1 if bad else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("list"); p.add_argument("archive"); p.set_defaults(fn=cmd_list)
    p = sub.add_parser("extract"); p.add_argument("archive"); p.add_argument("-o", "--out", required=True)
    p.set_defaults(fn=cmd_extract)
    p = sub.add_parser("rebuild"); p.add_argument("archive"); p.add_argument("dir")
    p.add_argument("-o", "--out", required=True)
    p.add_argument("-v", "--verbose", action="store_true")
    p.add_argument("--strict", action="store_true", help="fail when DIR has files that aren't entries")
    p.set_defaults(fn=cmd_rebuild)
    p = sub.add_parser("check"); p.add_argument("archives", nargs="+"); p.add_argument("-v", "--verbose", action="store_true")
    p.set_defaults(fn=cmd_check)
    args = ap.parse_args()
    return args.fn(args) or 0


if __name__ == "__main__":
    sys.exit(main())
