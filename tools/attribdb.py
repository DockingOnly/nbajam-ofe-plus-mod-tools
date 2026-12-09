#!/usr/bin/env python3
"""Read, check and edit the game's attribute database (data/xenon/bigs/attribdb_big.ast).

The archive holds two entries, ATTRIBDB_VLT and ATTRIBDB_BIN, each compressed with EA's RefPack
(tools/refpack.py). Together they are an EA AttribSys "vault", the format of Need for Speed: Most
Wanted and Carbon, here big-endian with 32-bit keys. It describes what the game's models and
screens are built from: each player's body, head, jersey cut, shoes and uniform textures
(ge_gen3player and the texture packs it points to), materials, arenas, the HUD, lighting and
camera effects. The PS3 game's file is the same, byte for byte.

The vault is classes (ge_gen3player), each with fields (Body, Shoes) and collections, one per
thing (ge_gen3player's kobe_bryant). Names are stored as 32-bit hashes: Bob Jenkins' lookup2 of
the name, starting from 0xABCDEF00 (vlt_hash), with case. The vault keeps its class names but not
its field or collection names. This tool knows the field names found so far, and finds collection
names in the game's own files: the vault's strings, bounce.db (a player's AttribKey is his
ge_gen3player collection) and the archives' entry names. Others show as hex (0x1234abcd), and
that's how they're given. A name the tool doesn't know still works: `hash TEXT` shows its hash.

    python tools/attribdb.py classes FILE
    python tools/attribdb.py fields FILE CLASS
    python tools/attribdb.py list FILE CLASS [TEXT]          collections (those that mention TEXT)
    python tools/attribdb.py get FILE CLASS COLLECTION [FIELD...] [--follow N]
    python tools/attribdb.py set FILE CLASS COLLECTION FIELD=VALUE... [-o OUT]
    python tools/attribdb.py export FILE CLASS [-o CSV]
    python tools/attribdb.py import FILE CLASS CSV [-o OUT]
    python tools/attribdb.py diff FILE OTHER [CLASS...]     the values that differ (a mod's changes)
    python tools/attribdb.py check FILE...                  decode everything, rebuild, compare
    python tools/attribdb.py hash TEXT...

FILE is an attribdb_big.ast. `set` and `import` write OUT, or FILE itself when -o is left out.
--follow N shows the collections that RefSpec values point to, N levels deep:

    python tools/attribdb.py get game/extracted/data/xenon/bigs/attribdb_big.ast ge_gen3player kobe_bryant --follow 3

Values: numbers as usual (0x for hex); Bool 0 or 1; vectors and colours as "x, y, z"; keys
(Key, ClassKey, ...) as a name or 0x hex; Text as itself; RefSpec as CLASS/COLLECTION, or just
COLLECTION to keep the class it has, or "none"; arrays as "[a; b; c]" (no longer than the room
the array has); any other type as hex bytes. `set` changes a field a collection has: every field
in the class's layout, and the others it sets itself (`get` marks those it takes from its parent).

Layout (all big-endian). attribdb.vlt (ATTRIBDB_VLT) is chunks: char[4] tag, u32 size counting the
8 header bytes, padded to 16 bytes.

    Vers   two u32 version hashes
    StrN   strings (empty here)
    DepN   u32 count; u32 hash[count]; u32 offset[count]; then the names "attribdb.vlt",
           "attribdb.bin"
    DatN   the exports, where ExpN says
    ExpN   u32 count; {u32 id, u32 type, u32 size, u32 file offset}[count]. The type is the hash of
           Attrib::DatabaseLoadData (one), Attrib::ClassLoadData or Attrib::CollectionLoadData
    PtrN   {u32 offset, u16 kind, u16 file, u32 destination}: kind 2 says that the offsets after it
           are in file `file` (1 attribdb.bin, 0 attribdb.vlt); kind 3 is a pointer at offset to
           destination in attribdb.bin (file offsets); kind 0 ends the list. A pointer's own bytes
           are 0 in the file.

attribdb.bin (ATTRIBDB_BIN) is a StrE chunk of C strings, then data that pointers reach.

    DatabaseLoadData   u32 ?, u32 ?, u32 type count, pointer to the type names (C strings one
                       after another), u32 size[type count]
    ClassLoadData      u32 key, u32 ?, u32 field count, pointer to the fields, u32 static size,
                       pointer to the static data (or 0), u32 layout size, u32 ?
      field            u32 key, u32 type (hash of its type's name), u16 offset in the layout,
                       u16 size, u16 count, u8 flags (0x01 array, 0x02 in the layout, 0x10
                       static: one value for the class), u8 alignment (log2)
    CollectionLoadData u32 key, u32 class, u32 parent (0 for none), u32 entry slots, u32 ?,
                       u32 entry count, u16 type count, u16 type slots, pointer to the layout,
                       u32 type[type slots], then entries: u32 field, u32 value, u16 type index,
                       u8 flags, u8 0

A collection's layout is a struct in attribdb.bin holding the class's layout fields at their
offsets: every collection of the class has them. Its other fields are entries. An entry's value
is inline when its flags have 0x40 (the value's bytes from the start of the u32), else the u32 is
a pointer into attribdb.bin. Flags 0x02 mark an array: u16 count, u16 capacity, u16 element size,
u16 flags, then the elements from the next multiple of their alignment. A collection without an
entry for a field takes it from its parent. Text is a pointer to a C string. RefSpec is u32 class,
u32 collection, u32 0 (the game fills it in).
"""
import argparse
import csv
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import bgfa  # noqa: E402
import refpack  # noqa: E402

REPO = os.path.dirname(HERE)
# The repository keeps the extracted game in game/extracted; a release folder has it in game/.
GAME = next((g for g in (os.path.join(REPO, "game", "extracted"), os.path.join(REPO, "game"))
             if os.path.isdir(os.path.join(g, "data", "xenon"))), os.path.join(REPO, "game", "extracted"))
VLT_ENTRY, BIN_ENTRY = "ATTRIBDB_VLT", "ATTRIBDB_BIN"
CLASS_PREFIX = "Attrib::Gen::ClassRefSpec_"

M32 = 0xFFFFFFFF


# ---------------------------------------------------------------- hash

def _mix(a, b, c):
    a = (a - b - c) & M32; a ^= c >> 13
    b = (b - c - a) & M32; b ^= (a << 8) & M32
    c = (c - a - b) & M32; c ^= b >> 13
    a = (a - b - c) & M32; a ^= c >> 12
    b = (b - c - a) & M32; b ^= (a << 16) & M32
    c = (c - a - b) & M32; c ^= b >> 5
    a = (a - b - c) & M32; a ^= c >> 3
    b = (b - c - a) & M32; b ^= (a << 10) & M32
    c = (c - a - b) & M32; c ^= b >> 15
    return a, b, c


def vlt_hash(text):
    """The vault's hash of a name: Bob Jenkins' lookup2, starting from 0xABCDEF00."""
    k = text.encode("latin1") if isinstance(text, str) else bytes(text)
    a = b = 0x9E3779B9
    c = 0xABCDEF00
    i, n = 0, len(k)
    while n - i >= 12:
        a = (a + int.from_bytes(k[i:i + 4], "little")) & M32
        b = (b + int.from_bytes(k[i + 4:i + 8], "little")) & M32
        c = (c + int.from_bytes(k[i + 8:i + 12], "little")) & M32
        a, b, c = _mix(a, b, c)
        i += 12
    c = (c + n) & M32
    r = k[i:] + bytes(11)
    a = (a + int.from_bytes(r[0:4], "little")) & M32
    b = (b + int.from_bytes(r[4:8], "little")) & M32
    c = (c + (int.from_bytes(r[8:11], "little") << 8)) & M32
    return _mix(a, b, c)[2]


T_DATABASE = vlt_hash("Attrib::DatabaseLoadData")
T_CLASS = vlt_hash("Attrib::ClassLoadData")
T_COLLECTION = vlt_hash("Attrib::CollectionLoadData")

# Field names found so far: from the game's code and data, and from guessing words (a name is
# right when its hash is a field's key). A field not here shows as hex.
FIELD_NAMES = """
ActiveIndex alphaVignetteTo Anklebreaker Array attributekey Away_Team_Score Away_Team_Wins
BackboardSmash BallScale BallShadowScale BB_Smash_A BB_Smash_H Block blur_overlay_weight Body
Challenge_Complete classkey ClearOut ColorThree Colour_Remap_Blue Colour_Remap_Green
Colour_Remap_Red colourlookup_blend Congratulations CourtBase CPU_Wins
DebugName DecalMap decalTexture DefaultBall diffuseTexture dirLight_Fresnel dirLight_Specular_Power
dof_far_blur dof_far_mult dof_near_blur dof_near_mult dof_sharp_threshold Dunk_To_Win DunkAttempt
DunkMade DunkMiss Early_Release Effect Eliminated EnvironmentId EnvironmentName exposure FileRef
firemapTexture Game_Clock_HC Geometry glow_offset Goaltend_Violation GoaltendViolation Great_Block
Great_Dunk Great_Shot Great_Shove Great_Steal Half_time Head Head_Rim HeadScale Home_Team_Score
Home_Team_Wins HUD HUD_Element Interception Intro_Background Is_Name_Curved IsNis Items Jersey key
keyattributes Labels LabelSet Last_Min_Play Late_Release lightmapTexture Material Materials matSpec
Name_Arc_Center NonSkinned NonSkinnedUnique Not_Cleared part partclasskey partindex Player1 Player2
Player3 Player4
Player_1_Wins Player_2_Wins Player_3_Wins Player_4_Wins PlayerId PlayerName Ready reflection_weight
Reflections remapMaskTexture rimBodyLightColour rimJerseyLightColour rimLightDir rimLightFresnel
rimLightMult rimLightPower Scale Score_Overlay ScoreTicker Screen_Pos Screen_Pos_Secondary
Shadow_Scale shadow_weight ShadowMesh Shoes Shotclock_Hud Shotclock_Violation ShotClockViolation
Shove specSharpEnvExponent specSharpEnvFresnel specSharpMult Spin StanBackboard StanBody Stanchion1
Stanchion2 StanGlow StanShotclock Steal Teamfireclockaway_Hud Teamfireclockhome_Hud
teamfiremapTexture Technique TexturePackCollection Three_Point Three_Point_HC Tip_Off TipOff
Tutorial_Counter User1 User1_Turbo User2 User2_Turbo User3 User3_Turbo User4 User4_Turbo
vignette_colour vignette_fadeoffbounds You_Lose You_Win
""".split()

# Collection names that only the game's code has (balls, HUD pieces, scenes).
COLLECTION_NAMES = """
american_ball blue_ball bowling_ball constants default default_ball eight_ball eye_ball fullcourt
globe_ball goaltending_violation ground_ball halfcourt halfstadium happyface_ball jersey latency
lava_ball nbajam_ball player scene shadow_male stadium team terrain venue
""".split()

INT_TYPES = {
    "EA::Reflection::Int8": "b", "EA::Reflection::Int16": "h", "EA::Reflection::Int32": "i",
    "EA::Reflection::Int64": "q", "EA::Reflection::UInt8": "B", "EA::Reflection::UInt16": "H",
    "EA::Reflection::UInt32": "I", "EA::Reflection::UInt64": "Q", "EA::Reflection::Char": "b",
    "EA::Reflection::Bool": "B",
    "EA::AttribSys::Enums::VenueModelEnum::VenueModelEnum": "i",
    "AttribSys::Enums::GenderEnum::GenderEnum": "i",
}
FLOAT_TYPES = {
    "EA::Reflection::Float", "Attrib::Types::Vector2", "Attrib::Types::Vector3",
    "Attrib::Types::Vector4", "Attrib::Types::Quaternion", "Attrib::Types::Matrix",
    "Attrib::Types::FloatColour", "EA::AttribSys::CustomTypes::Direction",
}
KEY_TYPES = {"Attrib::Key", "Attrib::AttributeKey", "Attrib::CollectionKey", "Attrib::ClassKey"}
TEXT, REFSPEC, DOUBLE = "EA::Reflection::Text", "Attrib::RefSpec", "EA::Reflection::Double"

F_ARRAY, F_LAYOUT = 0x01, 0x02          # field flags
E_ARRAY, E_INLINE = 0x02, 0x40          # entry flags


def u32(d, o):
    return struct.unpack_from(">I", d, o)[0]


def as_f32(x):
    """x rounded to a 32-bit float."""
    return struct.unpack(">f", struct.pack(">f", x))[0]


def f32(x):
    """The shortest text that reads back as the same 32-bit float."""
    if x != x or x in (float("inf"), float("-inf")):
        return repr(x)
    for p in range(1, 10):
        s = "%.*g" % (p, x)
        if as_f32(float(s)) == x:
            r = repr(float(s))
            return r[:-2] if r.endswith(".0") else r
    return repr(x)


def short_type(name):
    return name.split("::")[-1] if "<" not in name else name


def cstr(d, o):
    e = d.index(b"\0", o)
    return bytes(d[o:e]).decode("latin1")


# ---------------------------------------------------------------- the vault

class Field:
    __slots__ = ("key", "type", "offset", "size", "count", "flags", "align", "type_name")

    def __init__(self, key, type_key, offset, size, count, flags, align, type_name):
        self.key, self.type, self.offset, self.size = key, type_key, offset, size
        self.count, self.flags, self.align, self.type_name = count, flags, align, type_name

    @property
    def array(self):
        return bool(self.flags & F_ARRAY)

    @property
    def in_layout(self):
        return bool(self.flags & F_LAYOUT)


class Class:
    def __init__(self, key, name, fields, layout_size, at):
        self.key, self.name, self.fields, self.layout_size, self.at = key, name, fields, layout_size, at
        self.by_key = {f.key: f for f in fields}
        self.collections = []
        self.by_collection = {}

    def layout_fields(self):
        return sorted((f for f in self.fields if f.in_layout), key=lambda f: f.offset)


class Entry:
    __slots__ = ("field", "at", "type", "flags")

    def __init__(self, field, at, type_key, flags):
        self.field, self.at, self.type, self.flags = field, at, type_key, flags


class Collection:
    def __init__(self, key, cls, parent, layout, entries, at, size):
        self.key, self.cls, self.parent, self.layout = key, cls, parent, layout
        self.entries, self.at, self.size = entries, at, size
        self.by_field = {e.field: e for e in entries}


class Vault:
    """attribdb.vlt and attribdb.bin, decoded. Edits change values where they are: the files keep
    their layout, and new text goes at the end of attribdb.bin."""

    def __init__(self, vlt, bin_):
        self.vlt = bytearray(vlt)
        self.bin = bytearray(bin_)
        self._parse()

    # -- reading

    def _parse(self):
        v, b = self.vlt, self.bin
        self.chunks, order, o = {}, [], 0
        while o + 8 <= len(v):
            tag, size = bytes(v[o:o + 4]).decode("latin1"), u32(v, o + 4)
            if size < 8 or o + size > len(v):
                raise ValueError("attribdb.vlt: chunk %r at 0x%x has size %d" % (tag, o, size))
            self.chunks[tag] = (o, size)
            order.append(tag)
            o += size
        for tag in ("DepN", "DatN", "ExpN", "PtrN"):
            if tag not in self.chunks:
                raise ValueError("attribdb.vlt has no %s chunk (chunks: %s)" % (tag, ", ".join(order)))
        if order[-1] != "PtrN" or o != len(v):
            raise ValueError("attribdb.vlt: PtrN isn't the last chunk")
        o, _ = self.chunks["DepN"]
        deps = [u32(v, o + 12 + 4 * i) for i in range(u32(v, o + 8))]
        if deps != [vlt_hash("attribdb.vlt"), vlt_hash("attribdb.bin")]:
            raise ValueError("attribdb.vlt depends on %s, not attribdb.vlt and attribdb.bin"
                             % ", ".join("%08x" % d for d in deps))
        if bytes(b[:4]) != b"StrE":
            raise ValueError("attribdb.bin doesn't start with a StrE chunk")
        self.strings_end = u32(b, 4)

        # Pointers: kind 2 picks the file the next offsets are in, kind 3 is one pointer.
        o, size = self.chunks["PtrN"]
        self.ptrs = []
        p, end = o + 8, o + size
        while p + 12 <= end:
            ent = list(struct.unpack_from(">IHHI", v, p))
            p += 12
            self.ptrs.append(ent)
            if ent[1] == 0:
                break
        if not self.ptrs or self.ptrs[-1][1] != 0:
            raise ValueError("attribdb.vlt: the pointer list has no end")
        self._index_pointers()

        o, _ = self.chunks["ExpN"]
        n = u32(v, o + 8)
        self.exports = [struct.unpack_from(">4I", v, o + 12 + 16 * i) for i in range(n)]
        dbs = [e for e in self.exports if e[1] == T_DATABASE]
        if len(dbs) != 1:
            raise ValueError("attribdb.vlt has %d databases, not 1" % len(dbs))
        o = dbs[0][3]
        ntypes = u32(v, o + 8)
        p = self.pointer("vlt", o + 12)
        self.types = {}
        self.type_order = []
        for i in range(ntypes):
            name = cstr(b, p)
            p += len(name) + 1
            self.types[vlt_hash(name)] = (name, u32(v, o + 16 + 4 * i))
            self.type_order.append(name)
        class_names = {}
        for name in self.type_order:
            if name.startswith(CLASS_PREFIX):
                class_names[vlt_hash(name[len(CLASS_PREFIX):])] = name[len(CLASS_PREFIX):]

        self.classes = {}
        for key, typ, size, o in self.exports:
            if typ != T_CLASS:
                continue
            ckey, _, nf, _, _, _, lsize, _ = struct.unpack_from(">8I", v, o)
            p = self.pointer("vlt", o + 12)
            fields = []
            for i in range(nf):
                fk, ft, off, fsize, cnt, flags, al = struct.unpack_from(">IIHHHBB", b, p + 16 * i)
                if ft not in self.types:
                    raise ValueError("class %08x: field %08x has an unknown type %08x" % (ckey, fk, ft))
                fields.append(Field(fk, ft, off, fsize, cnt, flags, al, self.types[ft][0]))
            self.classes[ckey] = Class(ckey, class_names.get(ckey), fields, lsize, o)

        self.collections = []
        for key, typ, size, o in self.exports:
            if typ != T_COLLECTION:
                continue
            ck, cls, parent, _slots, _x, n, ntypes, tslots = struct.unpack_from(">6IHH", v, o)
            if cls not in self.classes:
                raise ValueError("collection %08x is of an unknown class %08x" % (ck, cls))
            types = [u32(v, o + 32 + 4 * i) for i in range(ntypes)]
            eo = o + 32 + 4 * tslots
            entries = []
            for i in range(n):
                fk, _val, ti, flags, _z = struct.unpack_from(">IIHBB", v, eo + 12 * i)
                if ti >= ntypes:
                    raise ValueError("collection %08x: entry %d has type %d of %d" % (ck, i, ti, ntypes))
                entries.append(Entry(fk, eo + 12 * i, types[ti], flags))
            if eo + 12 * n != o + size:
                raise ValueError("collection %08x: its entries end at 0x%x, its export at 0x%x"
                                 % (ck, eo + 12 * n, o + size))
            layout = self.pointer("vlt", o + 28) if (o + 28) in self.fix_vlt else None
            c = Collection(ck, self.classes[cls], parent, layout, entries, o, size)
            self.collections.append(c)
            c.cls.collections.append(c)
            c.cls.by_collection[ck] = c

    def _index_pointers(self):
        self.fix_vlt, self.fix_bin = {}, {}
        cur = None
        for i, (off, kind, f, _dest) in enumerate(self.ptrs):
            if kind == 2:
                cur = {0: self.fix_vlt, 1: self.fix_bin}.get(f)
                if cur is None:
                    raise ValueError("attribdb.vlt: pointers in file %d" % f)
            elif kind == 3:
                if f != 1 or cur is None:
                    raise ValueError("attribdb.vlt: a pointer into file %d" % f)
                cur[off] = i
            elif kind != 0:
                raise ValueError("attribdb.vlt: pointer kind %d" % kind)

    def pointer(self, where, off):
        """Where the pointer at off (in "vlt" or "bin") points in attribdb.bin, or None."""
        i = (self.fix_vlt if where == "vlt" else self.fix_bin).get(off)
        return None if i is None else self.ptrs[i][3]

    def type_size(self, type_key):
        return self.types[type_key][1]

    # -- values

    def slot(self, col, field):
        """Where col's own value of field is: ("bin" or "vlt", offset), or None when col has no
        value of its own (it takes its parent's)."""
        if field.in_layout:
            return ("bin", col.layout + field.offset)
        e = col.by_field.get(field.key)
        if e is None:
            return None
        if e.flags & E_INLINE:
            return ("vlt", e.at + 4)
        return ("bin", self.pointer("vlt", e.at + 4))

    def buf(self, where):
        return self.vlt if where == "vlt" else self.bin

    def array_start(self, field, p):
        return p + ((8 + (1 << field.align) - 1) & ~((1 << field.align) - 1))

    def read(self, col, field):
        """col's own value of field as Python values (a list for an array), or None."""
        s = self.slot(col, field)
        if s is None:
            return None
        where, off = s
        if off is None:                       # a pointer with no destination
            return [] if field.array else None
        if field.array:
            b = self.bin
            count, _cap, esize, _f = struct.unpack_from(">HHHH", b, off)
            start = self.array_start(field, off)
            return [self.read_one(field, "bin", start + i * esize) for i in range(count)]
        return self.read_one(field, where, off)

    def read_one(self, field, where, off):
        name = field.type_name
        d = self.buf(where)
        size = self.type_size(field.type)
        if name == TEXT:
            p = self.pointer(where, off)
            return None if p is None else cstr(self.bin, p)
        raw = bytes(d[off:off + size])
        if name == REFSPEC:
            return struct.unpack(">II", raw[:8])
        if name in INT_TYPES:
            return struct.unpack(">" + INT_TYPES[name], raw)[0]
        if name in FLOAT_TYPES and size % 4 == 0:
            return list(struct.unpack(">%df" % (size // 4), raw))
        if name == DOUBLE:
            return struct.unpack(">d", raw)[0]
        if name in KEY_TYPES and size == 4:
            return u32(raw, 0)
        return raw

    def capacity(self, col, field):
        s = self.slot(col, field)
        if s is None or s[1] is None:
            return 0
        return struct.unpack_from(">HHHH", self.bin, s[1])[1]

    def write(self, col, field, value):
        """Set col's own value of field (as read() gives it). Raises ValueError when col has no
        value of its own to change or an array is longer than its room."""
        s = self.slot(col, field)
        if s is None:
            raise ValueError("%s takes %s from its parent; only fields a collection has can be set"
                             % (col_label(self, col), field_label(field)))
        where, off = s
        if off is None:
            raise ValueError("%s's %s points nowhere" % (col_label(self, col), field_label(field)))
        if field.array:
            b = self.bin
            count, cap, esize, flags = struct.unpack_from(">HHHH", b, off)
            if len(value) > cap:
                raise ValueError("%s's %s has room for %d values, not %d"
                                 % (col_label(self, col), field_label(field), cap, len(value)))
            start = self.array_start(field, off)
            for i, x in enumerate(value):
                self.write_one(field, "bin", start + i * esize, x)
            struct.pack_into(">H", b, off, len(value))
            return
        self.write_one(field, where, off, value)

    def write_one(self, field, where, off, value):
        name = field.type_name
        if name == TEXT:
            self.set_pointer(where, off, self.text_at(value))
            return
        size = self.type_size(field.type)
        if name == REFSPEC:
            raw = struct.pack(">II", *value) + bytes(size - 8)
        elif name in INT_TYPES:
            raw = struct.pack(">" + INT_TYPES[name], value)
        elif name in FLOAT_TYPES and size % 4 == 0:
            raw = struct.pack(">%df" % (size // 4), *value)
        elif name == DOUBLE:
            raw = struct.pack(">d", value)
        elif name in KEY_TYPES and size == 4:
            raw = struct.pack(">I", value)
        else:
            raw = bytes(value)
        if len(raw) != size:
            raise ValueError("%s needs %d bytes, not %d" % (field_label(field), size, len(raw)))
        self.buf(where)[off:off + size] = raw

    def text_at(self, text):
        """attribdb.bin's offset of a C string with this text, added at the end when it isn't
        there yet."""
        data = text.encode("latin1") + b"\0"
        b = self.bin
        o = b.find(b"\0" + data, 8, self.strings_end)
        if o >= 0:
            return o + 1
        if b[8:8 + len(data)] == data:
            return 8
        o = b.find(b"\0" + data, self.strings_end)
        if o >= 0:
            return o + 1
        at = len(b)
        b += data
        return at

    def set_pointer(self, where, off, dest):
        fix = self.fix_vlt if where == "vlt" else self.fix_bin
        i = fix.get(off)
        if i is not None:
            self.ptrs[i][3] = dest
            return
        # A new pointer goes at the end of its file's part of the list.
        f = 0 if where == "vlt" else 1
        start = next((n for n, p in enumerate(self.ptrs) if p[1] == 2 and p[2] == f), None)
        if start is None:
            raise ValueError("attribdb.vlt has no pointers in %s to add one to" % where)
        n = start + 1
        while self.ptrs[n][1] == 3:
            n += 1
        self.ptrs.insert(n, [off, 3, 1, dest])
        self.buf(where)[off:off + 4] = bytes(4)
        self._index_pointers()

    # -- writing

    def build(self):
        """(attribdb.vlt, attribdb.bin) as bytes."""
        o, _ = self.chunks["PtrN"]
        body = b"".join(struct.pack(">IHHI", *p) for p in self.ptrs)
        pad = (-(8 + len(body))) % 16
        vlt = bytes(self.vlt[:o]) + b"PtrN" + struct.pack(">I", 8 + len(body) + pad) + body + bytes(pad)
        return vlt, bytes(self.bin) + bytes((-len(self.bin)) % 4)


# ---------------------------------------------------------------- names

def roots_for(path):
    """The game folders whose files name things: the one the archive is in (a mod or the game)
    and the extracted game (game/extracted, or game/ in a release folder)."""
    roots = []
    parts = os.path.abspath(path).replace("\\", "/").split("/")
    if len(parts) > 4 and [p.lower() for p in parts[-4:-1]] == ["data", "xenon", "bigs"]:
        roots.append("/".join(parts[:-4]))
    if os.path.isdir(GAME):
        roots.append(GAME)
    out = []
    for r in roots:
        if os.path.normcase(os.path.abspath(r)) not in [os.path.normcase(os.path.abspath(x)) for x in out]:
            out.append(r)
    return out


def bounce_strings(path):
    """Every text value in a bounce.db."""
    try:
        import tdb
        db = tdb.Database.load(path)
    except Exception:  # a database tdb.py can't read only means fewer names
        return []
    out = []
    for t in db.tables:
        for f in t.fields:
            if f.type not in (tdb.T_TEXT, tdb.T_VARCHAR, tdb.T_LONGVARCHAR):
                continue
            for r in range(t.nrecords):
                try:
                    x = t.get(r, f)
                except Exception:
                    continue
                if isinstance(x, str) and x:
                    out.append(x)
    return out


def entry_names(root):
    """The names of every entry of every archive under root's data/xenon."""
    out = []
    base = os.path.join(root, "data", "xenon")
    for dp, _dn, fn in os.walk(base):
        for f in fn:
            if not f.lower().endswith(".ast"):
                continue
            out.append(os.path.splitext(f)[0])
            try:
                a = bgfa.Archive.load(os.path.join(dp, f))
            except Exception:
                continue
            out.extend(e.name for e in a.entries if e.name)
    return out


class Names:
    """Names for keys: the known field names, the vault's class names, and collection names
    found in the game's files."""

    def __init__(self, vault, path=None, extra=()):
        self.fields = {vlt_hash(n): n for n in FIELD_NAMES}
        self.classes = {k: c.name for k, c in vault.classes.items() if c.name}
        keys = {c.key for c in vault.collections}
        self.collections = {}

        def offer(strings):
            for s in strings:
                for t in (s, s.lower()):
                    k = vlt_hash(t)
                    if k in keys and k not in self.collections:
                        self.collections[k] = t

        offer(extra)
        offer(COLLECTION_NAMES)
        # Names the game's code builds from a team number and a kit or font number: a team's
        # jersey lettering (render_font_placement, sub_82260088) and kit colours
        # (render_recolouring, sub_82260108).
        offer("%s_%d_%d" % (p, t, n) for p in ("font", "team_remap")
              for t in range(101) for n in range(16))
        roots = roots_for(path) if path else []
        for r in roots:
            db = os.path.join(r, "data", "xenon", "database", "bounce.db")
            if os.path.isfile(db):
                offer(sorted(bounce_strings(db)))
        vs = set()
        b = vault.bin
        o = 8
        while o < len(b):
            e = b.find(b"\0", o)
            if e < 0:
                break
            if e > o:
                s = bytes(b[o:e]).decode("latin1")
                vs.add(s)
                if "." in s:
                    vs.add(s.rsplit(".", 1)[0])
            o = e + 1
        offer(sorted(vs))
        offer(sorted(n.lower() for n in FIELD_NAMES))
        for r in roots:
            offer(sorted(set(entry_names(r))))

    def field(self, key):
        return self.fields.get(key, "0x%08x" % key)

    def cls(self, key):
        return self.classes.get(key, "0x%08x" % key)

    def collection(self, key):
        return self.collections.get(key, "0x%08x" % key)


NAMES = None          # the Names of the vault being worked on, for messages


def field_label(field):
    return NAMES.field(field.key) if NAMES else "0x%08x" % field.key


def col_label(vault, col):
    if NAMES:
        return "%s/%s" % (NAMES.cls(col.cls.key), NAMES.collection(col.key))
    return "%08x/%08x" % (col.cls.key, col.key)


# ---------------------------------------------------------------- text <-> values

def key_of(text):
    """A key from a name or 0x hex."""
    t = text.strip()
    if t.lower().startswith("0x"):
        return int(t, 16)
    return vlt_hash(t)


def show_value(vault, names, field, value):
    if value is None:
        return ""
    if field.array:
        return "[" + "; ".join(show_one(vault, names, field, x) for x in value) + "]"
    return show_one(vault, names, field, value)


def show_one(vault, names, field, x):
    name = field.type_name
    if x is None:
        return ""
    if name == TEXT:
        return x
    if name == REFSPEC:
        cls, col = x
        if col == 0:
            return "none"
        return "%s/%s" % (names.cls(cls), names.collection(col))
    if name in INT_TYPES:
        return str(x)
    if name in FLOAT_TYPES and isinstance(x, list):
        return ", ".join(f32(v) for v in x)
    if name == DOUBLE:
        return repr(x)
    if name in KEY_TYPES and isinstance(x, int):
        if x == 0:
            return "0"
        for table in (names.collections, names.fields, names.classes):
            if x in table:
                return table[x]
        return "0x%08x" % x
    return bytes(x).hex()


def parse_value(vault, field, text, current):
    """A value for field from text, as read() gives it; current is the value it has (for a
    RefSpec's class)."""
    if field.array:
        t = text.strip()
        if t.startswith("[") and t.endswith("]"):
            t = t[1:-1]
        parts = [] if not t.strip() else t.split(";")
        cur = current or []
        return [parse_one(vault, field, p.strip(), cur[i] if i < len(cur) else None) for i, p in enumerate(parts)]
    return parse_one(vault, field, text, current)


def parse_one(vault, field, text, current):
    name = field.type_name
    size = vault.type_size(field.type)
    label = field_label(field)
    t = text.strip()
    if name == TEXT:
        return text
    if name == REFSPEC:
        cls_key = current[0] if current else 0
        if t.lower() in ("none", "0", "") or (t.lower().startswith("0x") and int(t, 16) == 0):
            return (cls_key, 0)
        if "/" in t:
            cname, cname2 = t.split("/", 1)
            cls_key = find_class(vault, cname).key
            t = cname2
        if not cls_key:
            raise ValueError("%s: give the class too (CLASS/COLLECTION)" % label)
        col_key = key_of(t)
        cls = vault.classes.get(cls_key)
        if cls is None or col_key not in cls.by_collection:
            raise ValueError("%s: %s has no collection %s" % (
                label, NAMES.cls(cls_key) if NAMES else "%08x" % cls_key, t))
        return (cls_key, col_key)
    if name in INT_TYPES:
        if name == "EA::Reflection::Bool" and t.lower() in ("true", "yes", "false", "no"):
            return 1 if t.lower() in ("true", "yes") else 0
        try:
            x = int(t, 0)
        except ValueError:
            raise ValueError("%s: %r isn't a whole number" % (label, text))
        fmt = INT_TYPES[name]
        try:
            struct.pack(">" + fmt, x)
        except struct.error:
            raise ValueError("%s: %d doesn't fit a %s" % (label, x, short_type(name)))
        return x
    if name in FLOAT_TYPES and size % 4 == 0:
        parts = [p for p in t.replace(";", ",").split(",") if p.strip()]
        if len(parts) != size // 4:
            raise ValueError("%s needs %d numbers, not %d" % (label, size // 4, len(parts)))
        try:
            return [as_f32(float(p)) for p in parts]
        except ValueError:
            raise ValueError("%s: %r isn't numbers" % (label, text))
        except OverflowError:
            raise ValueError("%s: %r is too big for a 32-bit float" % (label, text))
    if name == DOUBLE:
        return float(t)
    if name in KEY_TYPES and size == 4:
        return 0 if t in ("", "0") else key_of(t)
    try:
        raw = bytes.fromhex(t.replace(" ", ""))
    except ValueError:
        raise ValueError("%s: give %d bytes in hex" % (label, size))
    if len(raw) != size:
        raise ValueError("%s: give %d bytes in hex, not %d" % (label, size, len(raw)))
    return raw


# ---------------------------------------------------------------- finding things

def find_class(vault, text):
    t = text.strip()
    k = key_of(t)
    if k in vault.classes:
        return vault.classes[k]
    like = sorted(c.name for c in vault.classes.values() if c.name and t.lower() in c.name.lower())
    raise ValueError("no class %s%s" % (t, (" (did you mean %s?)" % ", ".join(like[:8])) if like else
                                         " (`classes` lists them)"))


def find_collection(vault, cls, text):
    k = key_of(text)
    c = cls.by_collection.get(k)
    if c is None and not text.strip().lower().startswith("0x"):
        c = cls.by_collection.get(vlt_hash(text.strip().lower()))
    if c is None:
        raise ValueError("%s has no collection %s (`list` shows them)" % (cls.name, text))
    return c


def find_field(cls, text):
    t = text.strip()
    k = key_of(t)
    if k in cls.by_key:
        return cls.by_key[k]
    for f in cls.fields:
        if NAMES and NAMES.field(f.key).lower() == t.lower():
            return f
    raise ValueError("%s has no field %s (fields: %s)" % (
        cls.name, t, ", ".join(NAMES.field(f.key) for f in export_fields(cls))))


def parent_of(vault, col):
    if not col.parent:
        return None
    return col.cls.by_collection.get(col.parent)


def value_of(vault, col, field):
    """(value, the collection it comes from): col's own, else its parent's, and so on."""
    seen = set()
    c = col
    while c is not None and c.key not in seen:
        seen.add(c.key)
        v = vault.read(c, field)
        if v is not None or vault.slot(c, field) is not None:
            return v, c
        c = parent_of(vault, c)
    return None, None


# ---------------------------------------------------------------- loading and saving

def load(path, extra_names=()):
    global NAMES
    a = bgfa.Archive.load(path)
    ev, eb = a.find(VLT_ENTRY), a.find(BIN_ENTRY)
    if ev is None or eb is None:
        raise ValueError("%s has no %s and %s: not an attribdb_big.ast" % (path, VLT_ENTRY, BIN_ENTRY))
    vault = Vault(ev.data, eb.data)
    NAMES = Names(vault, path, extra_names)
    return a, vault, NAMES


def save(a, vault, path):
    vlt, bin_ = vault.build()
    ev, eb = a.find(VLT_ENTRY), a.find(BIN_ENTRY)
    changed = []
    for e, data in ((ev, vlt), (eb, bin_)):
        if data != e.data:
            e.set_data(data)
            changed.append(e.key)
    size = a.save(path)
    # Read it back: what was written must decode to what was meant.
    b = bgfa.Archive.load(path)
    if b.find(VLT_ENTRY).data != vlt or b.find(BIN_ENTRY).data != bin_:
        raise ValueError("%s doesn't read back as written" % path)
    return size, changed


def extra_names(args):
    if not getattr(args, "names", None):
        return ()
    with open(args.names, encoding="utf-8") as f:
        return [ln.strip() for ln in f if ln.strip() and not ln.startswith("#")]


# ---------------------------------------------------------------- commands

def cmd_classes(args):
    _a, vault, names = load(args.file, extra_names(args))
    print("%s: %d classes, %d collections" % (args.file, len(vault.classes), len(vault.collections)))
    for c in sorted(vault.classes.values(), key=lambda c: names.cls(c.key)):
        known = sum(1 for x in c.collections if x.key in names.collections)
        print("  %-52s %5d collections (%d named), %2d fields" % (
            names.cls(c.key), len(c.collections), known, len(c.fields)))


def cmd_fields(args):
    _a, vault, names = load(args.file, extra_names(args))
    cls = find_class(vault, args.cls)
    print("%s: %d fields, %d collections" % (names.cls(cls.key), len(cls.fields), len(cls.collections)))
    for f in cls.layout_fields() + sorted((f for f in cls.fields if not f.in_layout),
                                          key=lambda f: names.field(f.key).lower()):
        own = sum(1 for c in cls.collections if f.key in c.by_field)
        where = "layout +%d" % f.offset if f.in_layout else "set by %d" % own
        print("  %-28s %-18s %s%s" % (names.field(f.key), short_type(f.type_name),
                                      "array, " if f.array else "", where))


PREFERRED_HINTS = ("Head", "Body", "Jersey", "FileRef", "Material", "Geometry")


def hint(vault, names, col):
    """For a collection without a name: the most telling named thing it holds."""
    found = []
    for f in col.cls.layout_fields() + [col.cls.by_key[e.field] for e in col.entries]:
        if f.array or f.type_name not in (REFSPEC, TEXT):
            continue
        v = vault.read(col, f)
        if f.type_name == REFSPEC and v and v[1] in names.collections:
            found.append((names.field(f.key), names.collection(v[1])))
        elif f.type_name == TEXT and v:
            found.append((names.field(f.key), v))
    if not found:
        return ""
    found.sort(key=lambda x: PREFERRED_HINTS.index(x[0]) if x[0] in PREFERRED_HINTS else len(PREFERRED_HINTS))
    return "%s=%s" % found[0]


def referrers(vault):
    """(class, collection) -> [(collection, field)] whose RefSpec values point to it."""
    refs = {}
    for c in vault.collections:
        for f in c.cls.fields:
            if f.type_name != REFSPEC or vault.slot(c, f) is None:
                continue
            v = vault.read(c, f)
            for x in (v if f.array else [v]) if v is not None else []:
                if x[1]:
                    refs.setdefault((x[0], x[1]), []).append((c, f))
    return refs


def used_by(names, refs, col, depth=3):
    """A path from a named collection to col (kobe_bryant.TexturePackCollection.Items), and how
    many collections point to col."""
    frontier = [(col, "")]
    seen = {(col.cls.key, col.key)}
    for _ in range(depth):
        nxt = []
        for c, path in frontier:
            for r, f in refs.get((c.cls.key, c.key), []):
                p = names.field(f.key) + ("." + path if path else "")
                if r.key in names.collections:
                    return "%s.%s" % (names.collection(r.key), p), len(refs.get((col.cls.key, col.key), []))
                k = (r.cls.key, r.key)
                if k not in seen:
                    seen.add(k)
                    nxt.append((r, p))
        frontier = nxt
    return None, 0


def cmd_list(args):
    _a, vault, names = load(args.file, extra_names(args))
    cls = find_class(vault, args.cls)
    rows = []
    refs = None
    for c in cls.collections:
        n = names.collection(c.key)
        extra = []
        if c.parent:
            extra.append("parent %s" % names.collection(c.parent))
        if c.key not in names.collections:
            h = hint(vault, names, c)
            if h:
                extra.append(h)
            if refs is None:
                refs = referrers(vault)
            path, count = used_by(names, refs, c)
            if path:
                extra.append("used by %s%s" % (path, (" and %d more" % (count - 1)) if count > 1 else ""))
        if args.text and not any(args.text.lower() in x.lower() for x in [n] + extra):
            continue
        rows.append((n.startswith("0x"), n, extra))
    for _u, n, extra in sorted(rows):
        print("%s%s" % (n, ("    # " + ", ".join(extra)) if extra else ""))
    sys.stdout.flush()
    print("(%d of %d collections)" % (len(rows), len(cls.collections)), file=sys.stderr)


def show_collection(vault, names, col, want, follow, indent, seen):
    pad = "  " * indent
    fields = col.cls.layout_fields() + [col.cls.by_key[e.field] for e in col.entries]
    if col.parent:
        p = parent_of(vault, col)
        while p is not None:
            fields += [p.cls.by_key[e.field] for e in p.entries if e.field not in {f.key for f in fields}]
            p = parent_of(vault, p)
    if want:
        fields = [find_field(col.cls, w) for w in want]
    for f in fields:
        v, src = value_of(vault, col, f)
        note = ""
        if src is not None and src is not col:
            note = "    (from %s)" % names.collection(src.key)
        print("%s%s = %s%s" % (pad, names.field(f.key), show_value(vault, names, f, v), note))
        if follow and f.type_name == REFSPEC and v is not None:
            for x in (v if f.array else [v]):
                cls = vault.classes.get(x[0])
                sub = cls.by_collection.get(x[1]) if cls else None
                if sub is not None and (sub.cls.key, sub.key) not in seen:
                    seen.add((sub.cls.key, sub.key))
                    print("%s  %s/%s" % (pad, names.cls(sub.cls.key), names.collection(sub.key)))
                    show_collection(vault, names, sub, (), follow - 1, indent + 2, seen)


def cmd_get(args):
    _a, vault, names = load(args.file, extra_names(args))
    cls = find_class(vault, args.cls)
    col = find_collection(vault, cls, args.collection)
    print("%s/%s%s" % (names.cls(cls.key), names.collection(col.key),
                       ("    (parent %s)" % names.collection(col.parent)) if col.parent else ""))
    show_collection(vault, names, col, args.fields, args.follow, 1, {(cls.key, col.key)})


def apply_values(vault, col, assignments):
    """Set FIELD=VALUE pairs on col; returns how many values changed."""
    changed = 0
    for fname, text in assignments:
        f = find_field(col.cls, fname)
        cur = vault.read(col, f)
        new = parse_value(vault, f, text, cur)
        if f.array and vault.slot(col, f) is not None and len(new) > vault.capacity(col, f):
            raise ValueError("%s's %s has room for %d values, not %d" % (
                col_label(vault, col), field_label(f), vault.capacity(col, f), len(new)))
        if new != cur:
            vault.write(col, f, new)
            changed += 1
    return changed


def split_assignments(values):
    out = []
    for v in values:
        if "=" not in v:
            raise ValueError("%r isn't FIELD=VALUE" % v)
        k, x = v.split("=", 1)
        out.append((k.strip(), x))
    return out


def cmd_set(args):
    a, vault, names = load(args.file, extra_names(args))
    cls = find_class(vault, args.cls)
    col = find_collection(vault, cls, args.collection)
    n = apply_values(vault, col, split_assignments(args.values))
    out = args.output or args.file
    size, changed = save(a, vault, out)
    print("%s: %d value%s changed in %s, %d bytes" % (out, n, "" if n == 1 else "s", col_label(vault, col), size))
    show_collection(vault, names, col, [k for k, _ in split_assignments(args.values)], 0, 1, set())


def export_fields(cls):
    dyn = sorted({e.field for c in cls.collections for e in c.entries}, key=lambda k: NAMES.field(k).lower())
    return cls.layout_fields() + [cls.by_key[k] for k in dyn]


def cmd_export(args):
    _a, vault, names = load(args.file, extra_names(args))
    cls = find_class(vault, args.cls)
    fields = export_fields(cls)
    out = open(args.output, "w", newline="", encoding="utf-8") if args.output else sys.stdout
    w = csv.writer(out)
    w.writerow(["collection", "parent"] + [names.field(f.key) for f in fields])
    for c in sorted(cls.collections, key=lambda c: (names.collection(c.key).startswith("0x"),
                                                    names.collection(c.key))):
        row = [names.collection(c.key), names.collection(c.parent) if c.parent else ""]
        for f in fields:
            row.append(show_value(vault, names, f, vault.read(c, f)) if vault.slot(c, f) is not None else "")
        w.writerow(row)
    if args.output:
        out.close()
        print("%s: %d collections, %d fields" % (args.output, len(cls.collections), len(fields)))


def diff_vaults(va, vb, names, want=None, a_name="the first", b_name="the second"):
    """(class name, line) for each value that differs between two vaults, b against a. want: the
    class keys to compare (default all)."""
    for ckey, cb in vb.classes.items():
        if want is not None and ckey not in want:
            continue
        cname = names.cls(ckey)
        ca = va.classes.get(ckey)
        if ca is None:
            yield cname, "%s: only in %s" % (cname, b_name)
            continue
        for col_b in cb.collections:
            col_a = ca.by_collection.get(col_b.key)
            label = "%s/%s" % (cname, names.collection(col_b.key))
            if col_a is None:
                yield cname, "%s: only in %s" % (label, b_name)
                continue
            if col_a.parent != col_b.parent:
                yield cname, "%s: parent %s -> %s" % (
                    label, names.collection(col_a.parent) if col_a.parent else "none",
                    names.collection(col_b.parent) if col_b.parent else "none")
            for f in export_fields(cb):
                in_a, in_b = va.slot(col_a, f) is not None, vb.slot(col_b, f) is not None
                if not in_a and not in_b:
                    continue
                x = va.read(col_a, f) if in_a else None
                y = vb.read(col_b, f) if in_b else None
                if in_a == in_b and x == y:
                    continue
                a_text = show_value(va, names, f, x) if in_a else "(from parent)"
                b_text = show_value(vb, names, f, y) if in_b else "(from parent)"
                yield cname, "%s %s: %s -> %s" % (label, names.field(f.key), a_text, b_text)
        for col_a in ca.collections:
            if col_a.key not in cb.by_collection:
                yield cname, "%s/%s: only in %s" % (cname, names.collection(col_a.key), a_name)


def cmd_diff(args):
    """The values that differ between two files (a mod's and the game's, say)."""
    _a, va, _na = load(args.file, extra_names(args))
    _b, vb, names = load(args.other, extra_names(args))  # names from the second file's folders
    want = {find_class(vb, c).key for c in args.cls} if args.cls else None
    n = 0
    for _cls, line in diff_vaults(va, vb, names, want, args.file, args.other):
        print(line)
        n += 1
    sys.stdout.flush()
    print("(%d difference%s)" % (n, "" if n == 1 else "s"), file=sys.stderr)
    return 0


def cmd_import(args):
    a, vault, names = load(args.file, extra_names(args))
    cls = find_class(vault, args.cls)
    with open(args.csv, newline="", encoding="utf-8-sig") as f:
        rows = list(csv.reader(f))
    if not rows or not rows[0] or rows[0][0].strip().lower() != "collection":
        raise ValueError("%s: the first column must be `collection` (as `export` writes it)" % args.csv)
    head = rows[0]
    fields = {}
    for i, h in enumerate(head[1:], 1):
        if h.strip().lower() == "parent":
            continue
        fields[i] = find_field(cls, h)
    errors, changed, cols = [], 0, 0
    for n, row in enumerate(rows[1:], 2):
        if not row or not row[0].strip():
            continue
        try:
            col = find_collection(vault, cls, row[0])
        except ValueError as ex:
            errors.append("row %d: %s" % (n, ex))
            continue
        todo = []
        for i, f in fields.items():
            cell = row[i] if i < len(row) else ""
            if vault.slot(col, f) is None:
                if cell.strip():
                    errors.append("row %d: %s takes %s from its parent; it can't be set here"
                                  % (n, names.collection(col.key), names.field(f.key)))
                continue
            todo.append((names.field(f.key) if f.key in names.fields else "0x%08x" % f.key, cell))
        try:
            k = apply_values(vault, col, todo)
        except ValueError as ex:
            errors.append("row %d (%s): %s" % (n, names.collection(col.key), ex))
            continue
        changed += k
        cols += 1 if k else 0
    if errors:
        for e in errors[:40]:
            print("error: " + e, file=sys.stderr)
        raise ValueError("%d problem%s; nothing written" % (len(errors), "" if len(errors) == 1 else "s"))
    out = args.output or args.file
    size, _ = save(a, vault, out)
    print("%s: %d value%s changed in %d collection%s, %d bytes" % (
        out, changed, "" if changed == 1 else "s", cols, "" if cols == 1 else "s", size))


def check_one(path):
    """Problems with one file (an empty list when it is fine), and a summary line."""
    a, vault, names = load(path)
    problems = []
    used = set()
    o = [e for e in vault.exports if e[1] == T_DATABASE][0][3]
    used.add(("vlt", o + 12))
    for c in vault.classes.values():
        used.add(("vlt", c.at + 12))
    values = 0
    for col in vault.collections:
        cls = col.cls
        if (col.layout is None) != (cls.layout_size == 0):
            problems.append("%s: layout %s, class layout size %d" % (col_label(vault, col), col.layout, cls.layout_size))
            continue
        if col.layout is not None:
            used.add(("vlt", col.at + 28))
        for e in col.entries:
            f = cls.by_key.get(e.field)
            if f is None:
                problems.append("%s: an entry for field %08x, which its class lacks" % (col_label(vault, col), e.field))
                continue
            if e.type != f.type:
                problems.append("%s: %s's entry has type %08x, its field %08x" % (
                    col_label(vault, col), field_label(f), e.type, f.type))
            if bool(e.flags & E_ARRAY) != f.array:
                problems.append("%s: %s: array flags differ" % (col_label(vault, col), field_label(f)))
            if not e.flags & E_INLINE:
                used.add(("vlt", e.at + 4))
        for f in cls.fields:
            s = vault.slot(col, f)
            if s is None:
                continue
            try:
                v = vault.read(col, f)
            except Exception as ex:  # report every value that won't decode
                problems.append("%s: %s: %s" % (col_label(vault, col), field_label(f), ex))
                continue
            values += 1
            if f.type_name == TEXT and s[1] is not None:
                if f.array:
                    start = vault.array_start(f, s[1])
                    for i in range(len(v)):
                        used.add(("bin", start + 4 * i))
                else:
                    used.add(s)
            if f.type_name == REFSPEC and v is not None:
                for x in (v if f.array else [v]):
                    tc = vault.classes.get(x[0])
                    if x[1] and (tc is None or x[1] not in tc.by_collection):
                        problems.append("%s: %s points to %s/%s, which isn't there" % (
                            col_label(vault, col), field_label(f), names.cls(x[0]), names.collection(x[1])))
    every = {("vlt", k) for k in vault.fix_vlt} | {("bin", k) for k in vault.fix_bin}
    other = every - used
    vlt, bin_ = vault.build()
    if vlt != bytes(a.find(VLT_ENTRY).data):
        problems.append("attribdb.vlt doesn't rebuild byte for byte")
    if bin_ != bytes(a.find(BIN_ENTRY).data):
        problems.append("attribdb.bin doesn't rebuild byte for byte")
    for name, data in (("attribdb.vlt", vlt), ("attribdb.bin", bin_)):
        if refpack.decompress(refpack.compress(data)) != data:
            problems.append("%s doesn't survive RefPack compression" % name)
    nf = sum(len(c.fields) for c in vault.classes.values())
    kf = sum(1 for c in vault.classes.values() for f in c.fields if f.key in names.fields)
    summary = ("%d classes, %d collections, %d values, %d pointers (%d in static data, which this "
               "tool leaves as they are); names: %d/%d classes, %d/%d fields, %d/%d collections") % (
        len(vault.classes), len(vault.collections), values, len(every), len(other),
        len(names.classes), len(vault.classes), kf, nf,
        sum(1 for c in vault.collections if c.key in names.collections), len(vault.collections))
    return problems, summary


def cmd_check(args):
    bad = 0
    for p in args.file:
        try:
            problems, summary = check_one(p)
        except (ValueError, KeyError) as ex:
            print("FAIL %s: %s" % (p, ex))
            bad += 1
            continue
        if problems:
            bad += 1
            print("FAIL %s: %d problem%s" % (p, len(problems), "" if len(problems) == 1 else "s"))
            for x in problems[:20]:
                print("    " + x)
        else:
            print("ok   %s: %s" % (p, summary))
    return 1 if bad else 0


def cmd_hash(args):
    for t in args.text:
        print("0x%08x  %s" % (vlt_hash(t), t))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("--names", help="a text file of more names to try, one per line")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("classes", help="the classes and how many collections each has")
    p.add_argument("file")
    p.set_defaults(func=cmd_classes)
    p = sub.add_parser("fields", help="a class's fields")
    p.add_argument("file")
    p.add_argument("cls", metavar="CLASS")
    p.set_defaults(func=cmd_fields)
    p = sub.add_parser("list", help="a class's collections")
    p.add_argument("file")
    p.add_argument("cls", metavar="CLASS")
    p.add_argument("text", nargs="?", help="only those whose name or note has this")
    p.set_defaults(func=cmd_list)
    p = sub.add_parser("get", help="a collection's values")
    p.add_argument("file")
    p.add_argument("cls", metavar="CLASS")
    p.add_argument("collection")
    p.add_argument("fields", nargs="*")
    p.add_argument("--follow", type=int, default=0, metavar="N",
                   help="show what RefSpec values point to, N levels deep")
    p.set_defaults(func=cmd_get)
    p = sub.add_parser("set", help="change a collection's values")
    p.add_argument("file")
    p.add_argument("cls", metavar="CLASS")
    p.add_argument("collection")
    p.add_argument("values", nargs="+", metavar="FIELD=VALUE")
    p.add_argument("-o", "--output", help="write here (default: FILE itself)")
    p.set_defaults(func=cmd_set)
    p = sub.add_parser("export", help="a class's collections as CSV")
    p.add_argument("file")
    p.add_argument("cls", metavar="CLASS")
    p.add_argument("-o", "--output", help="CSV file (default: print)")
    p.set_defaults(func=cmd_export)
    p = sub.add_parser("import", help="apply a CSV from export (changed cells only)")
    p.add_argument("file")
    p.add_argument("cls", metavar="CLASS")
    p.add_argument("csv")
    p.add_argument("-o", "--output", help="write here (default: FILE itself)")
    p.set_defaults(func=cmd_import)
    p = sub.add_parser("diff", help="the values that differ between two files")
    p.add_argument("file")
    p.add_argument("other")
    p.add_argument("cls", metavar="CLASS", nargs="*", help="only these classes")
    p.set_defaults(func=cmd_diff)
    p = sub.add_parser("check", help="decode everything, rebuild, compare byte for byte")
    p.add_argument("file", nargs="+")
    p.set_defaults(func=cmd_check)
    p = sub.add_parser("hash", help="the hash of a name")
    p.add_argument("text", nargs="+")
    p.set_defaults(func=cmd_hash)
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
