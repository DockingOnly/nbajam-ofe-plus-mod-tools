#!/usr/bin/env python3
"""Check a mod folder before playing it: what each file replaces, and whether the game can read it.

    python tools/mod_check.py mods/my-mod [--game DIR]

- mod.toml: reads as TOML, with only the settings the game knows (name, version, author, base,
  saves); `base` names a mod that's there.
- data/: each file replaces the game's file of the same path, or is new (the game only reads a
  new file something else names). Archives (.ast) must read, every entry too; databases (.db)
  and the attribute database must decode; XML must parse. In bounce.db, a player's last name with
  a digit is noted, with the player and the team: the jerseys' name font has no digits, so they
  print as junk glyphs.
- textures/: each .png or .dds is named after a texture the game has (or one in the mod's own
  archives, or its base's): an in-game texture's name (kobe_bryant_home_head_dif) or a front-end
  texture's eight-hex-digit CRC, as `tools/xenos_tex.py export ARCHIVE` names them. A name the
  game doesn't have replaces nothing, without a word in game; a misspelling is the usual cause.
  The file must be a PNG, or a DDS the game takes (DXT1, DXT3, DXT5 or 32-bit RGBA), at most
  8192 texels a side.

Errors stop the mod working as meant; notes are things to know. The exit status is 1 when there
are errors. The game's files come from game/extracted (the repository) or game/ (a release
folder); --game names another.
"""
import argparse
import filecmp
import glob
import os
import struct
import sys
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import bgfa  # noqa: E402
import xenos_tex  # noqa: E402

REPO = os.path.dirname(HERE)
MOD_KEYS = {"name", "version", "author", "base", "saves"}
TOOL_KEYS = {"made_from"}  # mod_import.py's note of what a mod was imported from
DXGI_OK = {71, 72, 74, 75, 77, 78, 28, 29, 87, 88, 91, 93}  # BC1-3, 8-bit RGBA/BGRA/BGRX
MAX_SIZE = 8192
BOUNCE = "data/xenon/database/bounce.db"   # the roster: teams and players


class Report:
    def __init__(self):
        self.errors = 0
        self.notes = 0

    def error(self, what):
        self.errors += 1
        print("error: " + what)

    def note(self, what):
        self.notes += 1
        print("note:  " + what)


def default_game():
    for g in (os.path.join(REPO, "game", "extracted"), os.path.join(REPO, "game")):
        if os.path.isdir(os.path.join(g, "data", "xenon")):
            return g
    return os.path.join(REPO, "game", "extracted")


def rel(path, root):
    return os.path.relpath(path, root).replace("\\", "/")


def files_under(root):
    out = []
    for d, _dirs, names in os.walk(root):
        out += [os.path.join(d, n) for n in names]
    return sorted(out)


def read_toml(path):
    try:
        import tomllib
    except ImportError:  # Python before 3.11
        return None
    with open(path, "rb") as f:
        return tomllib.load(f)


# ---------------------------------------------------------------- data files

def check_archive(path, shown, r):
    try:
        a = bgfa.Archive.load(path)
        for e in a.entries:
            e.data  # decompresses
    except Exception as ex:  # noqa: BLE001 - any failure means the game can't read it either
        r.error("%s: not a readable archive (%s)" % (shown, ex))
        return
    if os.path.basename(path).lower() == "attribdb_big.ast":
        try:
            import attribdb
            _a, vault, _n = attribdb.load(path)
            for c in vault.collections:
                for f in c.cls.fields:
                    if vault.slot(c, f) is not None:
                        vault.read(c, f)
        except Exception as ex:  # noqa: BLE001
            r.error("%s: the attribute database doesn't decode (%s)" % (shown, ex))


def check_db(path, shown, r):
    try:
        import tdb
        db = tdb.Database.load(path)
    except Exception as ex:  # noqa: BLE001
        r.error("%s: not a readable database (%s)" % (shown, ex))
        return
    if shown.lower() == BOUNCE:
        check_names(db, shown, r)


def team_label(teams, team_id):
    """A team as the game's menus name it ("LA Lakers", "Atlanta Hawks"), or "team N"."""
    for i in range(teams.nrecords):
        if teams.get(i, teams.field("ID")) == team_id:
            city, name = teams.get(i, teams.field("City")).strip(), teams.get(i, teams.field("Name")).strip()
            return city if name.lower() in city.lower() else ("%s %s" % (city, name)).strip()
    return "team %s" % team_id


def check_names(db, shown, r):
    """The jerseys' name font has no digits: a last name with one prints as junk glyphs."""
    try:
        players, teams = db.table("player"), db.table("team")
        for i in range(players.nrecords):
            last = players.get(i, players.field("LastName"))
            if not any(c.isdigit() for c in last) or players.get(i, players.field("Deleted")):
                continue
            first = players.get(i, players.field("FirstName"))
            r.note("%s: %s (%s) has a digit in the last name; the jersey name font has none, so it "
                   "prints as junk glyphs on the back" % (
                       shown, ("%s %s" % (first, last)).strip(),
                       team_label(teams, players.get(i, players.field("TeamId")))))
    except KeyError:  # a roster without these fields isn't one to judge
        pass


def check_xml(path, shown, r):
    try:
        ET.parse(path)
    except ET.ParseError as ex:
        r.error("%s: XML doesn't parse (%s)" % (shown, ex))


# ---------------------------------------------------------------- textures

def png_problem(data):
    if data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        return "not a PNG"
    w, h = struct.unpack_from(">II", data, 16)
    if not w or not h:
        return "empty"
    if max(w, h) > MAX_SIZE:
        return "%dx%d, more than %d a side" % (w, h, MAX_SIZE)
    return None


def dds_problem(data):
    """What the game's loader would refuse in this DDS, or None (src/nbajam_textures.cpp)."""
    if len(data) < 128 or data[:4] != b"DDS " or struct.unpack_from("<I", data, 4)[0] != 124:
        return "not a DDS file"
    h, w = struct.unpack_from("<II", data, 12)
    pf_flags, fourcc, bits, rm, gm, bm = struct.unpack_from("<I4s4I", data, 80)
    pos, block, bpb = 128, 1, 4
    if pf_flags & 4:
        if fourcc in (b"DXT1",):
            block, bpb = 4, 8
        elif fourcc in (b"DXT2", b"DXT3", b"DXT4", b"DXT5"):
            block, bpb = 4, 16
        elif fourcc == b"DX10":
            pos += 20
            dxgi = struct.unpack_from("<I", data, 128)[0] if len(data) >= 132 else 0
            if dxgi not in DXGI_OK:
                return "DXGI format %d isn't one the game takes (BC1-3 or 8-bit RGBA)" % dxgi
            if dxgi in (71, 72):
                block, bpb = 4, 8
            elif dxgi in (74, 75, 77, 78):
                block, bpb = 4, 16
        else:
            return "compression %r isn't one the game takes (DXT1, DXT3, DXT5)" % fourcc
    elif not (bits == 32 and gm == 0xFF00 and {rm, bm} == {0xFF, 0xFF0000}):
        return "pixel format isn't one the game takes (DXT1, DXT3, DXT5 or 32-bit RGBA)"
    if not w or not h:
        return "empty"
    if max(w, h) > MAX_SIZE:
        return "%dx%d, more than %d a side" % (w, h, MAX_SIZE)
    need = ((w + block - 1) // block) * ((h + block - 1) // block) * bpb
    if len(data) < pos + need:
        return "shorter than its %dx%d size needs" % (w, h)
    return None


# ---------------------------------------------------------------- a mod's layers (for the other tools)

def find_mod_dir(text):
    """A mod's folder from a path or a name in mods/, or None."""
    if os.path.isdir(text):
        return os.path.abspath(text)
    p = os.path.join(REPO, "mods", text)
    return p if os.path.isdir(p) else None


def layers(mod_dir, game):
    """[game, the mod's bases lowest first, the mod]: what the game reads, bottom to top (just
    [game] with no mod). A base that isn't there ends the chain."""
    if not mod_dir:
        return [game]
    chain, d = [os.path.abspath(mod_dir)], os.path.abspath(mod_dir)
    while len(chain) <= 4:
        try:
            conf = read_toml(os.path.join(d, "mod.toml")) or {} if os.path.isfile(os.path.join(d, "mod.toml")) else {}
        except Exception:  # noqa: BLE001 - mod_check.py reports it
            conf = {}
        base = conf.get("base")
        if not base:
            break
        d = os.path.join(os.path.dirname(d), str(base))
        if not os.path.isdir(d) or d in chain:
            break
        chain.append(d)
    return [game] + list(reversed(chain))


def layered(roots, rel):
    """The file the game reads for rel (data/xenon/...): the top layer's copy, or None."""
    for root in reversed(roots):
        p = os.path.join(root, *rel.split("/"))
        if os.path.isfile(p):
            return p
    return None


def archives(roots, pattern="**/*.ast"):
    """{rel path: the top layer's file} for the archives under data/ matching pattern."""
    out = {}
    for root in roots:
        for p in glob.glob(os.path.join(root, "data", pattern), recursive=True):
            out[os.path.relpath(p, root).replace("\\", "/").lower()] = p
    return dict(sorted(out.items()))


def texture_index(roots, pattern="**/*.ast"):
    """{texture name: (archive file, entry name)} as the game reads them through the layers."""
    index = {}
    for _rel, path in archives(roots, pattern).items():
        try:
            for e, _data, name in xenos_tex.archive_textures(path):
                index.setdefault(name, (path, e.name))
        except Exception:  # noqa: BLE001 - an unreadable archive is reported elsewhere
            pass
    return index


def loose_textures(roots):
    """{texture name: file} for the layers' textures/ folders, the top layer's winning."""
    out = {}
    for root in roots[1:]:
        for p in files_under(os.path.join(root, "textures")):
            if p.lower().endswith((".png", ".dds")):
                out[os.path.splitext(os.path.basename(p))[0].lower()] = p
    return out


def texture_names(roots):
    """Every texture name in the archives under these folders: {name: archive}."""
    names = {}
    for root in roots:
        for path in sorted(glob.glob(os.path.join(root, "data", "**", "*.ast"), recursive=True)):
            try:
                for _e, _data, name in xenos_tex.archive_textures(path):
                    names.setdefault(name, path)
            except Exception:  # noqa: BLE001 - an unreadable archive is reported elsewhere
                pass
    return names


def check_textures(mod_dir, roots, r):
    tex_dir = os.path.join(mod_dir, "textures")
    files = [p for p in files_under(tex_dir) if os.path.splitext(p)[1].lower() in (".png", ".dds")]
    others = [p for p in files_under(tex_dir) if p not in files]
    for p in others:
        r.note("%s: not a .png or .dds, so the game doesn't read it" % rel(p, mod_dir))
    if not files:
        return 0
    print("reading the game's texture names...", file=sys.stderr)
    known = texture_names(roots)
    seen = {}
    ok = 0
    for p in files:
        shown = rel(p, mod_dir)
        name = os.path.splitext(os.path.basename(p))[0].lower()
        if name in seen:
            r.error("%s: %s already names %s; the game takes one of them" % (shown, seen[name], name))
            continue
        seen[name] = shown
        with open(p, "rb") as f:
            data = f.read()
        problem = dds_problem(data) if p.lower().endswith(".dds") else png_problem(data)
        if problem:
            r.error("%s: %s" % (shown, problem))
            continue
        if name not in known:
            r.error("%s: no texture is named %s, so this replaces nothing (`tools/xenos_tex.py "
                    "info ARCHIVE` lists an archive's)" % (shown, name))
            continue
        ok += 1
    return ok


# ---------------------------------------------------------------- what it changes

DATABASES = (BOUNCE, "data/xenon/loc/eng_us.db")
ATTRIBDB = "data/xenon/bigs/attribdb_big.ast"


def counted(counts):
    return ", ".join("%d %s" % (n, k) for k, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))


def summarize(mod_dir, roots):
    """What the mod changes in the databases, against what's below it (its base, or the game)."""
    below = roots[:-1]
    lines = []
    for rel in DATABASES:
        mine, theirs = os.path.join(mod_dir, *rel.split("/")), layered(below, rel)
        if not os.path.isfile(mine) or not theirs:
            continue
        try:
            import tdb
            old, new = tdb.Database.load(theirs), tdb.Database.load(mine)
            strings = {t.label for t in new.tables if t.is_strings}
            records, texts = {}, {}
            for table, kind, _line in tdb.diff_databases(old, new):
                if table in strings:
                    texts[kind] = texts.get(kind, 0) + 1
                else:
                    key = table if kind == "changed" else "%s %s" % (table, kind)
                    records[key] = records.get(key, 0) + 1
            parts = []
            if records:
                parts.append(counted(records) + " record%s" % ("" if sum(records.values()) == 1 else "s"))
            if texts:
                parts.append("strings: " + counted(texts))
            lines.append("%s: %s" % (os.path.basename(rel), "; ".join(parts) or "nothing"))
        except Exception:  # noqa: BLE001 - check_db reported it
            pass
    mine, theirs = os.path.join(mod_dir, *ATTRIBDB.split("/")), layered(below, ATTRIBDB)
    if os.path.isfile(mine) and theirs:
        try:
            import attribdb
            _a, va, _n = attribdb.load(theirs)
            _b, vb, names = attribdb.load(mine)
            classes = {}
            for cls, _line in attribdb.diff_vaults(va, vb, names):
                classes[cls] = classes.get(cls, 0) + 1
            lines.append("%s: %s" % (os.path.basename(ATTRIBDB), counted(classes) + " value%s" % (
                "" if sum(classes.values()) == 1 else "s") if classes else "nothing"))
        except Exception:  # noqa: BLE001 - check_archive reported it
            pass
    if lines:
        print("what it changes (tools/tdb.py diff and tools/attribdb.py diff list each one):")
        for ln in lines:
            print("  " + ln)


# ---------------------------------------------------------------- the mod

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("mod", help="the mod's folder (or its name in mods/)")
    ap.add_argument("--game", default=default_game(), help="the extracted game's folder")
    ap.add_argument("-q", "--quiet", action="store_true", help="no summary of what the mod changes")
    args = ap.parse_args(argv)
    mod_dir = args.mod
    if not os.path.isdir(mod_dir) and os.path.isdir(os.path.join(REPO, "mods", args.mod)):
        mod_dir = os.path.join(REPO, "mods", args.mod)
    if not os.path.isdir(mod_dir):
        raise SystemExit("%s isn't a folder" % args.mod)
    if not os.path.isdir(os.path.join(args.game, "data", "xenon")):
        raise SystemExit("%s isn't the extracted game (no data/xenon); --game says where it is" % args.game)
    r = Report()
    mods_dir = os.path.dirname(os.path.abspath(mod_dir))

    # mod.toml, and the mods it goes on (their files count as there)
    roots, base_chain = [args.game], []
    toml_path = os.path.join(mod_dir, "mod.toml")
    if os.path.isfile(toml_path):
        try:
            conf = read_toml(toml_path)
        except Exception as ex:  # noqa: BLE001
            conf = {}
            r.error("mod.toml doesn't read as TOML (%s)" % ex)
        if conf is None:
            print("(Python 3.11 or later reads mod.toml; skipped)", file=sys.stderr)
            conf = {}
        for k in sorted(set(conf) - MOD_KEYS - TOOL_KEYS):
            r.note("mod.toml: %s isn't a setting the game knows (%s)" % (k, ", ".join(sorted(MOD_KEYS))))
        base = conf.get("base")
        while base:
            bdir = os.path.join(mods_dir, str(base))
            if not os.path.isdir(bdir) or bdir in base_chain or len(base_chain) >= 4:
                r.error("mod.toml: base %r isn't a mod in %s (or goes round in a circle, or "
                        "more than four deep)" % (base, mods_dir))
                break
            base_chain.append(bdir)
            try:
                base = (read_toml(os.path.join(bdir, "mod.toml")) or {}).get("base") \
                    if os.path.isfile(os.path.join(bdir, "mod.toml")) else None
            except Exception:  # noqa: BLE001
                base = None
    roots += list(reversed(base_chain)) + [mod_dir]

    # data/
    data_dir = os.path.join(mod_dir, "data")
    game_files = {rel(p, args.game).lower() for p in files_under(os.path.join(args.game, "data"))}
    replaced = new = 0
    for p in files_under(data_dir):
        shown = rel(p, mod_dir)
        if shown.lower() in game_files:
            replaced += 1
            game_file = os.path.join(args.game, *shown.split("/"))
            if os.path.getsize(p) == os.path.getsize(game_file) and filecmp.cmp(p, game_file, shallow=False):
                r.note("%s: the same as the game's; it can go (tools/mod_pack.py leaves it out)" % shown)
        else:
            new += 1
            r.note("%s: a new file (the game has none at that path); only read if something "
                   "names it" % shown)
        ext = os.path.splitext(p)[1].lower()
        if ext == ".ast":
            check_archive(p, shown, r)
        elif ext == ".db":
            check_db(p, shown, r)
        elif ext == ".xml":
            check_xml(p, shown, r)

    textures = check_textures(mod_dir, roots, r)
    if not os.path.isdir(data_dir) and not os.path.isdir(os.path.join(mod_dir, "textures")):
        r.error("no data or textures folder: the mod changes nothing")
    if not args.quiet:
        summarize(mod_dir, roots)
    print("%s: %d game file%s replaced, %d new, %d texture%s replaced; %d error%s, %d note%s" % (
        mod_dir, replaced, "" if replaced == 1 else "s", new, textures, "" if textures == 1 else "s",
        r.errors, "" if r.errors == 1 else "s", r.notes, "" if r.notes == 1 else "s"))
    return 1 if r.errors else 0


if __name__ == "__main__":
    sys.exit(main())
