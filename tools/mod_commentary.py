#!/usr/bin/env python3
"""Commentary that says a mod's names: take tables for namesakes and renamed teams.

    python tools/mod_commentary.py check MOD [--takes] [--all]   what the commentary will say
    python tools/mod_commentary.py write MOD [--takes] [--all]   make it so: the mod's tables and SpeechIDs

The commentator names a player or a team by its `SpeechID` (bounce.db's player and team tables).
A line is a phrase bank plus a `playerID`, `teamID` or `tID_scoring_team` tag holding that number,
and data/xenon/audio/speech/sentence/commentary/graffitiruntime.xml lists, for each number, the
clips that carry it: `playerID_49_2` is Baron Davis's ten name clips. The game reads a mod's copy
of that file, and a table can be added at a number no clip has.

Each player's name was recorded about nine ways ("Davis!", "Here's Davis!", "to Davis",
"Davis with..."), and those takes say the last name alone, except the first take of "Davis
with...", which says the full name, and the extra takes some players have, which say the first
name or a nickname. A team's short lines (tip-off, up by, down by, won, lost, heating up, on
fire) come in a nickname take and a city take ("The Bobcats win the tip!", "Charlotte wins the
tip."); its intros say both.

So, from the mod's roster:
- a namesake gets a new SpeechID whose table holds only the takes that say his last name:
  Anthony Davis, on Baron Davis's clips, is "Davis" in every line he gets and never "Baron
  Davis with". A player with no clips whose last name a speaker shares (Moses Malone, Karl
  Malone's) gets that speaker's;
- a player named like a speaker but given other clips goes back to his own, unless the game
  itself has him so;
- a team on another team's clips gets the city takes of the team from its city and the
  nickname takes of the team with its nickname: the Charlotte Hornets get the Bobcats'
  "Charlotte" and New Orleans' "Hornets", and no intro, since those name the other team;
- everyone else is left as they are. `check` lists them with --all: most have no clip that
  says their name, so they stay silent or keep the clips the mod gave them.

What each clip says comes from tools/commentary_clips.tsv (every name clip, transcribed). New
player SpeechIDs are 392 to 500 (the game's own go up to 391), new team ones 69 and 71 to 100.
`write` saves the mod's graffitiruntime.xml (the game's, plus the new tables) and its bounce.db,
and running it again gives the same result: a player on a number this tool made counts as on
the clips its table holds. Nothing of the game's audio is copied: the tables only point at clips
in the player's own copy. tools/mod_import.py runs this on every PS3 mod it imports.
"""
import argparse
import csv
import difflib
import os
import re
import sys
import unicodedata

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import mod_check  # noqa: E402
import tdb  # noqa: E402

GRAFFITI = "data/xenon/audio/speech/sentence/commentary/graffitiruntime.xml"
BOUNCE = "data/xenon/database/bounce.db"
CATALOG = os.path.join(HERE, "commentary_clips.tsv")
NO_SPEECH = 511                                     # the mods' "no clips"
PLAYER_IDS = list(range(392, 501)) + list(range(0, 392))   # tried in this order; the field's range is 0-500
TEAM_IDS = [69] + list(range(71, 101))
PLAYER_TAGS = ("playerID",)
TEAM_TAGS = ("teamID", "tID_scoring_team")

TABLE = re.compile(r'[ \t]*<TagTable TagName="(\w+?)_(\d+)_(\d+)" numRefs="\d+" TagId="(\d+)" '
                   r'TagValue="(\d+)" NumTags="\d+">\s*(.*?)</TagTable>[ \t]*\r?\n', re.S)

# How the commentator says a city or a nickname, where bounce.db spells it otherwise.
CITY_SAID = {"lalakers": "losangeles", "laclippers": "losangeles", "la": "losangeles"}
NICK_SAID = {"sixers": "76ers", "sonics": "supersonics"}


def norm(s):
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if c.isalnum()).casefold()


def alike(a, b, ratio):
    a, b = norm(a), norm(b)
    if not a or not b:
        return False
    return a == b or (min(len(a), len(b)) >= 3 and difflib.SequenceMatcher(None, a, b).ratio() >= ratio)


def same_person(first, last, first2, last2):
    """Dwyane Wade and the game's Dwayne Wade, Alonzo Mourning and its Alonzo Mourninig."""
    return alike(last, last2, 0.85) and alike(first, first2, 0.8)


SUFFIX = re.compile(r"[\s,]+(jr|sr|ii|iii|iv)\.?$", re.I)


def last_name(last):
    """Porter, of Michael Porter Jr."""
    return SUFFIX.sub("", last.strip())


def real_name(first, last):
    """A first and a last name: not a mascot's one word, nor the game's NULL and Invalid rows."""
    f, l = norm(first), norm(last)
    return bool(f) and bool(l) and f != l and l not in ("null", "invalid") and f not in ("null", "invalid")


def city_key(city):
    n = norm(city)
    return CITY_SAID.get(n, n)


def nick_key(name):
    n = norm(name)
    return NICK_SAID.get(n, n)


def player_says(row):
    """last, first, full or nickname: what one player take says. The boss lines ("the Mailman!")
    and NK takes are nicknames, and "X with..." says the last name alone only in its second take
    (R2 re-recorded it): Whisper misses many a first name in the first ("Come alone with" for "Karl
    Malone with"). Otherwise Whisper's spelling decides when it heard the name, and a misheard one
    goes by its take (the first says the last name, extra ones a first name or a nickname), so
    any doubt leaves a take out."""
    says, take, phrase = row["says"], row["take"], row["phrase"]
    if phrase.endswith("_BOSS") or take.startswith("NK"):
        return "nickname"
    if phrase.startswith("PS_W_SUF") and take not in ("02", "R2"):
        return "first" if says == "first" else "full"
    if says in ("last", "first", "full"):
        return says
    if phrase.startswith("PS_W_SUF"):
        return "last"
    return "last" if take in ("01", "R1") else "first"


class Graffiti:
    """graffitiruntime.xml's tag tables: {(tag, value): {key: NumTags}} and where each one is."""

    def __init__(self, text):
        self.text = text
        self.tables = {}
        self.spans = []                  # (tag, value, NumTags, start, end, TagId)
        self.tag_ids = {}
        for m in TABLE.finditer(text):
            tag, value, n, tag_id = m.group(1), int(m.group(2)), int(m.group(3)), int(m.group(4))
            keys = [int(k) for k in re.findall(r'value="(\d+)"', m.group(6))]
            self.tables.setdefault((tag, value), {}).update((k, n) for k in keys)
            self.spans.append((tag, value, n, m.start(), m.end()))
            self.tag_ids[tag] = tag_id

    @classmethod
    def load(cls, path):
        with open(path, "rb") as f:
            return cls(f.read().decode("utf-8-sig"))

    def values(self, tag):
        return {v for (t, v) in self.tables if t == tag}

    def with_tables(self, new):
        """The file with new tables: {(tag, value): {key: NumTags}}, each table where its value
        sorts among its tag's."""
        if not new:
            return self.text
        eol = "\r\n" if "\r\n" in self.text else "\n"
        inserts = []
        for (tag, value), keys in sorted(new.items()):
            same = [s for s in self.spans if s[0] == tag]
            after = [s for s in same if s[1] > value]
            at = min(s[3] for s in after) if after else max(s[4] for s in same)
            text = ""
            for n in sorted(set(keys.values())):
                refs = sorted(k for k, kn in keys.items() if kn == n)
                text += ('      <TagTable TagName="%s_%d_%d" numRefs="%d" TagId="%d" TagValue="%d" NumTags="%d">%s'
                         % (tag, value, n, len(refs), self.tag_ids[tag], value, n, eol))
                text += "".join('        <DataRef value="%d" />%s' % (k, eol) for k in refs)
                text += "      </TagTable>" + eol
            inserts.append((at, text))
        out, last = [], 0
        for at, text in sorted(inserts, key=lambda x: x[0]):
            out += [self.text[last:at], text]
            last = at
        out.append(self.text[last:])
        text = "".join(out)
        count = text.count("<TagTable ")
        return re.sub(r'numTables="\d+"', 'numTables="%d"' % count, text, count=1)


class Catalog:
    def __init__(self, path=CATALOG):
        with open(path, encoding="utf-8", newline="") as f:
            self.rows = list(csv.DictReader(f, delimiter="\t"))
        self.by_key = {int(r["key"], 16): r for r in self.rows}
        self.by_sid = {}
        for r in self.rows:
            self.by_sid.setdefault((r["tag"], int(r["speech_id"])), []).append(r)

    def takes(self, tags, sid, game, keep):
        """[(tag, key, NumTags, row)] of the game's clips for sid whose row passes keep(row)."""
        out = []
        for tag in tags:
            have = game.tables.get((tag, sid), {})
            for r in self.by_sid.get((tag, sid), []):
                k = int(r["key"], 16)
                if k in have and keep(r):
                    out.append((tag, k, have[k], r))
        return out


class Plan:
    """What happens to each player and team."""

    def __init__(self):
        self.players = []                # (record, label, what, src, takes, new_sid)
        self.teams = []
        self.left = []                   # (record, label, why) for --all
        self.roots = []                  # the mod's layers, as mod_check.layers gives them
        self.below = None                # graffitiruntime.xml under the mod: the game's or a base mod's
        self.db = None                   # the mod's bounce.db
        self.db_path = None
        self.mine_path = None            # where the mod's graffitiruntime.xml goes
        self.own_file = False            # the mod has a graffitiruntime.xml this tool didn't make


def table_sources(graffiti, game, catalog, tags):
    """{(tag, value): speaker SpeechIDs} for the tables a previous run made (values the game lacks)."""
    out = {}
    for (tag, value), keys in graffiti.tables.items():
        if tag in tags and (tag, value) not in game.tables:
            sids = {int(catalog.by_key[k]["speech_id"]) for k in keys if k in catalog.by_key}
            if sids:
                out[value] = out.get(value, set()) | sids
    return out


def plan_players(db, game_db, game, catalog, made, plan):
    players = db.table("player")
    F = {n: players.field(n) for n in ("FirstName", "LastName", "SpeechID", "Deleted", "TeamId")}
    gp = game_db.table("player")
    G = {n: gp.field(n) for n in ("FirstName", "LastName", "SpeechID", "Deleted")}
    speakers = {}                         # SpeechID with clips -> [(first, last)], its first one first
    have = game.values("playerID")
    as_game = set()                       # (first, last, SpeechID) as the game has them: left alone
    for r in range(gp.nrecords):
        sid = gp.get(r, G["SpeechID"])
        as_game.add((norm(gp.get(r, G["FirstName"])), norm(gp.get(r, G["LastName"])), sid))
        if sid in have and not gp.get(r, G["Deleted"]):
            speakers.setdefault(sid, []).append((gp.get(r, G["FirstName"]).strip(), last_name(gp.get(r, G["LastName"]))))
    by_last = {}
    for sid, names in speakers.items():
        f, l = names[0]
        if real_name(f, l):
            by_last.setdefault(norm(l), []).append(sid)
    teams = db.table("team")

    def label(r):
        name = ("%s %s" % (players.get(r, F["FirstName"]).strip(), players.get(r, F["LastName"]).strip())).strip()
        return "%s (%s)" % (name, mod_check.team_label(teams, players.get(r, F["TeamId"])))

    def speaker(sid):
        return "%s %s" % speakers[sid][0]

    groups = {}
    for r in range(players.nrecords):
        if players.get(r, F["Deleted"]):
            continue
        first, last = players.get(r, F["FirstName"]).strip(), last_name(players.get(r, F["LastName"]))
        sid = players.get(r, F["SpeechID"])
        if not real_name(first, last) or (norm(first), norm(players.get(r, F["LastName"])), sid) in as_game:
            continue
        own = sorted(s for s, names in speakers.items() if any(same_person(first, last, f, l) for f, l in names))
        if own:
            if sid not in own:
                plan.players.append((r, label(r), "own", [own[0]], [], own[0]))
            continue
        current = {sid} if sid in speakers else made.get(sid, set())
        namesakes = by_last.get(norm(last), [])
        src = sorted(current & set(namesakes)) or sorted(namesakes)
        takes = [t for s in src for t in catalog.takes(PLAYER_TAGS, s, game, lambda row: player_says(row) == "last")]
        if not takes:
            if sid in made:   # a table this tool made, which no longer fits: no clips rather than a wrong name
                plan.players.append((r, label(r), "silent", [], [], NO_SPEECH))
            elif current:
                plan.left.append((r, label(r), "says %s's name" % " and ".join(speaker(s) for s in sorted(current))))
            else:
                plan.left.append((r, label(r), "no clip says %s" % last))
            continue
        why = "on %s's clips" % speaker(sid) if sid in speakers else "no clips of his own"
        plan.players.append((r, label(r), why, src, takes, None))
        groups.setdefault(tuple(src), []).append(len(plan.players) - 1)
    return groups, speaker


def plan_teams(db, game_db, game, catalog, made, plan):
    teams = db.table("team")
    F = {n: teams.field(n) for n in ("City", "Name", "SpeechID", "ID")}
    gt = game_db.table("team")
    have = game.values("teamID") | game.values("tID_scoring_team")
    speakers = {}
    as_game = set()
    for r in range(gt.nrecords):
        sid, name = gt.get(r, gt.field("SpeechID")), gt.get(r, gt.field("Name")).strip()
        as_game.add((norm(gt.get(r, gt.field("City"))), norm(name), sid))
        if sid in have and name and name.upper() != "INVALID":
            speakers.setdefault(sid, []).append((gt.get(r, gt.field("City")).strip(), name))

    def speaker(sid):
        return ("%s %s" % speakers[sid][0]).strip()

    groups = {}
    for r in range(teams.nrecords):
        city, name = teams.get(r, F["City"]).strip(), teams.get(r, F["Name"]).strip()
        sid = teams.get(r, F["SpeechID"])
        if not name or name.upper() == "INVALID" or (norm(city), norm(name), sid) in as_game:
            continue
        label = ("%s %s" % (city, name)).strip() if norm(name) not in norm(city) else city
        own = sorted(s for s, names in speakers.items()
                     if any(city_key(city) == city_key(c) and nick_key(name) == nick_key(n) for c, n in names))
        if own:
            if sid not in own:
                plan.teams.append((r, label, "own", [own[0]], [], own[0]))
            continue
        current = {sid} if sid in speakers else made.get(sid, set())
        by_city = sorted(s for s, names in speakers.items() if city and any(city_key(c) == city_key(city) for c, _ in names))
        by_nick = sorted(s for s, names in speakers.items() if any(nick_key(n) == nick_key(name) for _, n in names))
        c_src = (sorted(current & set(by_city)) or by_city)[:1]
        n_src = (sorted(current & set(by_nick)) or by_nick)[:1]
        c_takes = [t for s in c_src for t in catalog.takes(TEAM_TAGS, s, game, lambda row: row["says"] == "city")]
        n_takes = [t for s in n_src for t in catalog.takes(TEAM_TAGS, s, game, lambda row: row["says"] == "nickname")]
        c_src, n_src = (c_src if c_takes else []), (n_src if n_takes else [])
        takes = c_takes + n_takes
        if not takes:
            if sid in made:   # teams have no "none": a number with no table says nothing
                plan.teams.append((r, label, "silent", [], [], None))
                groups.setdefault(("silent",), []).append(len(plan.teams) - 1)
            elif current:
                plan.left.append((r, label, "says %s" % " and ".join(speaker(s) for s in sorted(current))))
            else:
                plan.left.append((r, label, "no clip says %s or %s" % (city or "-", name)))
            continue
        parts = []
        if c_src:
            parts.append('"%s" from the %s' % (city, speaker(c_src[0])))
        if n_src:
            parts.append('"%s" from the %s' % (name, speaker(n_src[0])))
        plan.teams.append((r, label, ", ".join(parts), c_src + n_src, takes, None))
        groups.setdefault((tuple(c_src), tuple(n_src)), []).append(len(plan.teams) - 1)
    return groups


def assign(groups, entries, pool, used):
    """Gives each group of plan entries one new SpeechID from pool, skipping used ones."""
    free = (i for i in pool if i not in used)
    for _, idx in sorted(groups.items(), key=lambda g: min(entries[i][0] for i in g[1])):
        try:
            new = next(free)
        except StopIteration:
            raise ValueError("out of free SpeechIDs")
        for i in idx:
            entries[i] = entries[i][:5] + (new,)


def make_plan(mod_dir, game_dir, catalog=None):
    catalog = catalog if isinstance(catalog, Catalog) else Catalog(catalog or CATALOG)
    roots = mod_check.layers(mod_dir, game_dir)
    game = Graffiti.load(os.path.join(game_dir, *GRAFFITI.split("/")))
    below = Graffiti.load(mod_check.layered(roots[:-1], GRAFFITI))
    mine_path = os.path.join(roots[-1], *GRAFFITI.split("/"))
    mine = Graffiti.load(mine_path) if os.path.isfile(mine_path) else below
    game_db = tdb.Database.load(os.path.join(game_dir, *BOUNCE.split("/")))
    db_path = mod_check.layered(roots, BOUNCE)
    db = tdb.Database.load(db_path, game_db.meta.path)   # the names from the game it was given
    plan = Plan()
    made_p = table_sources(mine, game, catalog, PLAYER_TAGS)
    made_t = table_sources(mine, game, catalog, TEAM_TAGS)
    groups_p, _ = plan_players(db, game_db, game, catalog, made_p, plan)
    groups_t = plan_teams(db, game_db, game, catalog, made_t, plan)

    players, teams = db.table("player"), db.table("team")
    moving_p = {e[0] for e in plan.players}
    moving_t = {e[0] for e in plan.teams}
    used_p = game.values("playerID") | {players.get(r, players.field("SpeechID")) for r in range(players.nrecords)
                                        if r not in moving_p}
    used_t = (game.values("teamID") | game.values("tID_scoring_team")
              | {teams.get(r, teams.field("SpeechID")) for r in range(teams.nrecords) if r not in moving_t})
    assign(groups_p, plan.players, PLAYER_IDS, used_p)
    assign(groups_t, plan.teams, TEAM_IDS, used_t)
    plan.roots, plan.below, plan.db, plan.db_path, plan.mine_path = roots, below, db, db_path, mine_path
    # A copy this tool wrote is the one under the mod plus tables at new values; anything else is
    # the mod maker's own, which write() leaves alone.
    extra = {tv: keys for tv, keys in mine.tables.items() if tv not in below.tables}
    plan.own_file = mine is not below and below.with_tables(extra) != mine.text
    return plan


def report(plan, takes=False, everyone=False, out=print):
    for title, entries in (("Players", plan.players), ("Teams", plan.teams)):
        if not entries:
            continue
        out("%s:" % title)
        for r, label, why, src, tk, new in sorted(entries, key=lambda e: e[1].lower()):
            if why == "own":
                out("  %s: back on his own clips, SpeechID %d" % (label, new) if title == "Players"
                    else "  %s: back on its own clips, SpeechID %d" % (label, new))
            elif why == "silent":
                out("  %s: no clips fit any more, so none (SpeechID %d)" % (label, new))
            else:
                out("  %s: %s -> SpeechID %d, %d takes" % (label, why, new, len(tk)))
            if takes:
                for tag, k, _n, row in tk:
                    out("      %-26s %s" % (row["clip"], row["transcript"]))
    if everyone and plan.left:
        out("Left as they are:")
        for r, label, why in sorted(plan.left, key=lambda e: e[1].lower()):
            out("  %s: %s" % (label, why))
    if plan.own_file:
        out("The mod has a graffitiruntime.xml of its own, so write changes nothing: %s" % plan.mine_path)
    out("%d players and %d teams get new commentary; %d left as they are"
        % (len(plan.players), len(plan.teams), len(plan.left)))


def write(plan):
    """Saves the mod's graffitiruntime.xml and bounce.db. Returns the files written."""
    if plan.own_file:
        raise ValueError("the mod has a graffitiruntime.xml of its own (%s), which this tool doesn't change"
                         % plan.mine_path)
    written = []
    new = {}
    for entries, tags in ((plan.players, PLAYER_TAGS), (plan.teams, TEAM_TAGS)):
        for r, label, why, src, tk, sid in entries:
            for tag, k, n, _row in tk:
                new.setdefault((tag, sid), {})[k] = n
    text = plan.below.with_tables(new)
    if new:
        os.makedirs(os.path.dirname(plan.mine_path), exist_ok=True)
        with open(plan.mine_path, "wb") as f:
            f.write(b"\xef\xbb\xbf" + text.encode("utf-8"))
        written.append(plan.mine_path)
    elif os.path.isfile(plan.mine_path) and plan.mine_path != mod_check.layered(plan.roots[:-1], GRAFFITI):
        os.remove(plan.mine_path)        # nothing to add: the game's own (or the base mod's) does
    changed = False
    for table, entries in ((plan.db.table("player"), plan.players), (plan.db.table("team"), plan.teams)):
        f = table.field("SpeechID")
        for r, label, why, src, tk, sid in entries:
            if table.get(r, f) != sid:
                table.set(r, f, sid)
                changed = True
    if changed:
        path = os.path.join(plan.roots[-1], *BOUNCE.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        plan.db.save(path)
        written.append(path)
    return written


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("cmd", choices=("check", "write"), help="check: say what would change; write: change it")
    ap.add_argument("mod", help="the mod (a folder, or a name in mods/)")
    ap.add_argument("--game", default=mod_check.default_game(), help="the extracted game's folder")
    ap.add_argument("--takes", action="store_true", help="list each take a new table holds, with what it says")
    ap.add_argument("--all", action="store_true", help="also list the players and teams left as they are")
    ap.add_argument("--catalog", default=CATALOG, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    mod_dir = mod_check.find_mod_dir(args.mod)
    if not mod_dir:
        raise SystemExit("no mod %s (a folder, or a name in mods/)" % args.mod)
    if not os.path.isfile(os.path.join(args.game, *GRAFFITI.split("/"))):
        raise SystemExit("%s isn't the extracted game (no %s); --game says where it is" % (args.game, GRAFFITI))
    try:
        plan = make_plan(mod_dir, args.game, args.catalog)
        report(plan, args.takes, args.all)
        if args.cmd == "write":
            for p in write(plan):
                print("wrote %s" % p)
    except ValueError as ex:
        raise SystemExit(str(ex))
    return 0


if __name__ == "__main__":
    sys.exit(main())
