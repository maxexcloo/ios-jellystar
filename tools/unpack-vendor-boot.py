#!/usr/bin/env python3
"""Split the vendor ramdisk out of a boot image header v3/v4 vendor_boot.

  unpack-vendor-boot.py vendor_boot.img [--out DIR]

Writes DIR/vendor_ramdisk.bin (default DIR = alongside the input);
tools/extract-dt.py owns the DTB.

Why not just reuse mkbootimg: the vendor ramdisk here is LZ4 *legacy* frames,
which mkbootimg's python helpers do not care about but python-lz4 refuses
(lz4.frame expects the modern frame format). So the split is done here and the
decode is left to `lz4 -l -d` in tools/unpack-vendor-ramdisk.sh.
"""

import argparse
import os
import sys
from pathlib import Path

from jelly_common import vendor_boot_header


def split(path, out):
    with open(path, "rb") as f:
        header = vendor_boot_header(f.read(4096))
        version, size = header["header_version"], header["vendor_ramdisk_size"]
        if version < 3:
            sys.exit(
                f"header v{version:d} has no vendor ramdisk table; only v3/v4 handled"
            )
        # The ramdisk starts on the first page boundary after the header.
        page = header["page_size"]
        f.seek((header["header_size"] + page - 1) // page * page)
        ramdisk = f.read(size)
    if len(ramdisk) < size:
        sys.exit(f"truncated vendor ramdisk ({len(ramdisk):d} of {size:d} bytes)")

    os.makedirs(out, exist_ok=True)
    path = Path(out) / "vendor_ramdisk.bin"
    path.write_bytes(ramdisk)
    print(f"wrote {path}: v{version:d} header, {size:#x} bytes")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    split(a.image, a.out or os.path.dirname(os.path.abspath(a.image)))


if __name__ == "__main__":
    main()
