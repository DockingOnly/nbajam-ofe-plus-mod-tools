#!/usr/bin/env python3
"""Read, check and edit EA's TDB databases (NBA JAM: On Fire Edition's .db files).

The game keeps its rosters, ratings, Jam Store, Road Trip and Remix tables in
data/xenon/database/bounce.db and its English text in data/xenon/loc/eng_us.db. Both are
EA "t3db" databases, the same family FIFA and NBA Live used. This tool needs only Python 3.11+.

Layout (all integers big-endian):

    0x00  "DB" 00 08
    0x04  u32  1
    0x08  u32  file size
    0x0C  u32  0
    0x10  u32  table count
    0x14  u32  CRC of bytes 0x00-0x13
    0x18  table list: char[4] table name, u32 offset (from the end of the list's CRC)
          u32  CRC of the list
          tables, each:
    +0x00 u32  flags: 0x02, plus 0x40 when the table has compressed strings
    +0x04 u32  record size in bytes
    +0x08 u32  record size in bits - 1
    +0x0C u32  size of the string area (0 without compressed strings)
    +0x10 u16  record count, u16 valid record count
    +0x14 u32  0x0000FFFF
    +0x18 u8   field count, 7 zero bytes
    +0x20 u32  CRC of +0x00-+0x1F
    +0x24 fields, 16 bytes each: u32 type, u32 bit offset in the record, char[4] name, u32 bits
          records, each a bit string: a field is `bits` bits at `bit offset`, most significant
          bit first
          string area: Huffman tree, then the compressed strings
          zero padding to a multiple of 4 bytes
          u32  CRC of everything from the fields to here

Field types: 0 text of bits/8 bytes (NUL padded), 3 integer, 4 float (32-bit IEEE), 13 and
14 compressed text (this game uses no others). An integer is stored as its value minus the
field's lowest value (`rangelow` in the database's meta XML), so BirthYear 1985 with rangelow
1900 is stored as 85, and a rating of -1 with rangelow -1 as 0.

Compressed text fields hold a 32-bit offset into the table's string area, 0xFFFFFFFF for no
string. There, a string is its length in characters (u8 for type 13, u16 for type 14), then its
characters as Huffman codes, most significant bit first, in bits / 8 + 1 bytes: zero bits pad
the last byte, and codes that fill whole bytes get a zero byte more. Strings follow each other
in record order, then field order, each written once. The tree comes first: 2 bytes per child,
`node, char`; node 0 means the child is a leaf holding char. Node n's children are the
entries 2n (bit 0) and 2n + 1 (bit 1), and node 0 is the root. All the table's compressed
fields share its tree.

The CRCs are CRC-32 with polynomial 0x04C11DB7, most significant bit first, starting from
0xFFFFFFFF, not inverted at the end (CRC-32/MPEG-2).

Names: tables and fields have four-letter short names (GJCv, VhAs). The game's
<name>-meta.xml (next to the .db in the extracted game) gives their long names
(LanguageStrings, stringid) and each integer's range. This tool reads the one next to the
file, else the one in game/extracted with the same tables, and every command takes either
name.

    python tools/tdb.py dump FILE [--table T] [--records] [--limit N]
    python tools/tdb.py check FILE...           decode every table, rebuild the file in memory
                                                and compare it with the original byte for byte
    python tools/tdb.py find FILE TEXT          records whose text fields contain TEXT
    python tools/tdb.py get FILE TABLE ROW [FIELD...]
    python tools/tdb.py set FILE TABLE ROW FIELD=VALUE... [-o OUT]
    python tools/tdb.py add FILE TABLE [--copy ROW] [--at N] FIELD=VALUE... [-o OUT]
    python tools/tdb.py export FILE TABLE [-o CSV]
    python tools/tdb.py import FILE TABLE CSV [-o OUT]
    python tools/tdb.py sort FILE [-o OUT]       the string table: hashids from stringids,
                                                records in hashid order
    python tools/tdb.py diff FILE OTHER [TABLE...]  what OTHER changes (a mod's file against the
                                                game's): records by number, strings by stringid

ROW is a record number or FIELD=VALUE (the first record with that value). `set`, `add`,
`import` and `sort` write OUT, or FILE itself when -o is left out. A string that needs a
character the table's Huffman tree lacks gets a new tree built from all of the table's strings
(as EA's are: no code longer than 12 bits); --new-tree builds one anyway.

The string table (eng_us.db's LanguageStrings): the game finds a string by hashid, its hash of
the stringid the game's screens ask for (string_hash in this file). Its records are kept in hashid
order, as the game's own file has them (the game finds them in any order). Writing the table
gives every record the hashid of its stringid and sorts the records, so record numbers can
change; hashid isn't set by hand.

    python tools/tdb.py add eng_us.db LanguageStrings stringid=TXT_MY_LINE "sourcetext=My line"

adds a string where its hashid puts it. The string table's CSV `import` matches rows by
stringid (its record column is ignored), and a row with a new stringid adds a string. Ids are
matched without case, as the game does.
"""
import argparse
import bisect
import csv
import os
import struct
import sys
import xml.etree.ElementTree as ET

MAGIC = b"DB\x00\x08"
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

T_TEXT, T_BINARY, T_SINT, T_UINT, T_FLOAT, T_VARCHAR, T_LONGVARCHAR = 0, 1, 2, 3, 4, 13, 14
TYPE_NAMES = {T_TEXT: "text", T_BINARY: "binary", T_SINT: "signed", T_UINT: "int", T_FLOAT: "float",
              T_VARCHAR: "ztext", T_LONGVARCHAR: "ztext16"}
COMPRESSED = (T_VARCHAR, T_LONGVARCHAR)
NO_STRING = 0xFFFFFFFF              # a compressed field's offset when the record has no string
MAX_CODE_BITS = 12                  # the longest Huffman code in EA's trees


# ---------------------------------------------------------------- CRC-32/MPEG-2

def _crc_table():
    t = []
    for i in range(256):
        c = i << 24
        for _ in range(8):
            c = ((c << 1) ^ 0x04C11DB7) if c & 0x80000000 else (c << 1)
        t.append(c & 0xFFFFFFFF)
    return t


_CRC = _crc_table()


def crc32(data, crc=0xFFFFFFFF):
    t = _CRC
    for b in data:
        crc = ((crc << 8) & 0xFFFFFFFF) ^ t[(crc >> 24) ^ b]
    return crc


# ---------------------------------------------------------------- string ids

# The string database's table and fields (eng_us-meta.xml: LanguageStrings, stringid, hashid,
# sourcetext). The game's screens name a string by its stringid; the game hashes that and
# finds the record whose hashid is the hash.
STRINGS_TABLE, F_STRINGID, F_HASHID, F_SOURCETEXT = "GJCv", "VhAs", "jKhj", "bYbZ"


def _crc_table_reflected():
    t = []
    for i in range(256):
        c = i
        for _ in range(8):
            c = (c >> 1) ^ 0xEDB88320 if c & 1 else c >> 1
        t.append(c)
    return t


_CRC_R = _crc_table_reflected()


def string_hash(string_id):
    """The game's hash of a string id (sub_824CF908, which LocalizationInterface calls): CRC-32
    with the reflected polynomial 0xEDB88320, starting from 0 and not inverted, over the id's
    bytes with bit 0x20 cleared. So letters count without case ("TXT_a" is "TXT_A"). The hashid
    field holds the hash as its stored bits (the meta XML's range shows it less 2^31)."""
    t = _CRC_R
    crc = 0
    for b in bytes_of(string_id) if isinstance(string_id, str) else string_id:
        crc = t[(crc ^ (b & 0xDF)) & 0xFF] ^ (crc >> 8)
    return crc


def _longest_rising(values):
    """The length of the longest non-decreasing subsequence: len(values) less this is how many
    must move to sort them."""
    tails = []
    for v in values:
        i = bisect.bisect_right(tails, v)
        if i == len(tails):
            tails.append(v)
        else:
            tails[i] = v
    return len(tails)


# ---------------------------------------------------------------- text

def text_of(raw):
    """Bytes as text: UTF-8 when they are, else Latin-1 (every byte stays itself)."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


def bytes_of(text):
    return text.encode("utf-8")


# ---------------------------------------------------------------- Huffman

class Huffman:
    """A table's Huffman tree: a list of (node, char) children, two per node."""

    def __init__(self, entries):
        self.entries = entries
        self._codes = None

    @classmethod
    def parse(cls, data, pos):
        """Read the tree at pos; its size follows from the nodes reachable from the root."""
        entries = []
        need, n = 1, 0               # nodes the tree has, nodes read
        while n < need:
            for k in range(2):
                node, ch = data[pos + 4 * n + 2 * k], data[pos + 4 * n + 2 * k + 1]
                entries.append((node, ch))
                if node:
                    need = max(need, node + 1)
            n += 1
        return cls(entries)

    def to_bytes(self):
        return bytes(b for e in self.entries for b in e)

    @property
    def size(self):
        return 2 * len(self.entries)

    def symbols(self):
        return {ch for node, ch in self.entries if not node}

    def codes(self):
        """char -> (code, bit count)."""
        if self._codes is None:
            codes = {}
            stack = [(0, 0, 0)]
            while stack:
                n, code, nbits = stack.pop()
                for bit in (0, 1):
                    node, ch = self.entries[2 * n + bit]
                    if node:
                        stack.append((node, (code << 1) | bit, nbits + 1))
                    else:
                        codes[ch] = ((code << 1) | bit, nbits + 1)
            self._codes = codes
        return self._codes

    def decode(self, data, pos, count):
        """count characters from pos; returns (bytes, bits used)."""
        out = bytearray()
        entries = self.entries
        bit = 0
        node = 0
        while len(out) < count:
            b = (data[pos + (bit >> 3)] >> (7 - (bit & 7))) & 1
            bit += 1
            nxt, ch = entries[2 * node + b]
            if nxt:
                node = nxt
            else:
                out.append(ch)
                node = 0
        return bytes(out), bit

    def encode(self, raw):
        codes = self.codes()
        acc = 0
        nbits = 0
        for ch in raw:
            code, n = codes[ch]          # KeyError: the tree lacks ch
            acc = (acc << n) | code
            nbits += n
        # EA's encoder always ends with the byte holding the next bit, so a string whose bits
        # fill whole bytes gets a zero byte more.
        pad = 8 - nbits % 8
        return (acc << pad).to_bytes((nbits + pad) // 8, "big")

    @classmethod
    def build(cls, strings, max_bits=MAX_CODE_BITS):
        """A tree for these strings: Huffman codes no longer than max_bits (as in EA's trees),
        node 0 the root, nodes numbered breadth first."""
        freq = {}
        for s in strings:
            for ch in s:
                freq[ch] = freq.get(ch, 0) + 1
        for ch in (0x20, 0x2E):          # a tree needs two leaves
            if len(freq) < 2:
                freq.setdefault(ch, 0)
        if len(freq) > 256:
            raise ValueError("more than 256 different characters")
        lengths = code_lengths(freq, max_bits)
        # Codes in order of length, the most used characters first.
        syms = sorted(lengths, key=lambda c: (lengths[c], -freq[c], c))
        root = [None, None]
        code = 0
        prev = lengths[syms[0]]
        for i, ch in enumerate(syms):
            n = lengths[ch]
            if i:
                code = (code + 1) << (n - prev)
            prev = n
            node = root
            for k in range(n - 1, 0, -1):
                b = (code >> k) & 1
                if node[b] is None:
                    node[b] = [None, None]
                node = node[b]
            node[code & 1] = ch
        order = [root]                   # internal nodes, breadth first, bit 1 before bit 0
        index = {id(root): 0}
        for node in order:
            for b in (1, 0):
                if isinstance(node[b], list):
                    index[id(node[b])] = len(order)
                    order.append(node[b])
        entries = []
        for node in order:
            for b in (0, 1):
                c = node[b]
                entries.append((index[id(c)], 0) if isinstance(c, list) else (0, c))
        return cls(entries)


def code_lengths(freq, max_bits):
    """Huffman code lengths of at most max_bits for {char: count} (package-merge)."""
    leaves = sorted(((w, (ch,)) for ch, w in freq.items()), key=lambda x: (x[0], x[1]))
    n = len(leaves)
    if n > 1 << max_bits:
        raise ValueError("%d characters don't fit in %d-bit codes" % (n, max_bits))
    level = leaves
    for _ in range(max_bits - 1):
        pairs = [(level[i][0] + level[i + 1][0], level[i][1] + level[i + 1][1])
                 for i in range(0, len(level) - 1, 2)]
        level = sorted(leaves + pairs, key=lambda x: x[0])
    lengths = dict.fromkeys(freq, 0)
    for _w, chars in level[:2 * n - 2]:
        for ch in chars:
            lengths[ch] += 1
    return lengths


# ---------------------------------------------------------------- meta XML

class Meta:
    """Long names and integer ranges from the game's <name>-meta.xml."""

    def __init__(self, path=None):
        self.path = path
        self.tables = {}                 # short -> (long, {field short: (long, rangelow, rangehigh)})
        if path:
            root = ET.parse(path).getroot()
            for t in root.iter("table"):
                fields = {}
                for f in t.iter("field"):
                    fields[f.get("shortname")] = (f.get("name"), int(f.get("rangelow") or 0),
                                                  int(f.get("rangehigh") or 0))
                self.tables[t.get("shortname")] = (t.get("name"), fields)

    @staticmethod
    def find(db_path, tables=()):
        """<name>-meta.xml next to the file, else the extracted game's meta XML that has all
        of these tables (by short name)."""
        stem = os.path.splitext(os.path.basename(db_path))[0]
        here = os.path.join(os.path.dirname(os.path.abspath(db_path)), stem + "-meta.xml")
        if os.path.isfile(here):
            return here
        for game in (os.path.join(REPO, "game", "extracted"), os.path.join(REPO, "game")):
            for folder in ("database", "loc"):
                d = os.path.join(game, "data", "xenon", folder)
                if not os.path.isdir(d):
                    continue
                for name in sorted(os.listdir(d)):
                    if not name.endswith("-meta.xml"):
                        continue
                    p = os.path.join(d, name)
                    try:
                        text = open(p, encoding="utf-8-sig").read()
                    except OSError:
                        continue
                    if all('shortname="%s"' % t in text for t in tables):
                        return p
        return None


# ---------------------------------------------------------------- tables

class Field:
    __slots__ = ("type", "bit", "name", "bits", "long", "low", "high", "index")

    def __init__(self, ftype, bit, name, bits, index):
        self.type = ftype
        self.bit = bit
        self.name = name
        self.bits = bits
        self.long = None
        self.low = 0
        self.high = 0
        self.index = index

    @property
    def width(self):
        """Bits the field takes in the record."""
        return 32 if self.type in COMPRESSED else self.bits

    @property
    def label(self):
        return self.long or self.name

    def describe(self):
        t = TYPE_NAMES.get(self.type, "type %d" % self.type)
        s = "%-4s %-26s %-7s bit %4d, %3d bits" % (self.name, self.long or "", t, self.bit, self.width)
        if self.type in COMPRESSED:
            s += " (up to %d characters)" % (self.bits // 8)
        elif self.type == T_TEXT:
            s += " (up to %d characters)" % (self.bits // 8)
        elif self.type in (T_UINT, T_SINT) and (self.low or self.high):
            s += " (%d to %d)" % (self.low, self.high)
        return s


class Table:
    def __init__(self, name):
        self.name = name
        self.long = None
        self.flags = 2
        self.record_size = 0
        self.nrecords = 0
        self.nvalid = 0
        self.word14 = 0xFFFF
        self.pad = bytes(7)
        self.fields = []
        self.records = []                # bytearray each, the record as stored
        self.strings = {}                # (record, field index) -> bytes, for compressed fields
        self.tree = None
        self.dirty_tree = False
        self.ignore_range = False
        self.note = None

    @property
    def label(self):
        return self.long or self.name

    # -- reading

    @classmethod
    def parse(cls, data, pos, name, end):
        t = cls(name.decode("latin-1"))
        (t.flags, t.record_size, bits_m1, string_size, t.nrecords, t.nvalid, t.word14,
         nfields) = struct.unpack_from(">IIIIHHIB", data, pos)
        t.pad = data[pos + 25:pos + 32]
        crc, = struct.unpack_from(">I", data, pos + 32)
        if crc32(data[pos:pos + 32]) != crc:
            raise ValueError("table %s: header CRC mismatch" % t.name)
        if bits_m1 != t.record_size * 8 - 1:
            raise ValueError("table %s: record bits %d for %d bytes" % (t.name, bits_m1 + 1, t.record_size))
        p = pos + 36
        for i in range(nfields):
            ftype, bit, fname, fbits = struct.unpack_from(">II4sI", data, p)
            t.fields.append(Field(ftype, bit, fname.decode("latin-1"), fbits, i))
            p += 16
        body = p
        for _ in range(t.nrecords):
            t.records.append(bytearray(data[p:p + t.record_size]))
            p += t.record_size
        area = p
        comp = [f for f in t.fields if f.type in COMPRESSED]
        if comp:
            t.tree = Huffman.parse(data, area)
            expect = area + t.tree.size
            ordered = True
            for r in range(t.nrecords):
                for f in comp:
                    off = t.raw(r, f)
                    if off == NO_STRING:
                        t.strings[(r, f.index)] = None
                        continue
                    sp = area + off
                    if f.type == T_VARCHAR:
                        n, head = data[sp], 1
                    else:
                        n, head = struct.unpack_from(">H", data, sp)[0], 2
                    raw, nbits = t.tree.decode(data, sp + head, n)
                    ordered = ordered and sp == expect
                    t.strings[(r, f.index)] = raw
                    expect = sp + head + nbits // 8 + 1
            if not ordered or expect - area != string_size:
                # Another tool's file (shared or moved strings): readable, but saving lays the
                # strings out again, so `check` can't match it byte for byte.
                t.note = "strings not laid out as EA's tools write them"
        p = area + string_size
        p += (-(p - pos)) % 4
        crc, = struct.unpack_from(">I", data, p)
        if crc32(data[body - nfields * 16:p]) != crc:
            raise ValueError("table %s: data CRC mismatch" % t.name)
        if p + 4 != end:
            raise ValueError("table %s ends at %#x, the next starts at %#x" % (t.name, p + 4, end))
        return t

    def apply_meta(self, meta):
        info = meta.tables.get(self.name)
        if not info:
            return
        self.long, fields = info
        for f in self.fields:
            if f.name in fields:
                f.long, f.low, f.high = fields[f.name]

    # -- fields

    def field(self, key):
        for f in self.fields:
            if f.name == key:
                return f
        k = key.lower()
        for f in self.fields:
            if f.name.lower() == k or (f.long and f.long.lower() == k):
                return f
        raise KeyError("table %s has no field %s (fields: %s)"
                       % (self.label, key, ", ".join(f.label for f in self.fields)))

    def raw(self, r, f):
        """The field's bits as an unsigned integer."""
        w = f.width
        rec = self.records[r]
        b0, b1 = f.bit >> 3, (f.bit + w + 7) >> 3
        v = int.from_bytes(rec[b0:b1], "big")
        return (v >> ((b1 << 3) - f.bit - w)) & ((1 << w) - 1)

    def set_raw(self, r, f, value):
        w = f.width
        if not 0 <= value < (1 << w):
            raise ValueError("%s: %d doesn't fit in %d bits" % (f.label, value, w))
        rec = self.records[r]
        b0, b1 = f.bit >> 3, (f.bit + w + 7) >> 3
        shift = (b1 << 3) - f.bit - w
        mask = ((1 << w) - 1) << shift
        v = int.from_bytes(rec[b0:b1], "big")
        v = (v & ~mask) | (value << shift)
        rec[b0:b1] = v.to_bytes(b1 - b0, "big")

    def get(self, r, f):
        if f.type in COMPRESSED:
            raw = self.strings[(r, f.index)]
            return "" if raw is None else text_of(raw)
        v = self.raw(r, f)
        if f.type == T_TEXT:
            raw = v.to_bytes(f.width // 8, "big")
            return text_of(raw.split(b"\0", 1)[0])
        if f.type == T_FLOAT:
            return struct.unpack(">f", v.to_bytes(4, "big"))[0]
        if f.type == T_SINT:
            if v >= 1 << (f.width - 1):
                v -= 1 << f.width
            return v
        if f.type == T_UINT:
            return v + f.low
        return v.to_bytes((f.width + 7) // 8, "big").hex()

    def set(self, r, f, value):
        """Set a field from a value or its text (as `get` shows it)."""
        if f.type in COMPRESSED:
            raw = bytes_of(value) if isinstance(value, str) else bytes(value)
            limit = 255 if f.type == T_VARCHAR else 65535
            if len(raw) > limit:
                raise ValueError("%s: %d characters, at most %d fit" % (f.label, len(raw), limit))
            if not set(raw) <= self.tree.symbols():
                self.dirty_tree = True
            self.strings[(r, f.index)] = raw
            return
        if f.type == T_TEXT:
            raw = bytes_of(value)
            n = f.width // 8
            if len(raw) > n:
                raise ValueError("%s: %r is %d bytes, at most %d fit" % (f.label, value, len(raw), n))
            old = self.raw(r, f).to_bytes(n, "big")
            if old.split(b"\0", 1)[0] == raw:
                return                   # same text: keep the bytes after the NUL as they are
            self.set_raw(r, f, int.from_bytes(raw.ljust(n, b"\0"), "big"))
            return
        if f.type == T_FLOAT:
            self.set_raw(r, f, int.from_bytes(struct.pack(">f", float(value)), "big"))
            return
        if f.type == T_BINARY:
            raw = bytes.fromhex(value) if isinstance(value, str) else bytes(value)
            self.set_raw(r, f, int.from_bytes(raw, "big"))
            return
        v = int(value, 0) if isinstance(value, str) else int(value)
        if f.type == T_SINT:
            if not -(1 << (f.width - 1)) <= v < (1 << (f.width - 1)):
                raise ValueError("%s: %d doesn't fit in %d bits" % (f.label, v, f.width))
            self.set_raw(r, f, v & ((1 << f.width) - 1))
            return
        if (f.low or f.high) and not f.low <= v <= f.high and not self.ignore_range:
            raise ValueError("%s: %d is outside %d to %d (the meta XML's range; --ignore-range "
                             "allows any value the field's bits hold)" % (f.label, v, f.low, f.high))
        if not 0 <= v - f.low < 1 << f.width:
            raise ValueError("%s: %d doesn't fit (%d bits from %d)" % (f.label, v, f.width, f.low))
        self.set_raw(r, f, v - f.low)

    def insert(self, at=None, copy=None):
        """Add a record at `at` (default: the end; later records move up one), a copy of
        record `copy` or all zero bits. Returns its number."""
        if self.nrecords >= 0xFFFF:
            raise ValueError("table %s is full (65535 records)" % self.label)
        at = self.nrecords if at is None else at
        if not 0 <= at <= self.nrecords:
            raise ValueError("table %s: can't add a record at %d" % (self.label, at))
        rec = bytearray(self.records[copy]) if copy is not None else bytearray(self.record_size)
        strings = {}
        for (r, fi), raw in self.strings.items():
            strings[(r + 1 if r >= at else r, fi)] = raw
        for f in self.fields:
            if f.type in COMPRESSED:
                strings[(at, f.index)] = self.strings[(copy, f.index)] if copy is not None else None
        self.strings = strings
        self.records.insert(at, rec)
        self.nrecords += 1
        self.nvalid += 1
        return at

    def reorder(self, order):
        """Put the records in this order (a list of their old numbers)."""
        where = {old: new for new, old in enumerate(order)}
        self.records = [self.records[old] for old in order]
        self.strings = {(where[r], fi): raw for (r, fi), raw in self.strings.items()}

    # -- the string table (LanguageStrings)

    @property
    def is_strings(self):
        names = {f.name for f in self.fields}
        return F_STRINGID in names and F_HASHID in names

    def string_problems(self):
        """(records whose hashid isn't their stringid's hash, records that must move to be in
        hashid order, groups of records the game can't tell apart (one hash, several records))."""
        fid, fh = self.field(F_STRINGID), self.field(F_HASHID)
        hashes = [self.raw(r, fh) for r in range(self.nrecords)]
        wrong = [r for r in range(self.nrecords) if hashes[r] != string_hash(self.get(r, fid))]
        groups = {}
        for r in range(self.nrecords):
            groups.setdefault(string_hash(self.get(r, fid)), []).append(r)
        return wrong, self.nrecords - _longest_rising(hashes), [g for g in groups.values() if len(g) > 1]

    def fix_strings(self):
        """Give each string the hashid of its stringid and put the records in hashid order, as
        the game's own database has them (the game looks strings up by hashid). Returns
        (hashids changed, records moved). Raises ValueError when two records' ids hash alike:
        the game would find only one of them."""
        fid, fh = self.field(F_STRINGID), self.field(F_HASHID)
        wrong, _, same = self.string_problems()
        if same:
            raise ValueError("%s: %s" % (self.label, "; ".join(
                "%s hash alike, so the game can't tell them apart (ids are matched without case)"
                % " and ".join(repr(self.get(r, fid)) for r in g) for g in same)))
        for r in wrong:
            self.set_raw(r, fh, string_hash(self.get(r, fid)))
        hashes = [self.raw(r, fh) for r in range(self.nrecords)]
        moved = self.nrecords - _longest_rising(hashes)
        if moved:
            self.reorder(sorted(range(self.nrecords), key=hashes.__getitem__))
        return len(wrong), moved

    def find_row(self, spec):
        """A record number from "N" or "FIELD=VALUE"."""
        if "=" not in spec:
            r = int(spec, 0)
            if not 0 <= r < self.nrecords:
                raise KeyError("table %s has records 0 to %d" % (self.label, self.nrecords - 1))
            return r
        key, val = spec.split("=", 1)
        f = self.field(key)
        for r in range(self.nrecords):
            if str(self.get(r, f)) == val:
                return r
        raise KeyError("table %s: no record with %s = %s" % (self.label, f.label, val))

    # -- writing

    def build(self):
        comp = [f for f in self.fields if f.type in COMPRESSED]
        area = b""
        if comp:
            if self.dirty_tree:
                self.tree = Huffman.build(s for s in self.strings.values() if s)
                self.dirty_tree = False
            out = [self.tree.to_bytes()]
            off = len(out[0])
            for r in range(self.nrecords):
                for f in comp:
                    raw = self.strings[(r, f.index)]
                    if raw is None:
                        self.set_raw(r, f, NO_STRING)
                        continue
                    head = struct.pack(">B" if f.type == T_VARCHAR else ">H", len(raw))
                    s = head + self.tree.encode(raw)
                    self.set_raw(r, f, off)
                    out.append(s)
                    off += len(s)
            area = b"".join(out)
        flags = self.flags | 0x40 if comp else self.flags
        head = struct.pack(">IIIIHHIB", flags, self.record_size, self.record_size * 8 - 1, len(area),
                           self.nrecords, self.nvalid, self.word14, len(self.fields)) + self.pad
        body = b"".join(struct.pack(">II4sI", f.type, f.bit, f.name.encode("latin-1"), f.bits)
                        for f in self.fields)
        body += b"".join(self.records) + area
        body += bytes((-(len(head) + 4 + len(body))) % 4)
        return head + struct.pack(">I", crc32(head)) + body + struct.pack(">I", crc32(body))


class Database:
    def __init__(self):
        self.word04 = 1
        self.word0c = 0
        self.tables = []
        self.meta = Meta()

    @classmethod
    def parse(cls, data):
        if data[:4] != MAGIC:
            raise ValueError("not a TDB database (no DB\\0\\x08 header)")
        db = cls()
        db.word04, size, db.word0c, n, crc = struct.unpack_from(">IIIII", data, 4)
        if size != len(data):
            raise ValueError("header says %d bytes, the file has %d" % (size, len(data)))
        if crc32(data[:0x14]) != crc:
            raise ValueError("file header CRC mismatch")
        lst = [struct.unpack_from(">4sI", data, 0x18 + 8 * i) for i in range(n)]
        crc, = struct.unpack_from(">I", data, 0x18 + 8 * n)
        if crc32(data[0x18:0x18 + 8 * n]) != crc:
            raise ValueError("table list CRC mismatch")
        base = 0x1C + 8 * n
        for i, (name, off) in enumerate(lst):
            end = base + lst[i + 1][1] if i + 1 < n else len(data)
            db.tables.append(Table.parse(data, base + off, name, end))
        return db

    @classmethod
    def load(cls, path, meta=None):
        with open(path, "rb") as f:
            db = cls.parse(f.read())
        meta = meta or Meta.find(path, [t.name for t in db.tables])
        if meta:
            db.apply_meta(Meta(meta))
        return db

    def apply_meta(self, meta):
        self.meta = meta
        for t in self.tables:
            t.apply_meta(meta)

    def table(self, key):
        for t in self.tables:
            if t.name == key:
                return t
        k = key.lower()
        for t in self.tables:
            if t.name.lower() == k or (t.long and t.long.lower() == k):
                return t
        raise KeyError("no table %s (tables: %s)" % (key, ", ".join(t.label for t in self.tables)))

    def build(self):
        blobs = [t.build() for t in self.tables]
        lst = b""
        off = 0
        for t, b in zip(self.tables, blobs):
            lst += t.name.encode("latin-1") + struct.pack(">I", off)
            off += len(b)
        size = 0x1C + len(lst) + off
        head = MAGIC + struct.pack(">IIII", self.word04, size, self.word0c, len(self.tables))
        return (head + struct.pack(">I", crc32(head)) + lst + struct.pack(">I", crc32(lst))
                + b"".join(blobs))

    def save(self, path):
        data = self.build()
        tmp = path + ".tmp"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
        return len(data)


# ---------------------------------------------------------------- commands

def show(v):
    if isinstance(v, float):
        # The shortest text that gives the same 32-bit float.
        exact = struct.pack(">f", v)
        for digits in range(6, 10):
            s = "%.*g" % (digits, v)
            if struct.pack(">f", float(s)) == exact:
                return s
        return repr(v)
    return str(v)


def cmd_dump(args):
    db = Database.load(args.file, args.meta)
    tables = [db.table(args.table)] if args.table else db.tables
    print("%s: %d tables%s" % (args.file, len(db.tables),
                               ", names from %s" % os.path.relpath(db.meta.path) if db.meta.path else ""))
    for t in tables:
        extra = ""
        if t.tree:
            extra = ", Huffman tree of %d characters" % len(t.tree.symbols())
        print("\ntable %s%s: %d records (%d valid), %d bytes each%s" % (
            t.name, " " + t.long if t.long else "", t.nrecords, t.nvalid, t.record_size, extra))
        for f in sorted(t.fields, key=lambda f: f.bit):
            print("    " + f.describe())
        if args.records or args.table:
            fields = sorted(t.fields, key=lambda f: f.bit)
            n = t.nrecords if args.limit is None else min(args.limit, t.nrecords)
            for r in range(n):
                print("  %d: %s" % (r, "  ".join("%s=%s" % (f.label, show(t.get(r, f))) for f in fields)))
            if n < t.nrecords:
                print("  ... %d more" % (t.nrecords - n))
    return 0


def cmd_check(args):
    bad = 0
    for path in args.file:
        data = open(path, "rb").read()
        try:
            db = Database.parse(data)
            out = db.build()
        except (ValueError, KeyError, IndexError, struct.error) as ex:
            print("FAIL %s: %s" % (path, ex))
            bad += 1
            continue
        nstr = sum(len(t.strings) for t in db.tables)
        for t in db.tables:
            if t.is_strings:
                wrong, moved, same = t.string_problems()
                says = (["%d hashid%s not the stringid's hash" % (len(wrong), "s are" if len(wrong) > 1 else " is")]
                        if wrong else []) + (
                    ["%d record%s out of hashid order" % (moved, "s" if moved > 1 else "")] if moved else [])
                if says:
                    print("note %s: table %s: %s (the game finds a string by the hash of its "
                          "stringid, in any order; `tdb.py sort` sets both as the 360 game's file "
                          "has them)" % (path, t.name, ", ".join(says)))
                for g in same:
                    print("note %s: table %s: %s hash alike; the game finds only one of them" % (
                        path, t.name, " and ".join(repr(t.get(r, t.field(F_STRINGID))) for r in g)))
        if out == data:
            print("ok   %s: %d tables, %d records, %d compressed strings" % (
                path, len(db.tables), sum(t.nrecords for t in db.tables), nstr))
            continue
        first = next((i for i in range(min(len(out), len(data))) if out[i] != data[i]), None)
        notes = "".join("; table %s: %s" % (t.name, t.note) for t in db.tables if t.note)
        print("FAIL %s: rebuilt %d bytes, original %d, first difference at %s%s" % (
            path, len(out), len(data), "%#x" % first if first is not None else "the end", notes))
        bad += 1
    return 1 if bad else 0


def cmd_find(args):
    db = Database.load(args.file, args.meta)
    needle = args.text.lower()
    hits = 0
    for t in db.tables:
        texts = [f for f in t.fields if f.type in COMPRESSED or f.type == T_TEXT]
        for r in range(t.nrecords):
            if any(needle in t.get(r, f).lower() for f in texts):
                print("%s %d: %s" % (t.label, r, "  ".join(
                    "%s=%s" % (f.label, show(t.get(r, f))) for f in sorted(t.fields, key=lambda f: f.bit))))
                hits += 1
    return 0 if hits else 1


def cmd_get(args):
    db = Database.load(args.file, args.meta)
    t = db.table(args.table)
    r = t.find_row(args.row)
    fields = [t.field(k) for k in args.fields] if args.fields else sorted(t.fields, key=lambda f: f.bit)
    for f in fields:
        print("%s = %s" % (f.label, show(t.get(r, f))))
    return 0


def set_fields(t, r, values, ignore_range=False):
    t.ignore_range = ignore_range
    for a in values:
        if "=" not in a:
            raise SystemExit("%s: expected FIELD=VALUE" % a)
        k, v = a.split("=", 1)
        f = t.field(k)
        if t.is_strings and f.name == F_HASHID:
            raise ValueError("%s: hashid is the hash of stringid and follows it; set stringid" % t.label)
        old = t.get(r, f)
        t.set(r, f, v)
        print("%s %d %s: %s -> %s" % (t.label, r, f.label, show(old), show(t.get(r, f))))


def fix_string_table(t, follow=None):
    """For the string table: hashids from stringids and records in hashid order (see
    Table.fix_strings), saying what changed. Returns record `follow`'s new number."""
    if not t.is_strings:
        return follow
    rec = None
    if follow is not None:
        t.records[follow] = rec = bytearray(t.records[follow])   # a new object to find it by
    fixed, moved = t.fix_strings()
    if fixed:
        print("%s: %d hashid%s set from %s stringid" % (t.label, fixed, "s" if fixed > 1 else "",
                                                       "their" if fixed > 1 else "its"))
    if moved:
        print("%s: %d record%s moved into hashid order" % (t.label, moved, "s" if moved > 1 else ""))
    if follow is not None:
        follow = next(r for r, x in enumerate(t.records) if x is rec)
    return follow


def save(db, t, args):
    if args.new_tree:
        t.dirty_tree = t.tree is not None
    rebuilt = t.dirty_tree
    out = args.output or args.file
    db.save(out)
    if rebuilt:
        print("new Huffman tree for %s" % t.label)
    print("wrote %s" % out)


def cmd_set(args):
    db = Database.load(args.file, args.meta)
    t = db.table(args.table)
    r = t.find_row(args.row)
    set_fields(t, r, args.values, args.ignore_range)
    r2 = fix_string_table(t, r)
    if r2 != r:
        print("%s: record %d is now record %d" % (t.label, r, r2))
    save(db, t, args)
    return 0


def cmd_add(args):
    db = Database.load(args.file, args.meta)
    t = db.table(args.table)
    if t.is_strings and args.at is not None:
        raise ValueError("%s: a new string goes where its hashid puts it; leave out --at" % t.label)
    copy = t.find_row(args.copy) if args.copy else None
    r = t.insert(args.at, copy)
    print("%s: record %d added%s" % (t.label, r, " (a copy of record %d)" % copy if copy is not None else ""))
    set_fields(t, r, args.values, args.ignore_range)
    if t.is_strings:
        sid = t.get(r, t.field(F_STRINGID))
        if not sid:
            raise ValueError("%s: give the new string a stringid=" % t.label)
        r = fix_string_table(t, r)
        print("%s: %s is record %d, hashid %s" % (t.label, sid, r, show(t.get(r, t.field(F_HASHID)))))
    save(db, t, args)
    return 0


def cmd_export(args):
    db = Database.load(args.file, args.meta)
    t = db.table(args.table)
    fields = sorted(t.fields, key=lambda f: f.bit)
    f = open(args.output, "w", encoding="utf-8", newline="") if args.output else sys.stdout
    try:
        w = csv.writer(f)
        w.writerow(["record"] + [x.label for x in fields])
        for r in range(t.nrecords):
            w.writerow([r] + [show(t.get(r, x)) for x in fields])
    finally:
        if args.output:
            f.close()
    return 0


def cmd_import(args):
    db = Database.load(args.file, args.meta)
    t = db.table(args.table)
    t.ignore_range = args.ignore_range
    changed = added = 0
    with open(args.csv, encoding="utf-8-sig", newline="") as f:
        rows = csv.reader(f)
        head = next(rows)
        if not head or head[0] != "record":
            raise SystemExit("%s: the first column must be `record`, as `export` writes it" % args.csv)
        fields = [t.field(k) for k in head[1:]]
        # The string table: rows are matched by stringid (the record column is ignored), a row
        # with a new stringid adds a string, and hashids follow from the stringids.
        by_hash = sid_col = None
        if t.is_strings:
            fid = t.field(F_STRINGID)
            if fid not in fields:
                raise SystemExit("%s: the string table's CSV needs its stringid column" % args.csv)
            sid_col = 1 + fields.index(fid)
            # New strings go at the end until the table is sorted, so numbers stay put.
            by_hash = {string_hash(t.get(r, fid)): r for r in range(t.nrecords)}
        for line in rows:
            if not line:
                continue
            if by_hash is not None:
                h = string_hash(line[sid_col])
                r = by_hash.get(h)
                if r is None:
                    r = by_hash[h] = t.insert()
                    added += 1
            else:
                r = int(line[0])
                if not 0 <= r < t.nrecords:
                    raise SystemExit("record %d: table %s has records 0 to %d (adding records isn't "
                                     "supported, except strings in the string table)"
                                     % (r, t.label, t.nrecords - 1))
            for f, v in zip(fields, line[1:]):
                if by_hash is not None and f.name == F_HASHID:
                    continue
                if show(t.get(r, f)) != v:
                    t.set(r, f, v)
                    changed += 1
    print("%d fields changed%s" % (changed, ", %d strings added" % added if added else ""))
    fix_string_table(t)
    save(db, t, args)
    return 0


LABEL_FIELDS = (("FirstName", "LastName"), ("City", "Name"), ("Name",), ("ConfigName",), ("ManifestName",))


def record_label(t, r):
    """A few words naming a record: a player's name, a team's, else its first text."""
    names = {f.label for f in t.fields}
    for group in LABEL_FIELDS:
        if all(g in names for g in group):
            text = " ".join(str(t.get(r, t.field(g))).strip() for g in group).strip()
            if text:
                return text
    for f in sorted(t.fields, key=lambda f: f.bit):
        if f.type in COMPRESSED or f.type == T_TEXT:
            v = t.get(r, f).strip()
            if v:
                return v
    return ""


def diff_databases(da, db, tables=None):
    """(table label, kind, line) for each record or string that differs, db against da; kind is
    "changed", "added" or "removed". Records are compared by number, the string table's by
    stringid (adding a string moves the records after it)."""
    for tb in db.tables:
        if tables and tb.label.lower() not in tables and tb.name.lower() not in tables:
            continue
        try:
            ta = da.table(tb.name)
        except KeyError:
            yield tb.label, "added", "table %s: only in the second" % tb.label
            continue
        common = [(fa, fb) for fb in tb.fields for fa in ta.fields if fa.name == fb.name]
        if tb.is_strings and ta.is_strings:
            ia, ib = ta.field(F_STRINGID), tb.field(F_STRINGID)
            sa, sb = ta.field(F_SOURCETEXT), tb.field(F_SOURCETEXT)
            old = {ta.get(r, ia).lower(): (ta.get(r, ia), ta.get(r, sa)) for r in range(ta.nrecords)}
            new = {tb.get(r, ib).lower(): (tb.get(r, ib), tb.get(r, sb)) for r in range(tb.nrecords)}
            for k, (sid, text) in new.items():
                if k not in old:
                    yield tb.label, "added", "%s: added, %r" % (sid, text)
                elif old[k][1] != text:
                    yield tb.label, "changed", "%s: %r -> %r" % (sid, old[k][1], text)
            for k, (sid, _text) in old.items():
                if k not in new:
                    yield tb.label, "removed", "%s: removed" % sid
            continue
        for r in range(min(ta.nrecords, tb.nrecords)):
            changes = []
            for fa, fb in common:
                x, y = ta.get(r, fa), tb.get(r, fb)
                if show(x) != show(y):
                    changes.append("%s %s -> %s" % (fb.label, show(x), show(y)))
            if changes:
                label = record_label(tb, r) or record_label(ta, r)
                yield tb.label, "changed", "%s %d%s: %s" % (tb.label, r, " (%s)" % label if label else "",
                                                 "; ".join(changes))
        for r in range(ta.nrecords, tb.nrecords):
            label = record_label(tb, r)
            yield tb.label, "added", "%s %d%s: added" % (tb.label, r, " (%s)" % label if label else "")
        for r in range(tb.nrecords, ta.nrecords):
            yield tb.label, "removed", "%s %d: removed" % (tb.label, r)


def cmd_diff(args):
    da = Database.load(args.file, args.meta)
    db = Database.load(args.other, args.meta)
    want = {t.lower() for t in args.tables} if args.tables else None
    n = 0
    for _t, _kind, line in diff_databases(da, db, want):
        print(line)
        n += 1
    sys.stdout.flush()
    print("(%d difference%s)" % (n, "" if n == 1 else "s"), file=sys.stderr)
    return 0


def cmd_sort(args):
    db = Database.load(args.file, args.meta)
    t = db.table(STRINGS_TABLE)
    fixed, moved = t.fix_strings()
    if not fixed and not moved:
        print("%s: every hashid is its stringid's hash, records in hashid order; nothing to do" % t.label)
        return 0
    print("%s: %d hashids set from their stringid, %d records moved into hashid order" % (
        t.label, fixed, moved))
    save(db, t, args)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("--meta", help="the database's meta XML (default: found next to the file or in game/extracted)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("dump", help="list tables and fields (and records)")
    p.add_argument("file")
    p.add_argument("--table", help="only this table, with its records")
    p.add_argument("--records", action="store_true", help="print every table's records")
    p.add_argument("--limit", type=int, help="at most this many records per table")
    p.set_defaults(func=cmd_dump)
    p = sub.add_parser("check", help="decode and rebuild each file, compare byte for byte")
    p.add_argument("file", nargs="+")
    p.set_defaults(func=cmd_check)
    p = sub.add_parser("find", help="records whose text contains TEXT (any case)")
    p.add_argument("file")
    p.add_argument("text")
    p.set_defaults(func=cmd_find)
    p = sub.add_parser("get", help="a record's fields")
    p.add_argument("file")
    p.add_argument("table")
    p.add_argument("row", help="record number, or FIELD=VALUE")
    p.add_argument("fields", nargs="*")
    p.set_defaults(func=cmd_get)
    p = sub.add_parser("set", help="change fields of a record")
    p.add_argument("file")
    p.add_argument("table")
    p.add_argument("row", help="record number, or FIELD=VALUE")
    p.add_argument("values", nargs="+", metavar="FIELD=VALUE")
    p.add_argument("-o", "--output", help="write here (default: FILE itself)")
    p.add_argument("--new-tree", action="store_true", help="build a new Huffman tree even if the old one will do")
    p.add_argument("--ignore-range", action="store_true",
                   help="allow integers outside the meta XML's range (still within the field's bits)")
    p.set_defaults(func=cmd_set)
    p = sub.add_parser("add", help="add a record")
    p.add_argument("file")
    p.add_argument("table")
    p.add_argument("values", nargs="*", metavar="FIELD=VALUE")
    p.add_argument("--copy", metavar="ROW", help="start from a copy of this record (number or FIELD=VALUE)")
    p.add_argument("--at", type=int, help="record number for it (default: the end)")
    p.add_argument("-o", "--output", help="write here (default: FILE itself)")
    p.add_argument("--new-tree", action="store_true", help="build a new Huffman tree even if the old one will do")
    p.add_argument("--ignore-range", action="store_true",
                   help="allow integers outside the meta XML's range (still within the field's bits)")
    p.set_defaults(func=cmd_add)
    p = sub.add_parser("export", help="a table as CSV")
    p.add_argument("file")
    p.add_argument("table")
    p.add_argument("-o", "--output", help="CSV file (default: print)")
    p.set_defaults(func=cmd_export)
    p = sub.add_parser("import", help="apply a CSV from export (changed cells only)")
    p.add_argument("file")
    p.add_argument("table")
    p.add_argument("csv")
    p.add_argument("-o", "--output", help="write here (default: FILE itself)")
    p.add_argument("--new-tree", action="store_true", help="build a new Huffman tree even if the old one will do")
    p.add_argument("--ignore-range", action="store_true",
                   help="allow integers outside the meta XML's range (still within the field's bits)")
    p.set_defaults(func=cmd_import)
    p = sub.add_parser("diff", help="the records and strings that differ between two files")
    p.add_argument("file")
    p.add_argument("other")
    p.add_argument("tables", nargs="*", metavar="TABLE", help="only these tables")
    p.set_defaults(func=cmd_diff)
    p = sub.add_parser("sort", help="the string table: hashids from stringids, records in hashid order")
    p.add_argument("file")
    p.add_argument("-o", "--output", help="write here (default: FILE itself)")
    p.set_defaults(func=cmd_sort, new_tree=False)
    args = ap.parse_args(argv)
    try:
        return args.func(args)
    except (KeyError, ValueError) as ex:
        sys.stdout.flush()
        msg = ex.args[0] if isinstance(ex, KeyError) and ex.args else ex
        print("error: %s" % msg, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
