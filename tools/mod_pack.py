#!/usr/bin/env python3
"""Share a mod: pack a mod folder into one zip, and add such a zip to a mods folder.

    python tools/mod_pack.py mods/my-mod [-o DIR]

checks the mod first (tools/mod_check.py), then writes DIR/my-mod-1.0.zip (the version from
mod.toml; DIR defaults to the current folder). The zip holds one folder, named after the mod,
with its mod.toml, data/, textures/ and the notes at its top (.txt, .md). Left out: files the same
as the game's or the base mod's, what the game doesn't read in textures/ (.psd, .xcf and the like)
and anything else.

Players add the zip with the launcher's Add a mod (Mods > Add a mod, or a drop on its window),
which runs `python tools/mod_import.py my-mod-1.0.zip`, or unzip it into their mods folder.

Adding a zip (or a folder) as a mod, install() below, which mod_import.py hands it to:

- Each mod in it is a folder holding mod.toml, data/common, data/xenon or textures/, at the zip's
  top or up to three folders down; a zip may hold several (a mod and its base, say). A mod at the
  zip's very top is named after the zip (my-mod-1.0.zip with version 1.0 is "my-mod").
- A mod whose base is neither in the zip nor in the mods folder isn't added: the player is told
  to add the base first.
- Everything is checked before anything is written: file names that would land outside the
  mod's folder, or that Windows can't hold, stop it, as does a mod.toml that doesn't read. Each
  mod is written to mods/<id>.importing, then put in place of mods/<id>.
"""
import argparse
import filecmp
import os
import re
import shutil
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

JUNK = {".ds_store", "thumbs.db", "desktop.ini"}
NOTES = (".txt", ".md")
TEXTURES = (".png", ".dds")
WINDOWS_RESERVED = re.compile(r"^(con|prn|aux|nul|com\d|lpt\d)(\..*)?$", re.I)
MAX_DEPTH = 3   # how many folders down a zip's mod may be (repo-main/mods/my-mod/)


def read_toml_text(text, label):
    try:
        import tomllib
    except ImportError:  # Python before 3.11: take it on trust
        return {}
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as ex:
        raise SystemExit("%s: mod.toml doesn't read (%s); nothing was added" % (label, ex))


def read_toml_file(path):
    if not os.path.isfile(path):
        return {}
    with open(path, encoding="utf-8-sig") as f:
        return read_toml_text(f.read(), path)


# ---------------------------------------------------------------- finding mods in a zip or folder

def is_marker(rel):
    """A path (lowercase, / separated) that only a mod has at its top."""
    return (rel == "mod.toml" or rel.startswith("data/common/") or rel.startswith("data/xenon/")
            or (rel.startswith("textures/") and rel.endswith(TEXTURES)))


def mod_roots(names):
    """The mod folders among a zip's file names: prefixes ("" or "a/" or "a/b/") whose files
    include a marker. A root inside another root isn't one."""
    roots = {}
    for n in names:
        n = n.replace("\\", "/")
        low = n.lower()
        if low.startswith("__macosx/") or low.endswith("/"):
            continue
        parts = n.split("/")
        for depth in range(0, min(MAX_DEPTH, len(parts) - 1) + 1):
            if is_marker("/".join(parts[depth:]).lower()):
                prefix = "".join(p + "/" for p in parts[:depth])
                roots.setdefault(prefix.lower(), prefix)
                break
    keep = [p for k, p in roots.items()
            if not any(k != o and k.startswith(o) for o in roots)]
    return sorted(keep, key=str.lower)


def is_mod_folder(path):
    return (os.path.isfile(os.path.join(path, "mod.toml"))
            or os.path.isdir(os.path.join(path, "data", "common"))
            or os.path.isdir(os.path.join(path, "data", "xenon"))
            or os.path.isdir(os.path.join(path, "textures")))


class ModSource:
    """One mod to add: where it is (a zip's folder, or a folder) and what's in it."""

    def __init__(self, label, files, read, default_id):
        self.label = label            # for messages: "my-mod-1.0.zip" or "my-mod-1.0.zip:my-mod/"
        self.files = files            # [(rel path inside the mod, size, key to read it)]
        self.read = read              # key -> a file object
        self.default_id = default_id
        self.conf = {}
        self.id = None
        self.zip_path = None          # the zip it's in, if any


def safe_rel(rel):
    """rel as a path to write under the mod's folder, or None when it isn't safe there."""
    parts = [p for p in rel.replace("\\", "/").split("/") if p not in ("", ".")]
    if not parts:
        return None
    for p in parts:
        if (p == ".." or ":" in p or any(ord(c) < 32 for c in p) or any(c in p for c in '<>"|?*')
                or p != p.rstrip(" .") or WINDOWS_RESERVED.match(p)):
            return None
    return "/".join(parts)


def plain_id(text):
    """A folder name made from text: Windows' forbidden characters become '-'."""
    t = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "-", text).strip(" .-")
    return t[:64] or "mod"


def id_from_zip(zip_path, version):
    """"my-mod" from my-mod-1.0.zip when the mod's version is 1.0, else the zip's name."""
    stem = os.path.splitext(os.path.basename(zip_path))[0]
    if version:
        m = re.match(r"^(.*?)[\s_-]+v?%s$" % re.escape(str(version)), stem, re.I)
        if m and m.group(1).strip():
            stem = m.group(1)
    return plain_id(stem)


def zip_mods(zip_path):
    """The mods in a zip, or [] when it has none (a PS3 mod's zip has .pkg files instead)."""
    try:
        z = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile:
        raise SystemExit("%s is not a zip file (or is cut short: download it again)" % zip_path)
    with z:
        infos = [i for i in z.infolist() if not i.is_dir()]
    names = [i.filename for i in infos]
    if any(n.lower().endswith(".pkg") for n in names):
        return []
    out = []
    base = os.path.basename(zip_path)
    for prefix in mod_roots(names):
        files = []
        for i in infos:
            n = i.filename.replace("\\", "/")
            if not n.lower().startswith(prefix.lower()) or n.lower().startswith("__macosx/"):
                continue
            rel = n[len(prefix):]
            if os.path.basename(rel).lower() in JUNK:
                continue
            safe = safe_rel(rel)
            if safe is None:
                raise SystemExit("%s: %s isn't a file name that can be written safely; nothing "
                                 "was added" % (base, i.filename))
            files.append((safe, i.file_size, i.filename))
        label = base + (":" + prefix if prefix else "")
        src = ModSource(label, files, lambda key, zp=zip_path: _ZipMember(zp, key),
                        prefix.rstrip("/").rsplit("/", 1)[-1] if prefix else None)
        src.zip_path = zip_path
        out.append(src)
    return out


class _ZipMember:
    """A zip member opened for reading, closing its zip with it."""

    def __init__(self, zip_path, name):
        self.z = zipfile.ZipFile(zip_path)
        self.f = self.z.open(name)

    def __enter__(self):
        return self.f

    def __exit__(self, *exc):
        self.f.close()
        self.z.close()


def folder_mod(path):
    files = []
    for dp, ds, fs in os.walk(path):
        ds[:] = [d for d in ds if not d.startswith(".") and d.lower() != "__macosx"]
        for f in fs:
            if f.lower() in JUNK:
                continue
            full = os.path.join(dp, f)
            rel = os.path.relpath(full, path)
            safe = safe_rel(rel)
            if safe is None:
                raise SystemExit("%s isn't a file name that can be written safely; nothing was "
                                 "added" % full)
            files.append((safe, os.path.getsize(full), full))
    src = ModSource(os.path.basename(os.path.normpath(path)), files, lambda key: open(key, "rb"),
                    os.path.basename(os.path.normpath(path)))
    return src


def find_mods(sources):
    """The NBA Jam OFE+ mods among the sources (zips or folders), or None when they are a PS3
    mod's (.pkg files, a zip of them, an installed PS3 game folder) for mod_import.py to convert."""
    mods, ps3 = [], []
    for src in sources:
        low = src.lower()
        if os.path.isdir(src):
            if is_mod_folder(src):
                mods.append(folder_mod(src))
            else:
                ps3.append(src)
        elif low.endswith(".zip") and os.path.isfile(src):
            found = zip_mods(src)
            (mods.extend(found) if found else ps3.append(src))
        else:
            ps3.append(src)
    if not mods:
        return None
    if ps3:
        raise SystemExit("%s and %s are different kinds of mod: add them one at a time" % (
            os.path.basename(ps3[0]), mods[0].label))
    return mods


# ---------------------------------------------------------------- adding them

def saves_of(mod_id, conf, mods_dir, seen=()):
    """The folder under Documents\\nbajam\\mods its saves go in, as the game works it out: its
    own `saves`, else its base's, else its own name."""
    if conf.get("saves"):
        return str(conf["saves"])
    base = conf.get("base")
    if base and base not in seen and len(seen) < 4:
        return saves_of(str(base), read_toml_file(os.path.join(mods_dir, str(base), "mod.toml")),
                        mods_dir, seen + (mod_id,))
    return mod_id


def install(mods, mods_dir, force=False, progress=None, mod_id=None):
    """Add the mods (from find_mods) to mods_dir. Prints "mod id: <id>" for each, the one the
    others are bases of last. Returns 0."""
    progress = progress or (lambda pct, text: None)
    if mod_id is not None and len(mods) > 1:
        raise SystemExit("--id names one mod, and this holds %d" % len(mods))

    # Read every mod.toml and work out the ids before writing anything.
    for m in mods:
        toml = next((key for rel, _s, key in m.files if rel.lower() == "mod.toml"), None)
        if toml is not None:
            with m.read(toml) as f:
                m.conf = read_toml_text(f.read().decode("utf-8-sig", "replace"), m.label)
        if mod_id:
            m.id = mod_id
        elif m.default_id:
            m.id = plain_id(m.default_id)
        else:
            m.id = id_from_zip(m.zip_path, m.conf.get("version"))
        if m.id.startswith(".") or m.id.lower().endswith(".importing"):
            m.id = plain_id(m.id.lstrip(".").rsplit(".", 1)[0]) or "mod"
        if not any(rel.lower().startswith(("data/", "textures/")) for rel, _s, _k in m.files):
            raise SystemExit("%s has no data or textures folder: there's nothing in it for the "
                             "game; nothing was added" % m.label)
    ids = [m.id.lower() for m in mods]
    for i, x in enumerate(ids):
        if x in ids[:i]:
            raise SystemExit("two mods here would both be called %s; nothing was added" % mods[i].id)
    for m in mods:
        base = m.conf.get("base")
        if base and str(base).lower() not in ids and not os.path.isdir(os.path.join(mods_dir, str(base))):
            raise SystemExit("%s goes on top of the mod '%s', which isn't in your mods folder. Add "
                             "%s first, then this one again." % (m.conf.get("name") or m.id, base, base))
        if os.path.exists(os.path.join(mods_dir, m.id)) and not force:
            raise SystemExit("%s exists; use --force to replace it (or --id for another name)"
                             % os.path.join(mods_dir, m.id))

    # Bases first, so the one the player chose (the top) is added, and named, last.
    order, left = [], list(mods)
    while left:
        ready = [m for m in left if str(m.conf.get("base", "")).lower() not in
                 {o.id.lower() for o in left if o is not m}]
        order += ready or left
        left = [m for m in left if m not in (ready or left)]

    total = sum(s for m in order for _r, s, _k in m.files) or 1
    os.makedirs(mods_dir, exist_ok=True)
    if shutil.disk_usage(mods_dir).free < total + (64 << 20):
        raise SystemExit("not enough room on the drive: the mod needs %.0f MB" % (total / 1e6))
    done = 0
    for m in order:
        out_dir = os.path.join(mods_dir, m.id)
        tmp = out_dir + ".importing"
        if os.path.exists(tmp):
            shutil.rmtree(tmp)
        print("adding %s -> %s" % (m.label, out_dir), flush=True)
        try:
            for rel, size, key in m.files:
                dst = os.path.join(tmp, *rel.split("/"))
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                with m.read(key) as src, open(dst, "wb") as f:
                    shutil.copyfileobj(src, f, 1 << 20)
                done += size
                progress(done * 99 // total, "Adding " + (m.conf.get("name") or m.id))
            if os.path.exists(out_dir):
                shutil.rmtree(out_dir)
            os.replace(tmp, out_dir)
        finally:
            if os.path.exists(tmp):
                shutil.rmtree(tmp, ignore_errors=True)
        what = m.conf.get("name") or m.id
        if m.conf.get("version"):
            what += " v%s" % m.conf["version"]
        if m.conf.get("author"):
            what += " by %s" % m.conf["author"]
        print("added %s: %d files, %.1f MB" % (what, len(m.files),
                                               sum(s for _r, s, _k in m.files) / 1e6))
    progress(100, "Done")
    for m in order:
        print("saves go in Documents\\nbajam\\mods\\%s" % saves_of(m.id, m.conf, mods_dir))
        print("mod id: %s" % m.id, flush=True)
    return 0


# ---------------------------------------------------------------- packing one

def same_file(a, b):
    try:
        return os.path.getsize(a) == os.path.getsize(b) and filecmp.cmp(a, b, shallow=False)
    except OSError:
        return False


def pack(mod_dir, out_dir, game, anyway=False):
    import mod_check
    mod_dir = os.path.abspath(mod_dir)
    mod_id = os.path.basename(mod_dir)
    print("checking %s" % mod_dir, flush=True)
    if mod_check.main([mod_dir, "--game", game]) and not anyway:
        raise SystemExit("not packed: fix the errors above first (or --anyway to pack it as it is)")
    conf = read_toml_file(os.path.join(mod_dir, "mod.toml"))
    mods_dir = os.path.dirname(mod_dir)

    # The bases' files count as there, like the game's.
    bases, base = [], conf.get("base")
    while base and len(bases) < 4:
        bdir = os.path.join(mods_dir, str(base))
        if not os.path.isdir(bdir) or bdir in bases:
            break
        bases.append(bdir)
        base = read_toml_file(os.path.join(bdir, "mod.toml")).get("base")

    take, same, other = [], [], []
    for dp, ds, fs in os.walk(mod_dir):
        ds[:] = [d for d in ds if not d.startswith(".")]
        for f in sorted(fs):
            full = os.path.join(dp, f)
            rel = os.path.relpath(full, mod_dir).replace("\\", "/")
            low = rel.lower()
            if f.lower() in JUNK or f.startswith("."):
                continue
            if low == "mod.toml" or ("/" not in low and low.endswith(NOTES)):
                take.append(rel)
            elif low.startswith("data/"):
                if any(same_file(full, os.path.join(r, *rel.split("/"))) for r in [game] + bases):
                    same.append(rel)
                else:
                    take.append(rel)
            elif low.startswith("textures/") and low.endswith(TEXTURES):
                take.append(rel)
            else:
                other.append(rel)
    if not any(r.lower().startswith(("data/", "textures/")) for r in take):
        raise SystemExit("not packed: nothing in data/ or textures/ differs from the game")

    version = str(conf.get("version") or "")
    name = mod_id + ("-" + plain_id(version) if version else "")
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, name + ".zip")
    if os.path.abspath(out).lower().startswith(mod_dir.lower() + os.sep):
        raise SystemExit("not packed: write the zip outside the mod's own folder (-o)")
    size = 0
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for rel in take:
            z.write(os.path.join(mod_dir, *rel.split("/")), mod_id + "/" + rel)
            size += os.path.getsize(os.path.join(mod_dir, *rel.split("/")))
    for rel in other:
        print("left out %s (nothing reads it)" % rel)
    if same:
        print("left out %d file%s the same as the game's%s" % (
            len(same), "" if len(same) == 1 else "s", " or the base mod's" if bases else ""))
    print("%s: %d files, %.1f MB (%.1f MB unpacked)" % (out, len(take), os.path.getsize(out) / 1e6,
                                                        size / 1e6))
    if conf.get("base"):
        print("note: it goes on top of '%s': players need that mod too, added first" % conf["base"])
    if conf.get("made_from"):
        print("note: this mod was imported from a PS3 mod (%s): it's that mod's author's work, "
              "so share it only with their OK" % conf["made_from"])
    print("Players add it with the launcher's Add a mod, or unzip it into their mods folder.")
    return 0


def main(argv=None):
    import mod_check
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("mod", help="the mod's folder (or its name in mods/)")
    ap.add_argument("-o", "--out", default=".", help="folder to write the zip in (default: here)")
    ap.add_argument("--game", default=mod_check.default_game(), help="the extracted game's folder")
    ap.add_argument("--anyway", action="store_true", help="pack it even when the check finds errors")
    args = ap.parse_args(argv)
    mod_dir = args.mod
    if not os.path.isdir(mod_dir) and os.path.isdir(os.path.join(mod_check.REPO, "mods", args.mod)):
        mod_dir = os.path.join(mod_check.REPO, "mods", args.mod)
    if not os.path.isdir(mod_dir):
        raise SystemExit("%s isn't a folder" % args.mod)
    return pack(mod_dir, args.out, args.game, args.anyway)


if __name__ == "__main__":
    sys.exit(main())
