#!/usr/bin/env python3
"""Builds a release's zip: python make_zip.py VERSION -> dist/nbajam-ofe-plus-mod-tools-VERSION.zip

Everything in it is under tools/, so it unzips straight into an NBA Jam OFE+ folder: the tools
(with mod_commentary.py's commentary_clips.tsv), this README as tools/README.md and the licence
as tools/LICENSE.txt. The tools come from
NBA Jam OFE+, where they're developed (its tools/sync_mod_tools.ps1 copies them here).
"""
import pathlib
import sys
import zipfile

ROOT = pathlib.Path(__file__).resolve().parent


def main():
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    out = ROOT / "dist" / ("nbajam-ofe-plus-mod-tools-%s.zip" % sys.argv[1])
    out.parent.mkdir(exist_ok=True)
    files = [(p, "tools/" + p.name) for p in sorted((ROOT / "tools").iterdir()) if p.suffix in (".py", ".tsv")]
    files += [(ROOT / "README.md", "tools/README.md"), (ROOT / "LICENSE", "tools/LICENSE.txt")]
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for path, name in files:
            z.write(path, name)
    print("%s: %d files" % (out, len(files)))


if __name__ == "__main__":
    main()
