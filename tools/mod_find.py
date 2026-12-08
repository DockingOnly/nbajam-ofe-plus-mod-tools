#!/usr/bin/env python3
"""Find anything in the game by a word: textures, looks, players and teams, text, files.

    python tools/mod_find.py kobe
    python tools/mod_find.py "on fire" --only text
    python tools/mod_find.py dal_current --mod 2020s

Looks through, in order:
- textures: every texture in the archives, by the name a mod's textures/ folder replaces it by,
  with its size and the archive it's in (`tools/xenos_tex.py export ARCHIVE --only NAME` writes
  it as a PNG);
- looks: the attribute database's entries (attribdb_big.ast), by class and name
  (`tools/attribdb.py get`);
- records: bounce.db's records whose text has the word (players, teams, store items, Road
  Trip), with the fields that matched (`tools/tdb.py get`; players: `tools/mod_player.py show`);
- text: the game's strings (eng_us.db), by id or text (`tools/tdb.py set ... LanguageStrings`);
- files: the game's files whose path has the word.

Case doesn't matter. --mod MOD looks through a mod as the game reads it (its files over its
base's over the game's). Each kind shows its first 25 hits; --all shows every one.
"""
import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import mod_check  # noqa: E402

KINDS = ("textures", "looks", "records", "text", "files")
LIMIT = 25


def find_textures(roots, word):
    import xenos_tex
    hits = []
    loose = mod_check.loose_textures(roots)
    for _rel, path in mod_check.archives(roots).items():
        try:
            for e, data, name in xenos_tex.archive_textures(path):
                if word in name or word in (e.name or "").lower():
                    x = xenos_tex.Xpr2(data)
                    hits.append("%-40s %5dx%-5d %-5s %s%s" % (
                        name, x.width, x.height, x.fmt or "", rel_of(path, roots),
                        "; replaced by " + rel_of(loose[name], roots) if name in loose else ""))
        except Exception:  # noqa: BLE001 - mod_check.py reports unreadable archives
            pass
    return sorted(hits)


def find_looks(roots, word):
    import attribdb
    path = mod_check.layered(roots, "data/xenon/bigs/attribdb_big.ast")
    if not path:
        return []
    _a, vault, names = attribdb.load(path)
    hits = []
    for c in vault.collections:
        cls, col = names.cls(c.cls.key), names.collection(c.key)
        if word in col.lower() or word in cls.lower():
            hits.append("%s/%s" % (cls, col))
    return sorted(hits, key=str.lower)


def text_fields(t):
    import tdb
    return [f for f in t.fields if f.type in tdb.COMPRESSED or f.type == tdb.T_TEXT]


def find_records(roots, word):
    import tdb
    path = mod_check.layered(roots, "data/xenon/database/bounce.db")
    if not path:
        return []
    db = tdb.Database.load(path)
    hits = []
    for t in db.tables:
        fields = text_fields(t)
        for r in range(t.nrecords):
            matched = [(f, t.get(r, f)) for f in fields if word in t.get(r, f).lower()]
            if not matched:
                continue
            what = "  ".join("%s=%s" % (f.label, v) for f, v in matched)
            if t.label == "player":
                what = "%s %s  %s" % (t.get(r, t.field("FirstName")), t.get(r, t.field("LastName")), what)
            hits.append("%-18s %4d  %s" % (t.label, r, what))
    return hits


def find_text(roots, word):
    import tdb
    path = mod_check.layered(roots, "data/xenon/loc/eng_us.db")
    if not path:
        return []
    db = tdb.Database.load(path)
    t = db.table(tdb.STRINGS_TABLE)
    fid, ftext = t.field(tdb.F_STRINGID), t.field(tdb.F_SOURCETEXT)
    hits = []
    for r in range(t.nrecords):
        sid, text = t.get(r, fid), t.get(r, ftext)
        if word in sid.lower() or word in text.lower():
            hits.append("%-40s %s" % (sid, text.replace("\n", "\\n")))
    return hits


def find_files(roots, word):
    seen = {}
    for root in roots:
        for p in mod_check.files_under(os.path.join(root, "data")):
            rel = os.path.relpath(p, root).replace("\\", "/")
            if word in rel.lower():
                seen[rel.lower()] = "%-70s %s" % (rel, "the game" if root == roots[0] else
                                                   "the mod " + os.path.basename(root))
    return [seen[k] for k in sorted(seen)]


def rel_of(path, roots):
    for root in reversed(roots):
        if path.lower().startswith(root.lower() + os.sep):
            rel = os.path.relpath(path, root).replace("\\", "/")
            return rel if root == roots[0] else "%s (the mod %s)" % (rel, os.path.basename(root))
    return path


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("word", nargs="+", help="what to look for (several words: that phrase)")
    ap.add_argument("--only", nargs="+", choices=KINDS, help="only these kinds")
    ap.add_argument("--all", action="store_true", help="every hit, not the first %d of each kind" % LIMIT)
    ap.add_argument("--mod", help="look through this mod (a folder, or a name in mods/) over the game")
    ap.add_argument("--game", default=mod_check.default_game(), help="the extracted game's folder")
    args = ap.parse_args(argv)
    word = " ".join(args.word).lower()
    if not os.path.isdir(os.path.join(args.game, "data", "xenon")):
        raise SystemExit("%s isn't the extracted game (no data/xenon); --game says where it is" % args.game)
    mod_dir = None
    if args.mod:
        mod_dir = mod_check.find_mod_dir(args.mod)
        if not mod_dir:
            raise SystemExit("no mod %s (a folder, or a name in mods/)" % args.mod)
    roots = mod_check.layers(mod_dir, args.game)
    finders = {"textures": find_textures, "looks": find_looks, "records": find_records,
               "text": find_text, "files": find_files}
    total = 0
    for kind in args.only or KINDS:
        hits = finders[kind](roots, word)
        total += len(hits)
        if not hits:
            continue
        print("%s (%d):" % (kind, len(hits)))
        for h in hits if args.all else hits[:LIMIT]:
            print("  " + h)
        if not args.all and len(hits) > LIMIT:
            print("  ... %d more (--all, or --only %s)" % (len(hits) - LIMIT, kind))
        print()
    if not total:
        print("nothing has %r" % word)
    return 0 if total else 1


if __name__ == "__main__":
    sys.exit(main())
