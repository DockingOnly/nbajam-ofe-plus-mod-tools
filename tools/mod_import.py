#!/usr/bin/env python3
"""Import a PlayStation 3 NBA JAM: On Fire Edition mod into a mod folder for this port.

(An NBA Jam OFE+ mod's own zip, as tools/mod_pack.py makes it, or its folder, is added as it is:
tools/mod_pack.py says how. The launcher's Add a mod runs this script for both kinds.)

Input is the mod as downloaded: its .zip, its .pkg files (Part_1 and Part_2), or a folder holding
them, read directly with tools/ps3_pkg.py (no RPCS3). An installed PS3 game folder (the one
holding USRDIR and PARAM.SFO, e.g. rpcs3/dev_hdd0/game/<TITLE ID>) works too. Output is
mods/<id>/ holding only what the mod changes, in the 360 game's layout, ready to choose with
`mod = "<id>"`. The id, name, version and author come from the package (PARAM.SFO, and
"..._by_<author>" in the file name) unless given.

What happens to each file of the mod's data/ (PS3 data/ps3/... maps to data/xenon/...):

- identical to the 360 game's file: left out;
- data/common, databases, XML and text: copied when they differ (text compared without BOM,
  line-ending or trailing-space differences);
- .ast archives: rebuilt from the 360 game's archive, with the mod's changed entries in it.
  PS3 textures (GTF, and DDS in the front end) are converted to the 360's tiled XPR2. A texture
  is only replaced when the mod changed it: in-game textures convert to exactly the 360 bytes
  when unchanged; front-end ones were compressed separately for each console, so they are
  compared by how they look (and PS3 copies padded to powers of two are cropped back to the
  360 size). Models, animation, XML and front-end movies are the same on both consoles and
  are taken as they are. Shaders and audio banks are the 360 game's own and stay;
- the string database (data/xenon/loc/eng_us.db, read and written with tools/tdb.py) is the
  mod's, with three things of the 360 game's put back: the main menu's ONLINE ARENA and
  LEADERBOARDS, which the PS3 mods blank to " ----- "; the strings only the 360 game has (Xbox
  LIVE, storage devices, achievements), which the mods' PS3 database lacks; and the 360's text
  where the mod's has the PS3's words for its own system (PlayStation®Network, Online ID, the L2
  button). Every other string stays the mod's; the records are put in hashid order as the 360
  game's are (the PS3 one has a few out, which the game finds all the same);
- audio, options.viv, PS3 boot and save icons, EBOOT.BIN: the 360 game's own, left out;
- the roster-update archives at the root of USRDIR (rend_roster_update_big.ast and friends),
  which the game looks for on its update drive, are converted whole.

Then tools/mod_commentary.py gives the commentary the roster's names where the game's clips can
say them: a namesake gets only the takes that say his last name (Anthony Davis, on Baron Davis's
clips, is "Davis" and never "Baron Davis with"), and a renamed team the city and nickname lines
that fit (the Charlotte Hornets: the Bobcats' "Charlotte", New Orleans' "Hornets").

Everything left out or kept is listed in mods/<id>/import_report.txt. mod.toml gets a saves folder
per version of the mod (`saves`), since a PS3 mod's saves don't carry over to its next version.

    python tools/mod_import.py NBA_JAM_1990s_On_Fire_Edition_v1.1_by_johnz1.zip
    python tools/mod_import.py Part_1.pkg Part_2.pkg --id 1990s --force
    python tools/mod_import.py RPCS3_GAME_FOLDER --id 1990s --name "1990s On Fire Edition"

--progress prints "progress: <percent> <what>" lines, for the launcher.
"""
import argparse
import os
import re
import shutil
import struct
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bgfa  # noqa: E402
import mod_commentary  # noqa: E402
import mod_pack  # noqa: E402
import ps3_pkg  # noqa: E402
import tdb  # noqa: E402
import xenos_tex as xt  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

TAG_XPR2 = b"RPX."
TAG_GTF = b"FTG."
TAG_FE_TEX = b"\xd3\x23\x49\x26"
# Entry types that are each console's own code or audio: the 360 game's stay.
PLATFORM_TAGS = {
    b"\xbe\x92\x74\x1f",   # shaders
    b"\x85\x19\x05\x18",   # shader sources
    b"\x42\x42\x4e\x46",   # audio banks
    b"\xfc\xba\xf1\xba",   # audio event data
}
# Folders (360 side, lower case) whose files are the console's own.
PLATFORM_DIRS = ("data/xenon/audio/", "data/xenon/bigs/audio/", "data/xenon/saveload/")
ROOT_ARCHIVES = ("rend_roster_update_big.ast", "db_roster_update_big.ast", "fe_big.ast")
TEXT_EXT = (".xml", ".txt", ".ini", ".cfg", ".css")


class Report:
    def __init__(self):
        self.lines = []
        self.counts = {}

    def add(self, kind, text):
        self.counts[kind] = self.counts.get(kind, 0) + 1
        self.lines.append("%-14s %s" % (kind, text))

    def write(self, path, header):
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(header + "\n\n")
            for k in sorted(self.counts):
                f.write("%-14s %d\n" % (k, self.counts[k]))
            f.write("\n")
            f.write("\n".join(self.lines) + "\n")


def read_sfo(path):
    """PARAM.SFO key/value pairs (strings and integers)."""
    out = {}
    try:
        d = open(path, "rb").read()
    except OSError:
        return out
    if d[:4] != b"\0PSF":
        return out
    _ver, keys, vals, n = struct.unpack_from("<IIII", d, 4)
    for i in range(n):
        ko, fmt, ln, _mx, vo = struct.unpack_from("<HHIII", d, 20 + 16 * i)
        key = d[keys + ko:d.index(b"\0", keys + ko)].decode("latin1")
        raw = d[vals + vo:vals + vo + ln]
        out[key] = int.from_bytes(raw, "little") if fmt == 0x0404 else raw.rstrip(b"\0").decode("utf-8", "replace")
    return out


def norm_text(b):
    if b.startswith(b"\xef\xbb\xbf"):
        b = b[3:]
    return b"\n".join(line.rstrip() for line in b.replace(b"\r\n", b"\n").split(b"\n")).strip()


def index_files(root):
    idx = {}
    for dp, _dirs, fs in os.walk(root):
        for f in fs:
            full = os.path.join(dp, f)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            idx[rel.lower()] = rel
    return idx


# ---------------------------------------------------------------- strings

# Strings the PS3 mods blank out that this port needs back: the main menu's ONLINE ARENA and
# LEADERBOARDS (PS3 online play is gone; this port has its own).
RESTORE_STRINGS = ("TXT_ONLINE_ARENA", "TXT_LEADERBOARDS")


def is_blank(text):
    """No letter or digit: " ----- ", "", "..."."""
    return not any(c.isalnum() for c in text)


# Words for the PS3's own system: PlayStation®Network, Online ID, the XMB™ menu, the L2 button,
# the HDD. A PS3 mod's strings are the PS3 game's, and where the mod's maker left such a string
# as it was, the 360 game's text is the right one here: this is the 360 game, with its own
# Xbox LIVE and save code, and the base game shows that text too.
PS3_WORDS = re.compile(
    r"PlayStation|\bPS3\b|\bPSN\b|\bXMB\b|SIXAXIS|DUALSHOCK|\btroph(?:y|ies)\b|\bOnline IDs?\b|"
    r"\b[LR][123] button|\b(?:square|triangle|circle|cross) button|\bPS button|\bHDD\b|"
    r"\bwireless controller|\bsystem storage", re.I)
# What the game's code fills in when it shows a string: %1s, %2d, <0>.
PLACEHOLDER = re.compile(r"%\d+[a-z]|<\d+>")
# The save system's (SL_) and online code's (OSDK_) messages. Their placeholders are filled by
# the console's own code, and the PS3's filled them differently ("you need at least %2s KB").
SYSTEM_STRINGS = ("SL_", "OSDK_")


def why_360_text(sid, mine, base):
    """Why the 360 game's text goes in place of the mod's string, or None to keep the mod's."""
    if not mine or not base or mine == base:
        return None
    if PS3_WORDS.search(mine) and not PS3_WORDS.search(base):
        return "PS3 wording"
    ours, theirs = PLACEHOLDER.findall(mine), PLACEHOLDER.findall(base)
    if not set(ours) <= set(theirs):
        return "placeholders the 360 game doesn't fill"
    if sid.startswith(SYSTEM_STRINGS) and sorted(ours) != sorted(theirs):
        return "the 360 game's code fills its placeholders"
    return None


def fix_strings(data, base_data, rel, report):
    """The mod's string database with the 360 game's ONLINE ARENA and LEADERBOARDS
    (RESTORE_STRINGS, when the mod blanked them), its 360-only strings and its text for the
    mod's strings in PS3 wording (why_360_text) put back, and its records in hashid order.
    Other strings stay as the mod has them."""
    db = tdb.Database.parse(data)
    base = tdb.Database.parse(base_data)
    t, bt = db.table(tdb.STRINGS_TABLE), base.table(tdb.STRINGS_TABLE)
    fid, ftext, fhash = t.field(tdb.F_STRINGID), t.field(tdb.F_SOURCETEXT), t.field(tdb.F_HASHID)
    bid, btext = bt.field(tdb.F_STRINGID), bt.field(tdb.F_SOURCETEXT)
    mine = {t.get(r, fid): r for r in range(t.nrecords)}
    # The game looks a string up by hashid, the hash of its stringid. The 360 game's file is in
    # hashid order; the PS3 database has a few records out of it (the same ones in each mod).
    # The game finds those anyway (it doesn't binary-search the file), but the import keeps the
    # 360 file's order.
    wrong, out_of_order, _ = t.string_problems()
    changed = 0
    for sid in RESTORE_STRINGS:
        r = mine.get(sid)
        br = next((x for x in range(bt.nrecords) if bt.get(x, bid) == sid), None)
        if r is None or br is None:
            continue
        old, new = t.get(r, ftext), bt.get(br, btext)
        if is_blank(old) and not is_blank(new):
            t.set(r, ftext, bt.strings[(br, btext.index)])
            report.add("string", "%s %s: %r -> %r (the 360 game's)" % (rel, sid, old, new))
            changed += 1
    # Strings still in the PS3's wording for its own system (why_360_text): the 360 game's.
    theirs = {bt.get(br, bid): br for br in range(bt.nrecords)}
    for r in range(t.nrecords):
        sid = t.get(r, fid)
        br = theirs.get(sid)
        if br is None:
            continue
        old, new = t.get(r, ftext), bt.get(br, btext)
        why = why_360_text(sid, old, new)
        if why:
            t.set(r, ftext, bt.strings[(br, btext.index)])
            report.add("string", "%s %s: %r -> %r (the 360 game's: %s)" % (
                rel, sid, old[:60], new[:60], why))
            changed += 1
    for br in range(bt.nrecords):
        sid = bt.get(br, bid)
        if sid in mine:
            continue
        r = t.insert()                   # fix_strings below puts it in its place
        t.set(r, fid, bt.strings[(br, bid.index)])
        t.set_raw(r, fhash, tdb.string_hash(bt.strings[(br, bid.index)]))
        if bt.strings[(br, btext.index)] is not None:
            t.set(r, ftext, bt.strings[(br, btext.index)])
        report.add("string", "%s %s: added, a 360 string the mod's database lacks (%r)" % (
            rel, sid, bt.get(br, btext)[:60]))
        changed += 1
    t.fix_strings()
    if wrong:
        report.add("string", "%s: %d hashids weren't their stringid's hash, set from it" % (
            rel, len(wrong)))
    if out_of_order:
        report.add("string", "%s: %d records were out of hashid order, put in order as the 360 "
                   "game's are" % (rel, out_of_order))
    if not changed and not wrong and not out_of_order:
        return data
    out = db.build()
    tdb.Database.parse(out)              # reads back (CRCs, every string decodes)
    return out


# ---------------------------------------------------------------- textures

def convert_texture(mod_data, base_data, fe, name, report, where):
    """The 360 texture for a mod's PS3 texture, or None to keep the base game's.
    Raises ValueError when the PS3 texture can't be read."""
    tex = xt.read_ps3(mod_data)
    like = None
    if base_data is not None and base_data[:4] == b"XPR2":
        like = xt.Xpr2(base_data)
        try:
            btex = xt.read_xpr2(base_data)
        except ValueError:
            btex = None
        if btex is not None:
            if fe and (tex.width, tex.height) != (btex.width, btex.height) and len(tex.levels) == 1 \
                    and tex.width >= btex.width and tex.height >= btex.height:
                try:
                    tex = xt.crop(tex, btex.width, btex.height)
                except ValueError:
                    pass
            same = xt.looks_same(btex, tex) if fe else xt.same_texture(btex, tex)
            if same:
                return None
            if (tex.width, tex.height) != (btex.width, btex.height):
                report.add("resized", "%s %s: %dx%d -> %dx%d" % (where, name, btex.width, btex.height,
                                                               tex.width, tex.height))
    return xt.build_xpr2(tex, like, name=name.lower().encode("latin1") if like is None else b"",
                         fe_style=fe)


# ---------------------------------------------------------------- archives

def sort_mode(arc):
    names = [e.name for e in arc.entries]
    if names and all(names) and names == sorted(names):
        return "name"
    ids = [e.id for e in arc.entries]
    if ids == sorted(ids):
        return "id"
    return None


def merge_archive(base_path, mod_path, rel, report):
    """The base archive with the mod's changes, or None when nothing changed."""
    mod = bgfa.Archive.load(mod_path)
    base = bgfa.Archive.load(base_path) if base_path else None
    out = base if base is not None else bgfa.Archive()
    if base is None:
        # A new archive: same layout as the mod's, textures converted.
        out.widths = bytearray(mod.widths)
        out.namelen = mod.namelen
        out.n1_extra = mod.n1_extra
        out.align = mod.align
    by_key = {e.key: e for e in out.entries}
    hash_hi = None
    if out.entries and not any(e.name for e in out.entries):
        hash_hi = out.entries[0].id & ~0xFFFFFFFF
    mode = sort_mode(base) if base is not None else sort_mode(mod)
    changed = added = textures = 0
    for me in mod.entries:
        tag = mod.type_tag(me)
        key = me.key
        be = by_key.get(key)
        where = "%s %s" % (rel, key)
        if tag in PLATFORM_TAGS:
            if be is None:
                report.add("left out", "%s (%s, PS3 only)" % (where, bgfa.type_label(tag)))
            continue
        is_tex = tag == TAG_GTF or (tag == TAG_FE_TEX and me.data[:4] in (b"DDS ", b"\x01\x05\x00\x00"))
        if is_tex:
            fe = tag == TAG_FE_TEX
            try:
                new = convert_texture(me.data, be.data if be is not None else None, fe, me.name or key,
                                      report, rel)
            except ValueError as ex:
                report.add("kept 360", "%s: %s" % (where, ex))
                continue
            if new is None:
                continue
            out_tag = TAG_FE_TEX if fe else TAG_XPR2
            data = new
            textures += 1
        else:
            out_tag = tag
            data = me.data
            if be is not None and be.data == data:
                continue
        if be is not None:
            if out.type_tag(be) != out_tag:
                be.type = out.type_index(out_tag)
            be.set_data(data)
            changed += 1
        else:
            ident = me.id
            if hash_hi is not None:
                ident = hash_hi | (me.id & 0xFFFFFFFF)
            e = out.add(out_tag, ident, me.name, data, flags=me.flags)
            by_key[e.key] = e
            added += 1
    if base is not None and not changed and not added:
        return None, 0, 0, 0
    if mode == "name":
        out.entries.sort(key=lambda e: e.name)
    elif mode == "id":
        out.entries.sort(key=lambda e: e.id)
    return out, changed, added, textures


# ---------------------------------------------------------------- packages

class Progress:
    """Plain prints, or "progress: <pct> <text>" lines (unpacking is the first 40%)."""

    def __init__(self, lines):
        self.lines = lines
        self.last = None

    def __call__(self, pct, text):
        if not self.lines:
            return
        pct = max(0, min(100, int(pct)))
        if (pct, text) != self.last:
            self.last = (pct, text)
            print("progress: %d %s" % (pct, text), flush=True)


def find_packages(sources):
    """[(label, opener)] for every .pkg among the sources (files, zips, folders), in install
    order, or None when the only source is an installed game folder."""
    found = []   # (sort key, label, open function)

    def add_zip(zp):
        import zipfile
        try:
            with zipfile.ZipFile(zp) as z:
                names = [n for n in z.namelist() if n.lower().endswith(".pkg")]
        except zipfile.BadZipFile:
            raise SystemExit("%s is not a zip file (or is cut short: download it again)" % zp)
        if not names:
            raise SystemExit("%s holds no mod: no .pkg files (a PS3 mod) and no mod.toml, data or "
                             "textures folder (an NBA Jam OFE+ mod)" % zp)
        for n in names:
            found.append((os.path.basename(n).lower(), "%s:%s" % (os.path.basename(zp), os.path.basename(n)),
                          lambda zp=zp, n=n: ps3_pkg.Pkg(n, *ps3_pkg.open_zip_member(zp, n))))

    def add_pkg(pp):
        found.append((os.path.basename(pp).lower(), os.path.basename(pp), lambda pp=pp: ps3_pkg.Pkg(pp)))

    if len(sources) == 1 and os.path.isdir(sources[0]) and (
            os.path.isfile(os.path.join(sources[0], "PARAM.SFO"))
            or os.path.isdir(os.path.join(sources[0], "USRDIR"))):
        return None
    for src in sources:
        low = src.lower()
        if os.path.isdir(src):
            n = len(found)
            for dp, _ds, fs in os.walk(src):
                for f in sorted(fs):
                    if f.lower().endswith(".pkg"):
                        add_pkg(os.path.join(dp, f))
                    elif f.lower().endswith(".zip"):
                        add_zip(os.path.join(dp, f))
            if len(found) == n:
                raise SystemExit("%s holds no mod: no .pkg or .zip files, no PS3 game folder and no "
                                 "NBA Jam OFE+ mod (mod.toml, data or textures)" % src)
        elif low.endswith(".zip"):
            add_zip(src)
        elif low.endswith(".pkg"):
            add_pkg(src)
        elif not os.path.exists(src):
            raise SystemExit("%s doesn't exist" % src)
        else:
            raise SystemExit("%s is not a .pkg, a .zip or a folder" % src)
    found.sort(key=lambda t: t[0])
    return [(label, opener) for _k, label, opener in found]


def unpack_packages(pkgs, work, progress):
    """Lay the packages down in work/ as a console installs them; the game folder."""
    opened = []
    try:
        for label, opener in pkgs:
            try:
                opened.append(opener())
            except ps3_pkg.PkgError as ex:
                raise SystemExit("%s: %s" % (label, ex))
        for p in opened:
            print("  package %s: %s, %d items, %.0f MB" % (os.path.basename(p.path), p.content_id,
                                                         p.item_count, p.data_size / 1e6))

        def prog(done, total, name):
            progress(done * 40 // max(total, 1), "Unpacking " + name.rsplit("/", 1)[-1])
        try:
            ps3_pkg.extract(opened, work, prog)
        except ps3_pkg.PkgError as ex:
            raise SystemExit(str(ex))
    finally:
        for p in opened:
            p.close()
    if not os.path.isdir(os.path.join(work, "USRDIR", "data")):
        raise SystemExit("the packages hold no USRDIR/data: not an NBA JAM: On Fire Edition mod")
    return work


def guess_author(sources):
    """"johnz1" from NBA_JAM_..._by_johnz1-Part_1.pkg or ..._by_johnz1.zip."""
    for src in sources:
        stem = os.path.splitext(os.path.basename(os.path.normpath(src)))[0]
        m = re.search(r"(?:^|[_\s-])by[_\s-]+([A-Za-z0-9][A-Za-z0-9.]*?)(?:[_\s-]+part[_\s-]*\d+)?$", stem, re.I)
        if m:
            return m.group(1)
    return ""


def guess_id(title, title_id):
    """"1990s" from "NBA JAM: 1990's On Fire Edition", "legends" from "NBA JAM: Legends ..."."""
    t = re.sub(r"^\s*nba\s*jam\s*:?", "", title, flags=re.I)
    t = re.sub(r"on\s*fire\s*edition.*$", "", t, flags=re.I)
    t = re.sub(r"[^a-z0-9]+", "", t.lower())
    return t[:24] or re.sub(r"[^a-z0-9]+", "", title_id.lower()) or "mod"


def read_mod_toml(path):
    """A mod.toml's keys, or {} when there is none (or it can't be read)."""
    try:
        import tomllib
        with open(path, "rb") as f:
            return tomllib.load(f)
    except (OSError, ValueError):
        return {}


def saves_folder(out_dir, mod_id, version, title_id, made_from):
    """The folder under Documents\\nbajam\\mods this import's saves go in (mod.toml's `saves`).

    Each version of a PS3 mod is a game of its own there, with its own title ID, and its saves
    don't carry over to the next version (the mods' release notes say so). So each version gets
    its own folder, "<id>_v<version>". Importing the version that is already installed again
    keeps the folder it had; mods imported before `saves` existed kept theirs in "<id>"."""
    old = read_mod_toml(os.path.join(out_dir, "mod.toml"))
    if old and old.get("made_from") == made_from:
        return old.get("saves") or mod_id
    suffix = ("v" + version) if version else title_id
    if not suffix:
        return mod_id
    return re.sub(r"[^A-Za-z0-9._-]+", "_", "%s_%s" % (mod_id, suffix)).rstrip(". ")


# ---------------------------------------------------------------- the import

def import_mod(src, base_root, out_dir, report, verbose=False, progress=None):
    usr = os.path.join(src, "USRDIR") if os.path.isdir(os.path.join(src, "USRDIR")) else src
    if not os.path.isdir(os.path.join(usr, "data")):
        raise SystemExit("%s has no USRDIR/data: point at the mod's installed PS3 game folder" % src)
    base_idx = index_files(base_root)
    mod_idx = index_files(usr)
    written = 0
    t0 = time.time()
    items = sorted(mod_idx.items())
    for i, (low, rel) in enumerate(items):
        if progress:
            progress(40 + i * 60 // max(len(items), 1), "Converting " + rel.rsplit("/", 1)[-1])
        src_path = os.path.join(usr, rel)
        if "/" not in rel:
            if low in ROOT_ARCHIVES:
                target_rel, base_rel = rel, None
            else:
                report.add("left out", "%s (PS3 game file)" % rel)
                continue
        else:
            if not low.startswith("data/"):
                report.add("left out", "%s (not game data)" % rel)
                continue
            target_low = low.replace("data/ps3/", "data/xenon/", 1)
            base_rel = base_idx.get(target_low)
            target_rel = base_rel or rel.replace("data/ps3/", "data/xenon/", 1)
            if target_low.startswith(PLATFORM_DIRS):
                continue
        base_path = os.path.join(base_root, base_rel) if base_rel else None
        dst = os.path.join(out_dir, target_rel)
        data = None
        ext = os.path.splitext(low)[1]
        if ext == ".ast":
            if base_path and open(base_path, "rb").read() == open(src_path, "rb").read():
                continue
            t1 = time.time()
            arc, changed, added, tex = merge_archive(base_path, src_path, target_rel, report)
            if arc is None:
                if verbose:
                    print("  same    %s" % target_rel)
                continue
            n = arc.save(dst)
            written += n
            report.add("archive", "%s: %d changed, %d added, %d textures converted (%.1f MB)" % (
                target_rel, changed, added, tex, n / 1e6))
            print("  archive %s: %d changed, %d added (%.1fs)" % (target_rel, changed, added, time.time() - t1))
            continue
        if ext == ".gtf":
            # Standalone textures (boot screens): the 360 has an .xpr of the same name.
            xpr_rel = base_idx.get(target_low[:-4] + ".xpr")
            if not xpr_rel:
                report.add("left out", "%s (PS3 texture, no 360 counterpart)" % rel)
                continue
            base_data = open(os.path.join(base_root, xpr_rel), "rb").read()
            try:
                data = convert_texture(open(src_path, "rb").read(), base_data, False, "", report, rel)
            except ValueError as ex:
                report.add("kept 360", "%s: %s" % (rel, ex))
                continue
            if data is None:
                continue
            dst = os.path.join(out_dir, xpr_rel)
            target_rel = xpr_rel
        elif ext in (".png", ".viv", ".bin", ".sfo"):
            report.add("left out", "%s (PS3 only)" % rel)
            continue
        else:
            data = open(src_path, "rb").read()
            if base_path:
                old = open(base_path, "rb").read()
                if old == data or (ext in TEXT_EXT and norm_text(old) == norm_text(data)):
                    continue
                if ext == ".db" and target_low.startswith("data/xenon/loc/"):
                    try:
                        data = fix_strings(data, old, target_rel, report)
                    except (ValueError, KeyError, IndexError, struct.error) as ex:
                        report.add("kept mod", "%s: strings not checked, %s" % (target_rel, ex))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(dst, "wb") as f:
            f.write(data)
        written += len(data)
        report.add("file", "%s%s" % (target_rel, "" if base_path or ext == ".gtf" else " (new)"))
        if verbose:
            print("  file    %s" % target_rel)
    return written, time.time() - t0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("source", nargs="+",
                    help="the mod's .zip, its .pkg files or a folder holding them; or its installed PS3 game "
                         "folder; or an NBA Jam OFE+ mod's zip or folder")
    ap.add_argument("--id", help="mod folder name under mods/ (default: from the package's title)")
    ap.add_argument("--name", help="display name (default: the package's title)")
    ap.add_argument("--version", help="version (default: the package's)")
    ap.add_argument("--author", help='author (default: from "..._by_<author>" in the file name)')
    # The repository keeps the game in game/extracted; a release folder has it in game/.
    release_game = os.path.join(REPO, "game")
    default_base = (release_game if os.path.isfile(os.path.join(release_game, "default.xex"))
                    else os.path.join(REPO, "game", "extracted"))
    ap.add_argument("--base", default=default_base,
                    help="the 360 game's extracted folder (default game/extracted, or game/ in a release)")
    ap.add_argument("--mods", default=os.path.join(REPO, "mods"), help="mods folder (default mods/)")
    ap.add_argument("--force", action="store_true", help="replace an existing mods/<id>")
    ap.add_argument("--progress", action="store_true", help='print "progress: <percent> <what>" lines')
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    if args.id is not None and (not args.id or any(c in args.id for c in '/\\:*?"<>|')
                                or args.id.startswith(".")):
        raise SystemExit("--id must be a plain folder name")
    if not os.path.isdir(os.path.join(args.base, "data", "xenon")):
        raise SystemExit("%s doesn't look like the extracted 360 game (no data/xenon); build the game first"
                         % args.base)
    if args.id is not None and os.path.exists(os.path.join(args.mods, args.id)) and not args.force:
        raise SystemExit("%s exists; use --force to replace it" % os.path.join(args.mods, args.id))
    progress = Progress(args.progress)
    ofe_mods = mod_pack.find_mods(args.source)
    if ofe_mods:   # an NBA Jam OFE+ mod: nothing to convert
        print("mod kind: NBA Jam OFE+", flush=True)
        return mod_pack.install(ofe_mods, args.mods, args.force, progress, args.id)
    pkgs = find_packages(args.source)
    work = None
    try:
        if pkgs is None:
            game = args.source[0]
        else:
            os.makedirs(args.mods, exist_ok=True)
            for old in os.listdir(args.mods):   # left by an import that was stopped
                if old.startswith(".unpacking-"):
                    shutil.rmtree(os.path.join(args.mods, old), ignore_errors=True)
            work = os.path.join(args.mods, ".unpacking-%d" % os.getpid())
            progress(0, "Opening the packages")
            game = unpack_packages(pkgs, work, progress)
        return finish_import(args, game, progress)
    finally:
        if work and os.path.exists(work):
            shutil.rmtree(work, ignore_errors=True)


def name_commentary(mod_dir, base_root, report):
    """New take tables for the roster's namesakes and renamed teams (tools/mod_commentary.py)."""
    try:
        plan = mod_commentary.make_plan(mod_dir, base_root)
        mod_commentary.write(plan)
    except (OSError, ValueError, KeyError) as ex:
        report.add("kept mod", "commentary names left as the mod has them: %s" % ex)
        return
    lines = []
    mod_commentary.report(plan, out=lines.append)
    for ln in lines:
        if ln.startswith("  "):
            report.add("commentary", ln.strip())
    print("  commentary: %s" % lines[-1])


def finish_import(args, game, progress):
    sfo = read_sfo(os.path.join(game, "PARAM.SFO"))
    # C00 is the unlocked game: its title is the mod's own ("NBA JAM: Legends On Fire Edition")
    # where the trial's can be the base game's ("NBA JAM: On Fire Edition - TRIAL").
    full = read_sfo(os.path.join(game, "C00", "PARAM.SFO"))
    title = re.sub(r"\s*-\s*trial$", "", full.get("TITLE") or sfo.get("TITLE", ""), flags=re.I)
    mod_id = args.id or guess_id(title, sfo.get("TITLE_ID", ""))
    out_dir = os.path.join(args.mods, mod_id)
    if os.path.exists(out_dir) and not args.force:
        raise SystemExit("%s exists; use --force to replace it (or --id for another name)" % out_dir)
    name = args.name or title or mod_id
    version = args.version or str(sfo.get("APP_VER") or sfo.get("VERSION") or "").lstrip("0") or ""
    author = args.author if args.author is not None else guess_author(args.source)
    made_from = ("PS3 %s %s" % (sfo.get("TITLE_ID", ""), sfo.get("APP_VER", ""))).strip()
    saves = saves_folder(out_dir, mod_id, version, sfo.get("TITLE_ID", ""), made_from)

    tmp = out_dir + ".importing"
    if os.path.exists(tmp):
        shutil.rmtree(tmp)
    os.makedirs(tmp)
    report = Report()
    print("importing %s -> %s" % (", ".join(args.source), out_dir))
    written, secs = import_mod(game, args.base, tmp, report, args.verbose, progress)
    name_commentary(tmp, args.base, report)

    def q(s):
        return '"%s"' % s.replace("\\", "\\\\").replace('"', '\\"')
    with open(os.path.join(tmp, "mod.toml"), "w", encoding="utf-8", newline="\n") as f:
        f.write("name = %s\n" % q(name))
        if version:
            f.write("version = %s\n" % q(version))
        if author:
            f.write("author = %s\n" % q(author))
        f.write("made_from = %s\n" % q(made_from))
        # Saves per version, see saves_folder.
        f.write("saves = %s\n" % q(saves))
    report.write(os.path.join(tmp, "import_report.txt"),
                 "Imported %s (%s) with tools/mod_import.py in %.0f s, %.1f MB written." % (
                     ", ".join(os.path.basename(os.path.normpath(x)) for x in args.source), name, secs,
                     written / 1e6))
    if os.path.exists(out_dir):
        shutil.rmtree(out_dir)
    os.replace(tmp, out_dir)
    print("done in %.0fs: %.1f MB in %s" % (secs, written / 1e6, out_dir))
    for k in sorted(report.counts):
        print("  %-14s %d" % (k, report.counts[k]))
    print("see %s" % os.path.join(out_dir, "import_report.txt"))
    progress(100, "Done")
    print("saves go in Documents\\nbajam\\mods\\%s" % saves)
    print("mod id: %s" % mod_id, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
