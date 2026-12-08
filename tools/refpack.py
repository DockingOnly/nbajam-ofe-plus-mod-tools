#!/usr/bin/env python3
"""EA's RefPack (QFS) compression, as the game's .ast archives use it for the entries whose
flags have bit 1 set (attribdb_big.ast's ATTRIBDB_VLT and ATTRIBDB_BIN).

A stream starts with 0x10 0xFB and the uncompressed size, 3 bytes big-endian (with 0x80 in the
first byte, 4 bytes; with 0x01, a compressed size comes first, same width, and is skipped).
Then commands, each copying 0-3 (or up to 112) literal bytes and then a run from earlier
output:

    0xxxxxxx b1           literals b0 & 3, copy ((b0 >> 2) & 7) + 3 from offset
                          ((b0 & 0x60) << 3 | b1) + 1
    10xxxxxx b1 b2        literals b1 >> 6, copy (b0 & 0x3F) + 4 from offset
                          ((b1 & 0x3F) << 8 | b2) + 1
    110xxxxx b1 b2 b3     literals b0 & 3, copy ((b0 & 0x0C) << 6 | b3) + 5 from offset
                          ((b0 & 0x10) << 12 | b1 << 8 | b2) + 1
    111xxxxx (< 0xFC)     literals ((b0 & 0x1F) + 1) * 4, no copy
    0xFC-0xFF             literals b0 & 3, end of stream

    python tools/refpack.py d IN OUT      decompress
    python tools/refpack.py c IN OUT      compress
"""
import sys


def decompress(d):
    """The data of a RefPack stream. Raises ValueError when it isn't one."""
    if len(d) < 5 or d[1] != 0xFB or (d[0] & 0x3E) != 0x10:
        raise ValueError("not a RefPack stream (starts %s)" % d[:2].hex())
    n = 4 if d[0] & 0x80 else 3
    p = 2 + (n if d[0] & 0x01 else 0)
    size = int.from_bytes(d[p:p + n], "big")
    p += n
    out = bytearray()
    end = len(d)
    while p < end:
        b0 = d[p]
        if b0 < 0x80:
            b1 = d[p + 1]
            p += 2
            plain, copy, off = b0 & 3, ((b0 >> 2) & 7) + 3, ((b0 & 0x60) << 3 | b1) + 1
        elif b0 < 0xC0:
            b1, b2 = d[p + 1], d[p + 2]
            p += 3
            plain, copy, off = b1 >> 6, (b0 & 0x3F) + 4, ((b1 & 0x3F) << 8 | b2) + 1
        elif b0 < 0xE0:
            b1, b2, b3 = d[p + 1], d[p + 2], d[p + 3]
            p += 4
            plain, copy, off = b0 & 3, ((b0 & 0x0C) << 6 | b3) + 5, ((b0 & 0x10) << 12 | b1 << 8 | b2) + 1
        elif b0 < 0xFC:
            p += 1
            plain = ((b0 & 0x1F) + 1) * 4
            out += d[p:p + plain]
            p += plain
            continue
        else:
            p += 1
            plain = b0 & 3
            out += d[p:p + plain]
            p += plain
            break
        out += d[p:p + plain]
        p += plain
        s = len(out) - off
        if s < 0:
            raise ValueError("RefPack copy from before the start (offset %d at %d)" % (off, len(out)))
        if off >= copy:
            out += out[s:s + copy]
        else:
            for i in range(copy):
                out.append(out[s + i])
    if len(out) != size:
        raise ValueError("RefPack stream gave %d bytes, its header says %d" % (len(out), size))
    return bytes(out)


MAX_OFFSET = 131072
MAX_COPY = 1028
CHAIN = 24          # earlier positions tried for each match


def compress(data):
    """A RefPack stream of data (greedy matching over hash chains of 3-byte prefixes)."""
    data = bytes(data)
    n = len(data)
    out = bytearray()
    if n < 1 << 24:
        out += b"\x10\xfb" + n.to_bytes(3, "big")
    else:
        out += b"\x90\xfb" + n.to_bytes(4, "big")
    chains = {}
    lit = 0                 # start of the literals not written yet
    i = 0

    def literals(upto):
        """Write the pending literals in runs of 4-112, leaving 0-3 for the next command."""
        nonlocal lit
        while upto - lit >= 4:
            k = min(112, (upto - lit) & ~3)
            out.append(0xE0 + k // 4 - 1)
            out.extend(data[lit:lit + k])
            lit += k

    while i < n:
        best = 0
        boff = 0
        if i + 3 <= n:
            key = data[i:i + 3]
            prev = chains.get(key)
            if prev:
                maxl = min(MAX_COPY, n - i)
                for p in reversed(prev[-CHAIN:]):
                    off = i - p
                    if off > MAX_OFFSET:
                        break
                    l = 3
                    while l < maxl and data[p + l] == data[i + l]:
                        l += 1
                    if (off > 16384 and l < 5) or (off > 1024 and l < 4):
                        continue
                    if l > best:
                        best, boff = l, off
                        if l == maxl:
                            break
                prev.append(i)
                if len(prev) > 4 * CHAIN:
                    del prev[:2 * CHAIN]
            else:
                chains[key] = [i]
        if best < 3:
            i += 1
            continue
        literals(i)
        plain = i - lit
        o = boff - 1
        if best <= 10 and boff <= 1024:
            out += bytes(((o >> 3) & 0x60 | (best - 3) << 2 | plain, o & 0xFF))
        elif best <= 67 and boff <= 16384:
            out += bytes((0x80 | (best - 4), plain << 6 | o >> 8, o & 0xFF))
        else:
            c = best - 5
            out += bytes((0xC0 | (o >> 16 & 1) << 4 | (c >> 8 & 3) << 2 | plain, o >> 8 & 0xFF, o & 0xFF, c & 0xFF))
        out += data[lit:i]
        for j in range(i + 1, min(i + best, n - 2)):
            k = data[j:j + 3]
            c2 = chains.get(k)
            if c2 is None:
                chains[k] = [j]
            else:
                c2.append(j)
        i += best
        lit = i
    literals(n)
    out.append(0xFC | (n - lit))
    out += data[lit:n]
    return bytes(out)


def main(argv):
    if len(argv) != 4 or argv[1] not in ("c", "d"):
        print(__doc__)
        return 2
    data = open(argv[2], "rb").read()
    res = compress(data) if argv[1] == "c" else decompress(data)
    with open(argv[3], "wb") as f:
        f.write(res)
    print("%d -> %d bytes" % (len(data), len(res)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
