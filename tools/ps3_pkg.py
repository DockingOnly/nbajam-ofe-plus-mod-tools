#!/usr/bin/env python3
"""Read PlayStation 3 .pkg files (retail-signed, as johnz1's NBA JAM mods are) without RPCS3.

A PS3 package is a header, then one AES-128-CTR encrypted region holding an item table, the
item names and the item data. The key is the console's public package key (the one RPCS3,
PkgView and ps3py carry); the counter starts at the header's IV and counts 16-byte blocks from
the start of the region. Items are files and folders of a game folder (USRDIR/..., PARAM.SFO).

AES comes from Windows' own CNG (bcrypt.dll) through ctypes, or from the `cryptography`
package where that is installed, so the tool stays standard library only on Windows.

    python tools/ps3_pkg.py list PKG
    python tools/ps3_pkg.py extract PKG [PKG ...] -o OUT_DIR

Packages given together are laid down in order (Part_1, then Part_2), as a console installs
them; a later item replaces an earlier one of the same name.
"""
import argparse
import array
import os
import struct
import sys

PKG_MAGIC = b"\x7fPKG"
PS3_PKG_KEY = bytes.fromhex("2E7B71D7C9C9A14EA3221F188828B8F8")
CHUNK = 8 << 20   # bytes decrypted at a time


class PkgError(ValueError):
    pass


# ---------------------------------------------------------------- AES-128-ECB

class _CngAes:
    """AES-128-ECB encryption with Windows CNG."""

    def __init__(self, key):
        import ctypes
        from ctypes import wintypes
        self._ct = ctypes
        b = ctypes.WinDLL("bcrypt")
        self._b = b
        alg = wintypes.HANDLE()
        if b.BCryptOpenAlgorithmProvider(ctypes.byref(alg), ctypes.c_wchar_p("AES"), None, 0):
            raise OSError("BCryptOpenAlgorithmProvider failed")
        self._alg = alg
        mode = ctypes.create_unicode_buffer("ChainingModeECB")
        if b.BCryptSetProperty(alg, ctypes.c_wchar_p("ChainingMode"), mode, ctypes.sizeof(mode), 0):
            raise OSError("BCryptSetProperty(ChainingMode) failed")
        hkey = wintypes.HANDLE()
        kbuf = ctypes.create_string_buffer(key, len(key))
        if b.BCryptGenerateSymmetricKey(alg, ctypes.byref(hkey), None, 0, kbuf, len(key), 0):
            raise OSError("BCryptGenerateSymmetricKey failed")
        self._key = hkey

    def encrypt(self, data):
        ct = self._ct
        n = len(data)
        src = (ct.c_char * n).from_buffer_copy(data)
        dst = ct.create_string_buffer(n)
        got = ct.c_ulong()
        if self._b.BCryptEncrypt(self._key, src, n, None, None, 0, dst, n, ct.byref(got), 0):
            raise OSError("BCryptEncrypt failed")
        return dst.raw


class _LibAes:
    def __init__(self, key):
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        self._enc = Cipher(algorithms.AES(key), modes.ECB()).encryptor()

    def encrypt(self, data):
        return self._enc.update(data)


def _aes(key):
    if sys.platform == "win32":
        return _CngAes(key)
    try:
        return _LibAes(key)
    except ImportError:
        raise PkgError("reading a .pkg here needs the 'cryptography' package (pip install cryptography)")


# ---------------------------------------------------------------- the package

class Item:
    __slots__ = ("name", "offset", "size", "flags")

    def __init__(self, name, offset, size, flags):
        self.name, self.offset, self.size, self.flags = name, offset, size, flags

    @property
    def is_dir(self):
        return (self.flags & 0xFF) == 0x04


class _Window:
    """A file seen from base to base + size (a package stored whole inside a zip)."""

    def __init__(self, f, base, size):
        self.f, self.base, self.size = f, base, size

    def seek(self, pos):
        self.f.seek(self.base + pos)

    def read(self, n):
        return self.f.read(n)

    def close(self):
        self.f.close()


def open_zip_member(zip_path, name):
    """(file-like, size) for a package inside a zip. A stored (uncompressed) member is read in
    place, the usual case since encrypted data doesn't compress; a compressed one is read whole."""
    import io
    import zipfile
    with zipfile.ZipFile(zip_path) as z:
        zi = z.getinfo(name)
        if zi.compress_type != zipfile.ZIP_STORED or zi.flag_bits & 1:
            if zi.flag_bits & 1:
                raise PkgError("%s in %s is password protected" % (name, zip_path))
            data = z.read(zi)
            return _Window(io.BytesIO(data), 0, len(data)), len(data)
    f = open(zip_path, "rb")
    f.seek(zi.header_offset)
    lh = f.read(30)
    if lh[:4] != b"PK\x03\x04":
        f.close()
        raise PkgError("%s: bad zip entry for %s" % (zip_path, name))
    nlen, xlen = struct.unpack_from("<HH", lh, 26)
    return _Window(f, zi.header_offset + 30 + nlen + xlen, zi.file_size), zi.file_size


class Pkg:
    def __init__(self, path, fileobj=None, size=None):
        """A package file, or (fileobj, size) from open_zip_member with path as its label."""
        self.path = path
        if fileobj is None:
            fileobj = _Window(open(path, "rb"), 0, 0)
            size = os.path.getsize(path)
        self.f = fileobj
        self.f.seek(0)
        h = self.f.read(0xC0)
        if len(h) < 0xC0 or h[:4] != PKG_MAGIC:
            raise PkgError("%s is not a PS3 package" % path)
        rev, ptype = struct.unpack_from(">HH", h, 4)
        if ptype != 1:
            raise PkgError("%s is a package for another console (type %d)" % (path, ptype))
        if rev != 0x8000:
            raise PkgError("%s is a debug-signed package; only retail-signed ones are read" % path)
        (self.meta_offset, self.meta_count, self.meta_size, self.item_count,
         self.total_size, self.data_offset, self.data_size) = struct.unpack_from(">IIIIQQQ", h, 8)
        self.content_id = h[0x30:0x60].split(b"\0")[0].decode("latin1")
        self.iv = int.from_bytes(h[0x70:0x80], "big")
        self.file_size = size
        if self.data_offset + self.data_size > self.file_size:
            raise PkgError("%s is cut short (%d of %d bytes); download it again" % (
                path, self.file_size, self.data_offset + self.data_size))
        self._aes = _aes(PS3_PKG_KEY)
        self.items = self._read_items()

    def close(self):
        self.f.close()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    def _keystream(self, block, count):
        """AES(IV + block + i) for i in 0..count-1, as bytes."""
        out = []
        while count:
            ctr = (self.iv + block) & ((1 << 128) - 1)
            hi, lo = ctr >> 64, ctr & 0xFFFFFFFFFFFFFFFF
            n = min(count, (1 << 64) - lo)      # no carry into the high half inside a run
            a = array.array("Q", bytes(16 * n))
            a[0::2] = array.array("Q", [hi]) * n
            a[1::2] = array.array("Q", range(lo, lo + n))
            if sys.byteorder == "little":
                a.byteswap()
            out.append(self._aes.encrypt(a.tobytes()))
            block += n
            count -= n
        return b"".join(out)

    def read(self, offset, size):
        """size bytes of the decrypted region from offset (relative to the region)."""
        if offset < 0 or offset + size > self.data_size:
            raise PkgError("%s: read past the end of the package data" % self.path)
        first = offset // 16
        skip = offset - first * 16
        nblocks = (skip + size + 15) // 16
        self.f.seek(self.data_offset + first * 16)
        enc = self.f.read(nblocks * 16)
        if len(enc) < nblocks * 16:
            enc += bytes(nblocks * 16 - len(enc))
        ks = self._keystream(first, nblocks)
        n = len(enc)
        dec = (int.from_bytes(enc, "little") ^ int.from_bytes(ks, "little")).to_bytes(n, "little")
        return dec[skip:skip + size]

    def _read_items(self):
        table = self.read(0, 32 * self.item_count)
        items = []
        for i in range(self.item_count):
            no, ns, do, ds, flags, _pad = struct.unpack_from(">IIQQII", table, 32 * i)
            if (flags >> 24) & 0xFF == 0x90:
                raise PkgError("%s: item %d uses the PSP key, which this tool doesn't read" % (self.path, i))
            raw = self.read(no, ns).split(b"\0")[0]
            name = raw.decode("utf-8", "replace").replace("\\", "/").lstrip("/")
            parts = name.split("/")
            if not name or any(p in ("", ".", "..") or ":" in p for p in parts):
                raise PkgError("%s: item %d has an unsafe name %r" % (self.path, i, name))
            items.append(Item(name, do, ds, flags))
        return items

    def iter_data(self, item):
        """The item's data in chunks."""
        pos, left = item.offset, item.size
        while left:
            n = min(left, CHUNK)
            yield self.read(pos, n)
            pos += n
            left -= n


def extract(paths, out_dir, progress=None):
    """Lay the packages down in out_dir in order. Each is a path or an open Pkg.
    progress(done_bytes, total_bytes, name)."""
    pkgs = []
    try:
        for p in paths:
            pkgs.append(p if isinstance(p, Pkg) else Pkg(p))
        total = sum(it.size for p in pkgs for it in p.items if not it.is_dir)
        done = 0
        files = 0
        for p in pkgs:
            for it in p.items:
                dst = os.path.join(out_dir, *it.name.split("/"))
                if it.is_dir:
                    os.makedirs(dst, exist_ok=True)
                    continue
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                with open(dst, "wb") as f:
                    for chunk in p.iter_data(it):
                        f.write(chunk)
                        done += len(chunk)
                        if progress:
                            progress(done, total, it.name)
                files += 1
        return files, total
    finally:
        for p in pkgs:
            p.close()


def order_parts(paths):
    """Packages in install order: by name, so ...Part_1.pkg comes before ...Part_2.pkg."""
    return sorted(paths, key=lambda p: os.path.basename(p).lower())


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    ls = sub.add_parser("list", help="list a package's items")
    ls.add_argument("pkg")
    ex = sub.add_parser("extract", help="extract packages into a folder")
    ex.add_argument("pkg", nargs="+")
    ex.add_argument("-o", "--out", required=True)
    args = ap.parse_args()
    try:
        if args.cmd == "list":
            with Pkg(args.pkg) as p:
                print("%s: %d items, %.1f MB of data" % (p.content_id, p.item_count, p.data_size / 1e6))
                for it in p.items:
                    print("%s %10d  %08X  %s" % ("d" if it.is_dir else "f", it.size, it.flags, it.name))
            return 0
        last = [-1]

        def prog(done, total, name):
            pct = done * 100 // max(total, 1)
            if pct != last[0]:
                last[0] = pct
                print("\r  %3d%%  %s" % (pct, name[-60:].ljust(60)), end="", flush=True)
        files, total = extract(order_parts(args.pkg), args.out, prog)
        print("\r  %d files, %.1f MB -> %s%s" % (files, total / 1e6, args.out, " " * 40))
        return 0
    except PkgError as ex:
        print("error: %s" % ex, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
