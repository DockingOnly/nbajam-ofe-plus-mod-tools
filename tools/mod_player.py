#!/usr/bin/env python3
"""One player in one place: his roster record, his looks and the textures he wears.

    python tools/mod_player.py list [TEXT] [--team ATL]       players, their team and looks key
    python tools/mod_player.py show "Kobe Bryant"             everything about one player
    python tools/mod_player.py export "Kobe Bryant" [-o DIR]  his textures as PNGs, named for textures/

A player is named as "First Last", part of it ("Bryant"), his looks key (kobe_bryant) or his
record number (53); --team DAL picks one of several of that name. --mod MOD reads a mod as the game would: its files over its base's over the
game's, and its textures/ folder.

Where it all is:
- bounce.db's `player` table: name, team, number, height, ratings, and `AttribKey`, the name of
  his entry in the attribute database (tools/tdb.py changes these);
- attribdb_big.ast's `ge_gen3player` entry of that name: body, head and jersey meshes, head size,
  and his uniforms, an away and a home texture pack (tools/attribdb.py changes these). The entry
  ending in `_r` is his reflection on the floor;
- the textures the packs name (his face and skin, his team's jersey, his shoes), in
  ge_player_big.ast: a .png or .dds of that name in a mod's textures/ folder replaces one.

Several players can share one looks key (the PS3 mods' new players borrow an existing player's
looks), and a team's players share its jersey: `show` says who else wears what, since changing
it changes them all.
"""
import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import attribdb  # noqa: E402
import mod_check  # noqa: E402
import tdb  # noqa: E402
import xenos_tex  # noqa: E402

BOUNCE = "data/xenon/database/bounce.db"
ATTRIB = "data/xenon/bigs/attribdb_big.ast"
PACK_FIELDS = ("Head", "Body", "Jersey", "Shoes")   # Head_Rim is one mask for everyone
LOOK_FIELDS = ("Body", "Head", "Jersey", "Shoes", "HeadScale")


class Game:
    """The game's files through a mod's layers."""

    def __init__(self, game, mod=None):
        self.mod_dir = None
        if mod:
            self.mod_dir = mod_check.find_mod_dir(mod)
            if not self.mod_dir:
                raise SystemExit("no mod %s (a folder, or a name in mods/)" % mod)
        if not os.path.isdir(os.path.join(game, "data", "xenon")):
            raise SystemExit("%s isn't the extracted game (no data/xenon); --game says where it is" % game)
        self.roots = mod_check.layers(self.mod_dir, game)
        self.bounce_path = mod_check.layered(self.roots, BOUNCE)
        self.db = tdb.Database.load(self.bounce_path)
        self.players = self.db.table("player")
        self.teams = self.db.table("team")
        self._vault = None
        self._wearers = None
        self._textures = None

    def where(self, path):
        for root in reversed(self.roots[1:]):
            if path.lower().startswith(root.lower() + os.sep):
                return "the mod %s" % os.path.basename(root)
        return "the game"

    # -- bounce.db

    def get(self, r, field):
        return self.players.get(r, self.players.field(field))

    def name(self, r):
        return ("%s %s" % (self.get(r, "FirstName"), self.get(r, "LastName"))).strip()

    def team(self, team_id):
        t = self.teams
        for r in range(t.nrecords):
            if t.get(r, t.field("ID")) == team_id:
                return r
        return None

    def team_name(self, team_id):
        r = self.team(team_id)
        if r is None:
            return "team %s" % team_id
        t = self.teams
        city, name = t.get(r, t.field("City")).strip(), t.get(r, t.field("Name")).strip()
        return city if name.lower() in city.lower() else ("%s %s" % (city, name)).strip()   # "LA Lakers"

    def team_abbr(self, team_id):
        r = self.team(team_id)
        return self.teams.get(r, self.teams.field("Abbreviation")) if r is not None else "?"

    def live(self):
        return [r for r in range(self.players.nrecords) if not self.get(r, "Deleted")]

    def find(self, text):
        """The records named by text: a number, a looks key, a full name, else part of a name."""
        t = text.strip()
        live = self.live()
        if t.isdigit() and int(t) < self.players.nrecords:
            return [int(t)]
        low = t.lower()
        for test in (lambda r: self.get(r, "AttribKey").lower() == low,
                     lambda r: self.name(r).lower() == low,
                     lambda r: low in self.name(r).lower()):
            hits = [r for r in live if test(r)]
            if hits:
                return hits
        return []

    def on_team(self, r, team):
        """True when player r's team is team: its abbreviation (ATL), name (Hawks), city
        (Atlanta) or both (Atlanta Hawks)."""
        tid = self.get(r, "TeamId")
        names = {self.team_abbr(tid), self.team_name(tid)}
        t, row = self.teams, self.team(tid)
        if row is not None:
            names |= {t.get(row, t.field("City")).strip(), t.get(row, t.field("Name")).strip()}
        return team.strip().lower() in {n.lower() for n in names}

    def one(self, text, team=None):
        hits = self.find(text)
        if team:
            hits = [r for r in hits if self.on_team(r, team)]
        if not hits:
            raise SystemExit("no player %r%s (`list` shows them)" % (text, " on %s" % team if team else ""))
        if len(hits) > 1:
            print("%r names %d players; say which (by full name, looks key or number, or with --team):"
                  % (text, len(hits)))
            for r in hits:
                print("  %4d  %-26s %-4s %s" % (r, self.name(r), self.team_abbr(self.get(r, "TeamId")),
                                               self.get(r, "AttribKey")))
            raise SystemExit(1)
        return hits[0]

    # -- attribdb_big.ast

    @property
    def vault(self):
        if self._vault is None:
            self.attrib_path = mod_check.layered(self.roots, ATTRIB)
            _a, self._vault, self.names = attribdb.load(self.attrib_path)
            self.player_cls = attribdb.find_class(self._vault, "ge_gen3player")
        return self._vault

    def collection(self, key):
        try:
            return attribdb.find_collection(self.vault, self.player_cls, key)
        except ValueError:
            return None

    def value(self, col, field):
        f = attribdb.find_field(col.cls, field)
        v, _from = attribdb.value_of(self.vault, col, f)
        return f, v

    def show(self, col, field):
        f, v = self.value(col, field)
        return attribdb.show_value(self.vault, self.names, f, v)

    def ref(self, value):
        """The collection a RefSpec value points to, or None."""
        if not value or not value[1]:
            return None
        cls = self.vault.classes.get(value[0])
        return cls.by_collection.get(value[1]) if cls else None

    def packs(self, col):
        """[(label, {field: texture name})] for a ge_gen3player collection's uniforms."""
        _f, v = self.value(col, "TexturePackCollection")
        tpc = self.ref(v)
        if tpc is None:
            return []
        _f, items = self.value(tpc, "Items")
        _f, ls = self.value(tpc, "LabelSet")
        labels = []
        lsc = self.ref(ls)
        if lsc is not None:
            f, lab = self.value(lsc, "Labels")
            labels = [attribdb.show_one(self.vault, self.names, f, x) for x in (lab or [])]
        out = []
        for i, item in enumerate(items or []):
            pack = self.ref(item)
            if pack is None:
                continue
            textures = {}
            for field in PACK_FIELDS:
                try:
                    _f, tv = self.value(pack, field)
                except ValueError:
                    continue
                tex = self.ref(tv)
                if tex is None:
                    continue
                textures[field] = self.texture_name(tex)
            out.append((labels[i] if i < len(labels) else "uniform %d" % (i + 1), textures))
        return out

    def texture_name(self, tex_col):
        f, v = self.value(tex_col, "FileRef")
        text = attribdb.show_value(self.vault, self.names, f, v)
        if text.startswith("0x") and isinstance(v, int):
            # A name the tool didn't know: try the textures' own names.
            for name in self.textures:
                if attribdb.vlt_hash(name) == v:
                    return name
        return text.lower()

    def wearers(self):
        """{texture name: set of looks keys whose uniforms use it}."""
        if self._wearers is None:
            self._wearers = {}
            for col in self.player_cls.collections:
                key = self.names.collection(col.key)
                if key.endswith("_r"):
                    continue
                for _label, textures in self.packs(col):
                    for name in textures.values():
                        self._wearers.setdefault(name, set()).add(key)
        return self._wearers

    # -- textures

    @property
    def textures(self):
        """{name: (archive, entry)} for the in-game archives (data/xenon/bigs)."""
        if self._textures is None:
            self._textures = mod_check.texture_index(self.roots, "xenon/bigs/*.ast")
        return self._textures

    def loose(self):
        return mod_check.loose_textures(self.roots)


def feet(inches):
    return "%d'%d\"" % (inches // 12, inches % 12) if isinstance(inches, int) and inches > 0 else "?"


def cmd_list(g, args):
    rows = [r for r in (g.find(args.text) if args.text else g.live())
            if not args.team or g.on_team(r, args.team)]
    for r in rows:
        tid = g.get(r, "TeamId")
        print("%4d  %-26s %-4s #%-3s %s" % (r, g.name(r), g.team_abbr(tid), g.get(r, "JerseyNum"),
                                          g.get(r, "AttribKey")))
    print("(%d player%s in %s)" % (len(rows), "" if len(rows) == 1 else "s", g.bounce_path), file=sys.stderr)
    return 0 if rows else 1


def cmd_show(g, args):
    r = g.one(args.player, args.team)
    tid = g.get(r, "TeamId")
    key = g.get(r, "AttribKey")
    print("%s, #%s, %s (player %d in %s, from %s)" % (g.name(r), g.get(r, "JerseyNum"), g.team_name(tid), r,
                                                      os.path.basename(g.bounce_path), g.where(g.bounce_path)))
    born = "%s-%02d-%02d" % (g.get(r, "BirthYear"), g.get(r, "BirthMonth"), g.get(r, "BirthDay"))
    print("  %s, %s lb, born %s, %s-handed%s" % (feet(g.get(r, "Height")), g.get(r, "Weight"), born,
                                                 g.get(r, "Handedness"), "" if g.get(r, "Unlocked") else ", locked"))
    ratings = sorted((f.label[len("Rating_"):], g.players.get(r, f)) for f in g.players.fields
                     if f.label.startswith("Rating_") and f.label != "Rating_Overall")
    print("  ratings: " + ", ".join("%s %s" % (n.replace("_", " "), v) for n, v in ratings)
          + "; overall %s" % g.get(r, "Rating_Overall"))
    sharing = [o for o in g.live() if o != r and g.get(o, "AttribKey").lower() == key.lower()]
    if sharing:
        names = []
        for o in sharing:
            n = g.name(o)
            names += [] if n in names else [n]
        print("  his looks are also %s's (%d record%s): changing them changes theirs" % (
            ", ".join(names), len(sharing), "" if len(sharing) == 1 else "s"))

    col = g.collection(key)
    if col is None:
        print("  looks: no ge_gen3player/%s in %s" % (key, os.path.basename(g.attrib_path)))
        return 1
    print("\n  looks: ge_gen3player/%s in %s, from %s" % (key, os.path.basename(g.attrib_path), g.where(g.attrib_path)))
    for field in LOOK_FIELDS:
        try:
            text = g.show(col, field)
        except ValueError:
            continue
        print("    %-10s %s" % (field, text.split("/", 1)[-1]))
    if g.collection(key + "_r") is not None:
        print("    (his reflection on the floor is ge_gen3player/%s_r: give it the same changes)" % key)

    loose = g.loose()
    wearers = g.wearers()
    packs = g.packs(col)
    arcs = sorted({(os.path.basename(g.textures[n][0]), g.where(g.textures[n][0]))
                   for _l, tx in packs for n in tx.values() if n in g.textures})
    print("\n  textures, from %s (a mod's textures/NAME.png or .dds replaces one):" % "; ".join(
        "%s in %s" % a for a in arcs))
    for label, textures in packs:
        print("    %s:" % label)
        for field, name in textures.items():
            others = len(wearers.get(name, ())) - 1
            notes = []
            if name in loose:
                notes.append("replaced by %s" % os.path.relpath(loose[name], os.path.dirname(g.roots[-1])))
            elif name not in g.textures:
                notes.append("not in the game's archives")
            if others > 0:
                notes.append("worn by %d other%s" % (others, "" if others == 1 else "s"))
            print("      %-7s %-34s %s" % (field, name, "; ".join(notes)))
    print("\n  change him: tools/tdb.py set %s player %d FIELD=VALUE ...;" % (BOUNCE, r))
    print("              tools/attribdb.py set %s ge_gen3player %s FIELD=VALUE ..." % (ATTRIB, key))
    return 0


def cmd_export(g, args):
    r = g.one(args.player, args.team)
    key = g.get(r, "AttribKey")
    col = g.collection(key)
    if col is None:
        raise SystemExit("no ge_gen3player/%s in %s" % (key, g.attrib_path))
    want = {f.lower() for f in args.only} if args.only else None
    names = []
    for _label, textures in g.packs(col):
        for field, name in textures.items():
            if (want is None or field.lower() in want) and name not in names:
                names.append(name)
    out_dir = args.out or key
    loose = g.loose()
    wearers = g.wearers()
    for name in names:
        out = os.path.join(out_dir, name + ".png")
        if name in loose:
            src = loose[name]
            if src.lower().endswith(".png"):
                os.makedirs(out_dir, exist_ok=True)
                with open(src, "rb") as f, open(out, "wb") as o:
                    o.write(f.read())
            else:
                with open(src, "rb") as f:
                    xenos_tex.write_texture_png(xenos_tex.read_ps3(f.read()), out)
            whence = os.path.basename(src)
        elif name in g.textures:
            arc, entry = g.textures[name]
            import bgfa
            data = bgfa.Archive.load(arc).find(entry).data
            xenos_tex.write_texture_png(xenos_tex.read_xpr2(data), out)
            whence = "%s in %s" % (entry, os.path.basename(arc))
        else:
            print("skip %s: no texture of that name in the archives" % name)
            continue
        others = len(wearers.get(name, ())) - 1
        print("%s  (from %s%s)" % (out, whence, "; %d other player%s wear%s it" % (
            others, "" if others == 1 else "s", "s" if others == 1 else "") if others > 0 else ""))
    print("Edit them, then save each as textures/<the same name>.png (or .dds) in your mod.")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("--mod", help="read this mod (a folder, or a name in mods/) over the game")
    ap.add_argument("--game", default=mod_check.default_game(), help="the extracted game's folder")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("list", help="players, their team and looks key")
    p.add_argument("text", nargs="?", help="only those whose name has this")
    p.add_argument("--team", help="only this team's (ATL, or Hawks)")
    p.set_defaults(func=cmd_list)
    p = sub.add_parser("show", help="everything about one player")
    p.add_argument("player")
    p.add_argument("--team", help="the one on this team, when several have that name")
    p.set_defaults(func=cmd_show)
    p = sub.add_parser("export", help="his textures as PNGs, named for a mod's textures/ folder")
    p.add_argument("player")
    p.add_argument("--team", help="the one on this team, when several have that name")
    p.add_argument("-o", "--out", help="folder for the PNGs (default: his looks key)")
    p.add_argument("--only", nargs="+", metavar="KIND", help="only these: Head, Body, Jersey, Shoes")
    p.set_defaults(func=cmd_export)
    for p in sub.choices.values():   # --mod and --game after the command work too
        p.add_argument("--mod", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
        p.add_argument("--game", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    try:
        return args.func(Game(args.game, args.mod), args)
    except (KeyError, ValueError) as ex:
        raise SystemExit(str(ex).strip("'\""))


if __name__ == "__main__":
    sys.exit(main())
