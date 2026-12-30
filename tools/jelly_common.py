"""Helpers shared by the host tools and their tests."""

import importlib.util
import struct
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"


def load(name, path):
    """Load a Python file whose name or location cannot be imported directly."""
    # Tools import their siblings as if they had been run as scripts.
    if str(TOOLS) not in sys.path:
        sys.path.insert(0, str(TOOLS))
    spec = importlib.util.spec_from_file_location(name, path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


def pins():
    return tomllib.loads((ROOT / "xnu/sources.toml").read_text())


def vendor_boot_header(data):
    """Return the fields the tools use; callers reject versions before v3."""
    if data[:8] != b"VNDRBOOT":
        raise SystemExit(f"not a vendor_boot image (magic {data[:8]!r})")
    # vendor_boot_img_hdr_v3/v4: magic, header_version, page_size,
    # kernel_addr, ramdisk_addr, vendor_ramdisk_size, cmdline[2048],
    # tags_addr, name[16], header_size, dtb_size, dtb_addr
    if len(data) < 2112:
        raise SystemExit(f"truncated vendor_boot header ({len(data):d} bytes)")
    version, page = struct.unpack_from("<II", data, 8)
    header_size = struct.unpack_from("<I", data, 2096)[0]
    if len(data) < header_size:
        raise SystemExit(
            f"truncated vendor_boot header ({len(data):d} of {header_size:d} bytes)"
        )
    return {
        "header_version": version,
        "header_size": header_size,
        "page_size": page,
        "vendor_ramdisk_size": struct.unpack_from("<I", data, 24)[0],
        "dtb_size": struct.unpack_from("<I", data, 2100)[0],
        "dtb_addr": struct.unpack_from("<Q", data, 2104)[0],
        "cmdline": data[28 : 28 + 2048].split(b"\0")[0].decode("utf-8", "replace"),
    }
