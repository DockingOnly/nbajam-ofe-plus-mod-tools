<h1 align="center">NBA Jam OFE+ Mod Tools</h1>

<p align="center">
  <b>Make your own mods for <a href="https://github.com/DockingOnly/nbajam-ofe-plus">NBA Jam OFE+</a>,</b>
  NBA JAM: On Fire Edition running natively on Windows.<br>
  Rosters, ratings, the game's text, textures and how every player looks,<br>
  plus the importer that brings the PlayStation 3 mods over.
</p>

<p align="center">
  <a href="https://github.com/DockingOnly/nbajam-ofe-plus-mod-tools/releases/latest"><img alt="Latest release" src="https://img.shields.io/github/v/release/DockingOnly/nbajam-ofe-plus-mod-tools?style=for-the-badge&color=e8541c&label=download"></a>
  <img alt="Python 3.11 or later" src="https://img.shields.io/badge/python-3.11%2B-f5b400?style=for-the-badge">
  <a href="LICENSE"><img alt="PolyForm Strict licence" src="https://img.shields.io/badge/license-PolyForm_Strict-444?style=for-the-badge"></a>
</p>

> [!IMPORTANT]
> **No game files are included.** The tools work on the files of your own NBA Jam OFE+, built
> from your own copy of the Xbox Live Arcade game. This is an unofficial fan project, not
> affiliated with or endorsed by Electronic Arts, the NBA or Microsoft.

## What's in it

| Tool | What it's for |
|---|---|
| 🏀 **`tdb.py`** | Teams, players, ratings, the Jam Store, Road Trip and Remix (`bounce.db`), and the game's text (`eng_us.db`): EA's TDB databases, read and written |
| 🧍 **`attribdb.py`** | How each player looks: body, head size, jersey cut, shoes and uniforms, plus each team's accessory colours and jersey lettering (`attribdb_big.ast`, EA's attribute database) |
| 🎨 **`xenos_tex.py`** | Textures: export to PNG under the names the game replaces them by, turn a PNG into a DDS, or import one back into an archive in the Xbox 360's own formats |
| 📦 **`bgfa.py`** | The game's `.ast` archives: list, extract and rebuild them (`refpack.py` does EA's RefPack compression for it) |
| 🔎 **`mod_find.py`** | Finds a word anywhere: textures, players and teams, the game's text, how players look, file names |
| 🧍‍♂️ **`mod_player.py`** | One player in one place: his record, his looks and the textures he wears, and who else wears them; exports his textures to edit |
| ✅ **`mod_check.py`** | Checks a mod before you play it (files the game can't read, textures named after no texture, a `base` that isn't there) and sums up what it changes |
| 🎙️ **`mod_commentary.py`** | Makes the commentary say your roster's names where the game's clips can: a player who shares a last name with one the game has, and a team renamed or moved to a new city |
| 🎁 **`mod_pack.py`** | Packs your mod into one zip to share: players add it with the launcher's Add a mod |
| 🧩 **`mod_import.py`** | Turns a PS3 mod (johnz1's 1990s, 2020s and Legends editions) into an OFE+ mod; the launcher's Add a mod runs it, and `ps3_pkg.py` reads the PS3 packages for it |

Plain Python, standard library only. Every tool lists its commands with `--help`, and the top of
each file describes the format it reads.

## Get started

1. **Have NBA Jam OFE+ built** from your copy of the game
   ([how](https://github.com/DockingOnly/nbajam-ofe-plus#get-started)).
2. **Download** the [latest mod tools](https://github.com/DockingOnly/nbajam-ofe-plus-mod-tools/releases/latest)
   and unzip them into your NBA Jam OFE+ folder, the one with `nbajam.exe`. They go in its
   `tools` folder. If you've added a PS3 mod with the launcher's Add a mod, they're already
   there: it downloads the latest release of these tools, and a newer one when there is one.
3. **Open a terminal in that folder** (in Explorer: right-click, Open in Terminal). The tools need
   Python 3.11 or later, either one installed on your PC or the one Add a mod downloads into the
   folder's `python` folder:

   ```
   python tools\tdb.py --help
   python\python.exe tools\tdb.py --help
   ```

The commands below are written `python tools/...`. Type `python\python.exe tools/...` instead to
use the copy Add a mod downloaded. The game's own files are in the folder's `game`
folder; your mods go in its `mods` folder.

## Make a mod

A mod is a folder in `mods` holding only the game files it changes, laid out as in the game's
own `game\data`:

```
mods/
    my-mod/
        mod.toml
        data/
            common/...    files laid out exactly as in game\data\common
            xenon/...     and game\data\xenon
        textures/         pictures that replace the game's textures by name
```

`mod.toml` is optional and describes the mod:

```toml
name = "My Mod"
version = "1.0"
author = "you"
```

Choose the mod in the game (Help and Options > Settings > MODS) or with `mod = "my-mod"` in
`nbajam.toml`. The game reads it when it starts, so restart it after changing the mod. Each mod
keeps its own saves. While it runs, its name and version show in the window title
("My Mod v1.0") and its name and author on the player's Discord status, and the game's Credits
page gets a section for it ("Created by you") unless the mod's own
`data/common/config/credits.txt` already names its author.

Two more settings, both optional:

```toml
base = "2020s"          # this mod goes on top of mods/2020s
saves = "my-mod-v2"     # its progress goes in Documents\nbajam\mods\my-mod-v2
```

A mod with a `base` holds only its own files: choosing it plays the base mod with them on top,
and a file both have comes from yours. A base can have a base of its own, four deep at most.
Without `saves` a mod keeps its base's progress (or, with no base, goes by its folder's name);
set it for a new version whose saves wouldn't work with the last one's.

- **Any file of the game** can be replaced by a file of the same name at the same place under
  `data/`. Files are replaced whole: start from a copy of the game's file and change that.
- **New files** (ones the game doesn't have) work only in `data/common`, `data/xenon/bigs`,
  `genbigs`, `config`, `fe` and `scrape`, and the roster-update archives
  (`rend_roster_update_big.ast`, `db_roster_update_big.ast`) at the top of the mod.
- **Any texture**, by a `.png` or `.dds` in `textures/` named after it ([Textures](#textures)).

Before playing it, check it:

```
python tools/mod_check.py mods/my-mod
```

It lists what would stop the mod working as you meant: a `mod.toml` that doesn't read or a `base`
that isn't there; an archive, database or XML file the game can't read; a texture named after no
texture (a misspelling replaces nothing, and the game says nothing about it), or a DDS in a format
the game doesn't take. It also notes the files that are new rather than replacing the game's,
the ones that are the same as the game's (they can go), and any player whose last name has a
digit, with his team: the jerseys' name font has no digits, so they print as junk glyphs. It ends
with what the mod changes in the databases (how many players, teams and strings, which looks)
against its base or the game. It reads the game in the folder's `game` (`--game FOLDER` names another), and so do the
other tools.

### Finding what to change

```
python tools/mod_find.py kobe
python tools/mod_player.py show "Kobe Bryant"
```

`mod_find.py` looks for a word everywhere at once: textures (by the name `textures/` replaces
them by, with their size and archive), how players look (the attribute database), `bounce.db`'s
records (players, teams, the Jam Store, Road Trip), the game's text and its file names.
`--only text` (or `textures`, `looks`, `records`, `files`) narrows it.

`mod_player.py` puts one player together from the three places he's kept: his record in
`bounce.db` (team, number, height, ratings), his looks in `attribdb_big.ast` (body, head, jersey
cut, head size) and the textures his uniforms name (face, skin, jersey, shoes). `show` also says
who else wears each texture or shares his looks (the PS3 mods' new players borrow an existing
player's looks, so changing those changes both), and `export` writes his textures as PNGs named
for `textures/`, ready to edit:

```
python tools/mod_player.py export "Kobe Bryant" -o work
python tools/mod_player.py list --team LAL
```

A player is named as "First Last", part of it, his looks key (`kobe_bryant`) or his record
number; when several players have that name, `--team` picks one (`DAL`, `Mavericks` or
`Dallas`). A face texture is a sheet of photos of the face (expressions and angles) that the game
switches between: edit every one. With `--mod` all three tools read a mod as the game does (its
files over its base's over the game's, and its `textures/`): `mod_player.py show "Luka Doncic"
--team DAL --mod 2020s` shows the 2020s mod's Luka wearing Chris Kaman's looks, with the mod's
face in them.

### Rosters, ratings, the Jam Store and Road Trip

Teams, players, ratings, the Jam Store, Road Trip and Remix are tables in
`data/xenon/database/bounce.db`. Start from a copy in your mod: the game's own, or that of the
mod you build on.

```
mkdir mods\my-mod\data\xenon\database
copy game\data\xenon\database\bounce.db mods\my-mod\data\xenon\database\
python tools/tdb.py dump mods/my-mod/data/xenon/database/bounce.db
python tools/tdb.py dump mods/my-mod/data/xenon/database/bounce.db --table player --limit 5
```

`dump` lists the tables and their fields with each number's range; with `--table` it prints the
records too. Table and field names come from the game's `bounce-meta.xml`, which the tool finds
by itself; the four-letter names the file itself uses (`mCJj`, `drTv`) work too. Then change
what you want:

```
python tools/tdb.py find mods/my-mod/data/xenon/database/bounce.db "Bibby"
python tools/tdb.py set mods/my-mod/data/xenon/database/bounce.db player LastName=Bibby Rating_Speed=9 Rating_3PT_Shooting=10
python tools/tdb.py set mods/my-mod/data/xenon/database/bounce.db team Abbreviation=CHA Name=Hornets
```

The record is a number (`player 2`) or the first one with a field's value (`LastName=Bibby`).
For many changes, `export` a table to a CSV file, edit it in a spreadsheet, and `import` it;
only the cells you changed are written:

```
python tools/tdb.py export mods/my-mod/data/xenon/database/bounce.db player -o players.csv
python tools/tdb.py import mods/my-mod/data/xenon/database/bounce.db player players.csv
```

`diff` lists what a file changes against another, record by record (strings by their id):

```
python tools/tdb.py diff game/data/xenon/database/bounce.db mods/my-mod/data/xenon/database/bounce.db
```

- **`team`**: `City`, `Name`, `Abbreviation`, `PrimaryColour` and `SecondaryColour` (0xRRGGBB as
  a number), `Overall`, `Unlocked`.
- **`player`**: `FirstName`, `LastName`, `TeamId`, `JerseyNum`, `Height` (inches), `Weight`,
  birth date, the `Rating_*` fields, `Tendency_*`, `Unlocked`. `AttribKey` names how the player
  looks (below); `AssetID` and `SpeechID` point at his art and commentary.
- **`storeitems`**: the Jam Store's items, with `Cost`, `Unlocked` and `Purchased`.
- **`roadtripgames`**: each Road Trip game's opponent (`CPUTeamID`), `Skill` (0 to 3) and
  `Tier`; `classicschedule` has `Difficulty` for the classic campaign.

Each number must be within the range `dump` shows (the game's own limits); `--ignore-range` lets
a value outside it through as long as it fits. Records can be added with `add` (`--copy ROW`
starts from an existing one), but the game has fixed limits of its own: 67 teams, for one.

### The commentary's names

The commentator names a player or a team by its `SpeechID` in `bounce.db`, and each number has
the clips recorded for one player or team. A new player on a namesake's number hears that
player's lines, first name and all: Anthony Davis on Baron Davis's 49 gets "Baron Davis
with...". A team moved to Charlotte hears "the Bobcats". `mod_commentary.py` fixes what the
game's clips can, after you've made your roster:

```
python tools/mod_commentary.py check mods/my-mod --takes
python tools/mod_commentary.py write mods/my-mod
```

- **A namesake** (a player whose last name a player the game has also has) gets a new
  `SpeechID` that holds only the clips saying the last name alone: "Davis!", "Here's Davis!",
  "to Davis", never "Baron Davis with". A player with no clips (`SpeechID` 511) who shares a
  last name gets them too.
- **A player the game has**, put on other clips, goes back to his own.
- **A team** whose city and nickname the game has, but not together, gets the city lines of one
  team and the nickname lines of another: the Charlotte Hornets get the Bobcats' "Charlotte
  wins the tip" and New Orleans' "The Hornets win the tip". Its intros ("This is the Charlotte
  Bobcats!") are left out, since they name the other team.
- **Everyone else** is left as they are: no clip says their name. `check --all` lists them.

`write` saves your mod's `graffitiruntime.xml` (the commentary's table of which clips each
number has: the game's, plus the new ones) and the new numbers in `bounce.db`. Run it again
after changing the roster: it gives the same result for a roster it already did. If your mod has
a `graffitiruntime.xml` of its own, the tool leaves it alone. Nothing of the game's audio is
copied: the tables point at the clips in each player's own game. What every name clip says is
in `tools/commentary_clips.tsv`. A PS3 mod added with Add a mod gets this already.

### The game's text

Every line of text is in `data/xenon/loc/eng_us.db`, found by its `stringid`:

```
mkdir mods\my-mod\data\xenon\loc
copy game\data\xenon\loc\eng_us.db mods\my-mod\data\xenon\loc\
python tools/tdb.py find mods/my-mod/data/xenon/loc/eng_us.db "ONLINE ARENA"
python tools/tdb.py set mods/my-mod/data/xenon/loc/eng_us.db LanguageStrings stringid=TXT_ONLINE_ARENA "sourcetext=ONLINE ARENA"
```

New strings can be added too, for your own screens to use:

```
python tools/tdb.py add mods/my-mod/data/xenon/loc/eng_us.db LanguageStrings stringid=TXT_MY_MOD_TITLE "sourcetext=My Mod"
```

The game finds a string by `hashid`, a hash of its `stringid` that `tdb.py` works out for you,
so `hashid` is never set by hand, and the records are kept in `hashid` order as the game's own
file is (so record numbers can change when you add or rename a string). Ids are matched without
case: `TXT_My_Line` and `TXT_MY_LINE` are the same string to the game, and `tdb.py` refuses a
second one. The strings' CSV `import` matches rows by `stringid`, so a row with a new id adds a
string. A character the database's compression table lacks (an accented letter, say) gets a new
table built for all the strings. `python tools/tdb.py check FILE` notes a `hashid` that isn't
its `stringid`'s hash (the game wouldn't find that string); `python tools/tdb.py sort FILE` puts
it right.

### How players look

What each player's model is made of (body, head, jersey cut, shoes, head size) and which uniform
textures he wears are in `data/xenon/bigs/attribdb_big.ast`, EA's attribute database:

```
mkdir mods\my-mod\data\xenon\bigs
copy game\data\xenon\bigs\attribdb_big.ast mods\my-mod\data\xenon\bigs\
```

A player's entry is named by his `AttribKey` in `bounce.db` (`dwayne_wade`; the one ending in
`_r` is his reflection on the floor); `mod_player.py show` gives it, with all his looks at once. `list` finds names, `get` shows a player, and `--follow`
shows what the values point to, here his two uniforms (away, then home):

```
python tools/attribdb.py list mods/my-mod/data/xenon/bigs/attribdb_big.ast ge_gen3player wade
python tools/attribdb.py get mods/my-mod/data/xenon/bigs/attribdb_big.ast ge_gen3player dwayne_wade
python tools/attribdb.py get mods/my-mod/data/xenon/bigs/attribdb_big.ast ge_gen3player dwayne_wade TexturePackCollection --follow 2
```

Then change what you want. A bigger head and a thinner body, then the Mavericks' uniforms on the
two texture packs `--follow` showed:

```
python tools/attribdb.py set mods/my-mod/data/xenon/bigs/attribdb_big.ast ge_gen3player dwayne_wade HeadScale=1.3 Body=thin_body_mesh
python tools/attribdb.py set mods/my-mod/data/xenon/bigs/attribdb_big.ast ge_gen3texturepack 0x225fe9ba Jersey=dal_current_away_cm
python tools/attribdb.py set mods/my-mod/data/xenon/bigs/attribdb_big.ast ge_gen3texturepack 0x4c9a4007 Jersey=dal_current_home_cm
```

- **`Body`**: `average_body_mesh`, `thin_body_mesh`, `ripped_body_mesh`, `fem_body_mesh`, and the
  specials' (`roswell_`, `hulk_`, `ironman_`, `stickman_`, `mascot_`).
- **`Jersey`**: the cut and neck, to go with the body: `average_jersey_vneck_mesh`, `_tneck`,
  `_uneck`, `_vtab`, `average_legend_jersey_mesh`, and the same for `thin_` and `ripped_`.
- **`Head`**, **`Shoes`**: meshes too (`list FILE ge_mesh shoe` shows the shoes).
- **`HeadScale`**: the head's size, about 0.65 for most players.
- **The uniform** (`ge_gen3texturepack`): `Jersey` (a team's `<team>_current_away_cm` and
  `_home_cm`), `Shoes`, and the player's `Head` and `Body` skin textures.

`python tools/attribdb.py list FILE ge_mesh jersey` (or any word) shows what there is to choose
from, and `fields FILE CLASS` a class's fields. For many players, `export` the class to a CSV
file, edit it in a spreadsheet and `import` it; only the values you changed are written:

```
python tools/attribdb.py export mods/my-mod/data/xenon/bigs/attribdb_big.ast ge_gen3player -o looks.csv
python tools/attribdb.py import mods/my-mod/data/xenon/bigs/attribdb_big.ast ge_gen3player looks.csv
```

Entries are changed in place: new ones can't be added, so a player your mod adds borrows an
existing entry through his `AttribKey` (change that entry if no one else in your mod uses it).
Names the tool doesn't know show as hex (`0x225fe9ba`) and are given that way.
`python tools/attribdb.py diff game/data/xenon/bigs/attribdb_big.ast mods/my-mod/data/xenon/bigs/attribdb_big.ast`
lists every value your mod changed (add class names, like `ge_gen3player`, to see only those).
The textures themselves (`kobe_bryant_home_head_dif`, `dal_current_home_cm`) are changed as
below.

### Accessory colours and jersey lettering

Two more parts of `attribdb_big.ast` finish a team's uniforms. Both are named by the team's
number, its `TeamId` in `bounce.db` (Dallas is 5, Memphis 13, Miami 14).

**Accessory colours** (`render_recolouring`). Arm sleeves, knee bands and socks take their colours
from `team_remap_<team>_<kit>`, kit 0 for the away uniform and 1 for home:

- **`Colour_Remap_Red`**: arm sleeves
- **`Colour_Remap_Green`**: knee bands
- **`Colour_Remap_Blue`**: socks

Each is red, green, blue and alpha, from 0 to 1. Most teams' are 0.1 grey away and white at home;
Memphis has navy knee bands with both. Light blue knee bands for Memphis's away uniform:

```
python tools/attribdb.py set mods/my-mod/data/xenon/bigs/attribdb_big.ast render_recolouring team_remap_13_0 Colour_Remap_Green=0.36,0.53,0.75,1
```

The names are the channels of the uniform's colour mask: on the game's uniforms red marks the
sleeves, green the knee bands and blue the socks. A player whose `AttribKey` also names an entry
here (`lebron_james`, `larry_bird` and about 50 others, mostly legends) wears that entry's colours
with every uniform instead, white unless you set them, so a player you give one of those looks
keeps white accessories on any team. Other entries here colour the fans in the stands.

**Jersey lettering** (`render_font_placement`). Where the name and numbers sit on a team's jerseys
is in `font_<team>_<n>`: most teams have `n` 0 to 3, seven have up to 9, and the team's own entry
(`dallas_5`) holds the defaults. Change all of a team's entries to be sure of the one a player
wears. Positions are across and down the jersey's texture, from 0 to 1:

- **`0xd9aec148`**, the front number: across, down (bigger is lower), then the digits' width and
  height, where bigger makes them narrower and shorter. Golden State's across is 5, past the
  texture's edge.
- **`0xd6ed1d9a`**, the back number: across, up (bigger is higher), then width and height as
  negative numbers, because the back is drawn mirrored.
- **`0xa2ce67e0`**, the name: across, up (bigger is higher), then how far apart the letters are
  (spread out, they run further round the arch) and the arch's radius (too big and the name
  flips upside down).
- **`Is_Name_Curved`**: 1 arches the name, 0 keeps it straight.
- **`Name_Arc_Center`**: the centre of the arch; a bigger second value makes the arch tighter.

Small steps work best: 0.1 moves a number about a quarter of the way down a chest. Dallas's front
number a little lower (export the class to a CSV file to change all four of its entries at once):

```
python tools/attribdb.py set mods/my-mod/data/xenon/bigs/attribdb_big.ast render_font_placement font_5_0 0xd9aec148=0.17,0.78,3,7.65
```

The three hex names are the fields whose real names aren't known yet; they're typed as shown.

### Textures

Export the textures of the archive that has the one you want, as pictures named the way the game
asks for them. For example the main menu's tip banner:

```
python tools/xenos_tex.py export game/data/xenon/fe/bounce/screens/menus/mainmenu.ast -o work
```

That writes `work/50b60717.png`. Edit it in any image editor and save it in your mod's
`textures` folder under the same name:

```
mods/my-mod/textures/50b60717.png
```

The next time the game starts with the mod, it shows your picture in place of its own. This needs
NBA Jam OFE+ 1.1.0 or later. In-game textures go by their names
(`game/data/xenon/bigs/ge_player_big.ast` holds the players' heads and uniforms:
`kobe_bryant_home_head_dif`, `dal_current_home_cm`); front-end ones (`game/data/xenon/fe/...`)
have none, so they go by eight hex digits that `export` works out. `python tools/xenos_tex.py
info ARCHIVE` lists an archive's textures with their names and sizes, and `--only NAME` exports
just one.

- **Size:** any, up to 8192 a side; it needn't match the original. A texture wrapped around a
  shape (a jersey, a face) has to keep the original's layout, so scale it up rather than
  rearrange it.
- **PNG** is stored uncompressed, 4 bytes a texel: fine for a few. For many or big textures,
  **DDS** (DXT1, DXT3 or DXT5) takes a quarter to an eighth of the memory:
  `python tools/xenos_tex.py dds work/50b60717.png -o mods/my-mod/textures/50b60717.dds` makes
  one (DXT5 when the picture has transparency, else DXT1). Paint.NET and GIMP write them too.
- **Only the full-size picture is used**: smaller versions in a DDS (mipmaps) are skipped for
  now, so a big, fine pattern can shimmer where the game draws it small.
- **Subfolders** are fine (`textures/jerseys/dal_current_home_cm.png`); each name only once.
- **Which texture is that?** Start the game with `nbajam.exe --log_textures=true`: the log
  (the newest `logs\nbajam_*.log`) names each texture as it loads, with its size, and each one
  your mod replaced.
- A mod with a `base` gets its base's textures too; yours wins where both have one.

#### Inside an archive

For a texture that doesn't change through `textures` (`--log_textures=true` doesn't list it),
or a mod that must also play in 1.0.6 and older, change it inside its archive and put the
archive in the mod:

```
python tools/bgfa.py extract game/data/xenon/fe/bounce/screens/menus/mainmenu.ast -o work
python tools/xenos_tex.py export work/id_00000007.xpr
```

Edit `work/id_00000007.png` in any image editor (keep its size, save as an 8-bit PNG), then:

```
python tools/xenos_tex.py import work/id_00000007.png --like work/id_00000007.xpr -o work/id_00000007.xpr
python tools/bgfa.py rebuild game/data/xenon/fe/bounce/screens/menus/mainmenu.ast work -o mods/my-mod/data/xenon/fe/bounce/screens/menus/mainmenu.ast
```

`import` keeps the original's format, mip count and settings (`--format argb8` stores it
uncompressed, `--resize` scales a PNG of another size); `rebuild` takes the archive and puts in
the entries the folder has changed, so the folder may hold only those. In-game archives
(`data/xenon/bigs/*.ast`) name their textures (`work/CITYSCAPE_DIF.xpr`); front-end ones number
them. `python tools/bgfa.py list ARCHIVE` shows what an archive holds. Big textures take a few
seconds: the tools are plain Python.

### Sharing your mod

```
python tools/mod_pack.py mods/my-mod
```

This checks the mod as `mod_check.py` does, then writes `my-mod-1.0.zip` (the version from your
`mod.toml`; `-o FOLDER` puts it elsewhere). The zip holds one folder, `my-mod`, with your
`mod.toml`, `data`, `textures` and any notes (`.txt`, `.md`) at its top. Files the same as the
game's (or your base mod's) are left out, and so is what the game doesn't read, like a `.psd`
next to your textures.

Share the zip as it is. Players add it in the launcher, **Mods > Add a mod** (or a drop on its
window): it's copied into their `mods` folder and chosen for the next start. Unzipping it into
`mods` works too. Things to know:

- **A mod on top of another** (`base` in `mod.toml`) needs that mod added first; the launcher
  says so if it's missing. A zip may also hold both, each in its own folder.
- **Any zip with a mod in it works**, not just ones `mod_pack.py` made: a folder with `mod.toml`,
  `data` or `textures`, at the top of the zip or up to three folders down. So a GitHub
  "Download ZIP" of a repository with your mod in `mods/my-mod` can be added directly. A mod at
  the very top of a zip is named after the zip.
- **From a command line**, `python tools/mod_import.py my-mod-1.0.zip` adds it as the launcher
  does. A zip whose file names would land outside the mod's folder is refused, with nothing
  written.
- **A mod imported from a PS3 mod** (johnz1's) is its author's work: share it only with their OK.
  Players can import the PS3 download themselves.

### Bringing a PS3 mod over

The launcher does this (Mods > Add a mod, or drop the download on its window). By hand:

```
python tools/mod_import.py NBA_JAM_1990s_On_Fire_Edition_v1.1_by_johnz1.zip
```

The download's `.zip` as it is, its two `.pkg` files, or a folder holding them. This writes
`mods/1990s` with only what the mod changes, converted for the Xbox 360 version, and
`mods/1990s/import_report.txt` saying what was left out or changed. `--id`, `--name` and
`--author` choose the folder name, title and author; `--force` replaces a mod already there. An
imported mod is a good start for your own: build on its files the same way.

`check` (in `tdb.py`, `attribdb.py` and `bgfa.py`) tells whether a file reads and writes back
intact.

## Credits

- [openjam](https://github.com/gtteancum/openjam), whose findings on the PS3 mod formats showed
  the way for the importer
- johnz1, for the 1990s, 2020s and Legends mods, and the idea behind `mod_commentary.py`
- Part of [NBA Jam OFE+](https://github.com/DockingOnly/nbajam-ofe-plus), where the tools are
  developed

## License

[PolyForm Strict 1.0.0](https://polyformproject.org/licenses/strict/1.0.0) (full terms in [LICENSE](LICENSE)): you may read and use it for
noncommercial purposes, but not change it, build on it or redistribute it.
The mods you make with the tools are yours.

Versions up to commit `65c2067` were released under the MIT License and stay available under it.

NBA JAM: On Fire Edition and its assets belong to Electronic Arts; NBA and team
names and logos are trademarks of NBA Properties, Inc. No game code or data is in this
repository or its releases.
