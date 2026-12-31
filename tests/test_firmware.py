"""Host tests for the firmware parsers, using synthetic images only.

The test marked expectedFailure records a known parser defect.
"""

import contextlib
import io
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tools.jelly_common import load

ROOT = Path(__file__).resolve().parents[1]
fdt = load("fdt_reader", ROOT / "tools/fdt.py")
extract = load("extract_dt", ROOT / "tools/extract-dt.py")
panel = load("panel_init", ROOT / "tools/panel-init.py")
unpack = load("unpack_vendor_boot", ROOT / "tools/unpack-vendor-boot.py")
checker = load("check_facts", ROOT / "tools/check-facts.py")


def pad(data, size=4):
    return data + bytes(-len(data) % size)


def cells(*values):
    return struct.pack(f">{len(values)}I", *values)


def device_tree(nodes):
    """Build an FDT from {path: {property: bytes}}, creating parent nodes."""
    root = ({}, {})
    for path, props in nodes.items():
        node = root
        for name in path.strip("/").split("/") if path != "/" else ():
            node = node[1].setdefault(name, ({}, {}))
        node[0].update(props)
    names = bytearray()

    def emit(name, node):
        # A NOP token is legal between any two structure tokens.
        out = cells(1) + pad(name.encode() + b"\0") + cells(4)
        for key, value in node[0].items():
            out += cells(3, len(value), len(names)) + pad(value)
            names.extend(key.encode() + b"\0")
        return out + b"".join(emit(*child) for child in node[1].items()) + cells(2)

    body = emit("", root) + cells(9)
    strings = 56 + len(body)
    header = cells(
        0xD00DFEED, strings + len(names), 56, strings, 40, 17, 16, 0, len(names)
    )
    return (header + cells(len(body))).ljust(56, b"\0") + body + bytes(names)


def dtbo(*blobs, relative=False):
    table = 32 + 32 * len(blobs)
    entries, body = b"", b""
    for blob in blobs:
        offset = len(body) + (0 if relative else table)
        # Relative offsets start at the end of the 32-byte header.
        offset += 32 * len(blobs) if relative else 0
        entries += cells(len(blob), offset, 0, 0, 0, 0, 0, 0)
        body += pad(blob)
    header = cells(0xD7B7AB1E, table + len(body), 32, 32, len(blobs), 32, 4096, 0)
    return header + entries + body


def vendor_boot(ramdisk, dtb, version=4, page=4096, gap=0):
    size = 2112 if version == 3 else 2128
    header = struct.pack(
        "<8s5I2048sI16sIIQ",
        b"VNDRBOOT",
        version,
        page,
        0x40000000,
        0x66F00000,
        len(ramdisk),
        b"bootopt=64S3 quiet",
        0x47C80000,
        b"synthetic",
        size,
        len(dtb),
        0x47C80000,
    ).ljust(size, b"\0")
    return pad(header, page) + pad(ramdisk, page) + pad(bytes(gap) + dtb, page)


def elf(rodata, symbols):
    """Build an ELF64 with (name, section, type, offset, size) symbols.

    Sections are 1 .rodata, 2 .bss, 3 .symtab, 4 .strtab and 5 .shstrtab.
    """
    strings, table = bytearray(b"\0"), bytes(24)
    for name, section, kind, offset, size in symbols:
        table += struct.pack("<IBBHQQ", len(strings), kind, 0, section, offset, size)
        strings.extend(name.encode() + b"\0")
    names = b"\0.rodata\0.bss\0.symtab\0.strtab\0.shstrtab\0"
    layout = [
        (".rodata", 1, 2, rodata, 0, 0),
        (".bss", 8, 2, b"", 0, 0),
        (".symtab", 2, 0, table, 4, 24),
        (".strtab", 3, 0, bytes(strings), 0, 0),
        (".shstrtab", 3, 0, names, 0, 0),
    ]
    body, headers = b"", bytes(64)
    for name, kind, flags, data, link, entry in layout:
        size = 64 if kind == 8 else len(data)
        headers += struct.pack(
            "<IIQQQQIIQQ",
            names.index(name.encode() + b"\0"),
            kind,
            flags,
            0,
            64 + len(body),
            size,
            link,
            0,
            8,
            entry,
        )
        body += pad(data, 8)
    header = bytearray(64)
    header[:7] = b"\x7fELF\x02\x01\x01"
    struct.pack_into("<Q", header, 0x28, 64 + len(body))
    struct.pack_into("<HHH", header, 0x3A, 64, 6, 5)
    return bytes(header) + body + headers


class FirmwareTestCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)

    def file(self, name, data):
        path = self.dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return str(path)

    def run_tool(self, function, *args):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = function(*args)
        return status, output.getvalue()


TREE = {
    "/": {"model": b"Synthetic\0"},
    "/soc/uart@1000": {"reg": cells(0, 0x1000, 0, 0x100), "dma-coherent": b""},
    "/chosen": {"bootargs": b"quiet\0"},
}


class FdtTests(FirmwareTestCase):
    def test_walk_yields_nested_paths_and_values(self):
        self.assertEqual(
            list(fdt.walk(device_tree(TREE))),
            [
                ("/", "model", b"Synthetic\0"),
                ("/soc/uart@1000", "reg", cells(0, 0x1000, 0, 0x100)),
                ("/soc/uart@1000", "dma-coherent", b""),
                ("/chosen", "bootargs", b"quiet\0"),
            ],
        )

    def test_walk_rejects_bad_magic_and_token(self):
        with self.assertRaisesRegex(SystemExit, "bad FDT magic"):
            list(fdt.walk(bytes(64)))
        data = bytearray(device_tree(TREE))
        data[56:60] = cells(7)
        with self.assertRaisesRegex(SystemExit, "bad FDT token 0x7 at 56"):
            list(fdt.walk(bytes(data)))

    def test_dtbo_accepts_absolute_and_header_relative_offsets(self):
        blobs = [
            device_tree({"/": {"entry": cells(1)}}),
            device_tree({"/": {"entry-two": cells(2)}}),
        ]
        for relative in (False, True):
            with self.subTest(relative=relative):
                self.assertEqual(
                    list(fdt.blobs(dtbo(*blobs, relative=relative))),
                    [("dtbo[0]", blobs[0]), ("dtbo[1]", blobs[1])],
                )

    def test_blobs_rejects_other_files_and_warns_when_truncated(self):
        with self.assertRaisesRegex(SystemExit, "not a DTB or DTBO"):
            list(fdt.blobs(b"ANDROID!"))
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            list(fdt.blobs(dtbo(device_tree(TREE))[:-4]))
        self.assertIn("warning: DTBO claims", errors.getvalue())

    def test_values(self):
        self.assertEqual(fdt.fmt(b""), "(empty)")
        self.assertEqual(fdt.fmt(b"okay\0"), "'okay'")
        self.assertEqual(fdt.fmt(cells(0, 0x1000)), "0000000000001000")
        self.assertEqual(fdt.fmt(b"\xff\xfe"), "fffe")
        self.assertEqual(fdt.u32s(cells(1, 0x80000000) + b"\1"), [1, 0x80000000])

    def test_commands(self):
        path = self.file("tree.dtb", device_tree(TREE))
        status, text = self.run_tool(fdt.main, ["get", path, "/chosen", "bootargs"])
        self.assertEqual((status, text), (0, "'quiet'\n"))
        status, text = self.run_tool(fdt.main, ["get", path, "/missing"])
        self.assertEqual((status, text), (1, ""))
        _, text = self.run_tool(fdt.main, ["show", path, "/soc"])
        self.assertIn("/soc/uart@1000", text)
        self.assertNotIn("/chosen", text)
        _, text = self.run_tool(fdt.main, ["nodes", path, "uart"])
        self.assertEqual(text, "/soc/uart@1000\n")

    def test_nodes_lists_nodes_without_properties(self):
        path = self.file("tree.dtb", device_tree(TREE))
        _, text = self.run_tool(fdt.main, ["nodes", path])
        self.assertIn("/soc", text.splitlines())

    def test_string_lists_stay_text(self):
        self.assertEqual(fdt.fmt(b"vendor,uart\0ns16550\0"), "'vendor,uart', 'ns16550'")
        self.assertEqual(fdt.fmt(b"A\0BC"), "41004243")

    def test_get_without_a_path_prints_usage(self):
        path = self.file("tree.dtb", device_tree(TREE))
        with self.assertRaises(SystemExit):
            fdt.main(["get", path])


class VendorBootTests(FirmwareTestCase):
    RAMDISK = bytes(range(256)) * 20
    DTB = device_tree({"/": {"model": b"Synthetic\0"}})

    def test_extracts_dtb_and_header(self):
        for version, gap in ((3, 0), (4, 0), (4, 64)):
            with self.subTest(version=version, gap=gap):
                dtb, header = extract.parse_vendor_boot(
                    vendor_boot(self.RAMDISK, self.DTB, version, gap=gap)
                )
                self.assertEqual(dtb, self.DTB)
                self.assertEqual(
                    header,
                    {
                        "header_version": version,
                        "header_size": 2112 if version == 3 else 2128,
                        "page_size": 4096,
                        "vendor_ramdisk_size": len(self.RAMDISK),
                        "dtb_size": len(self.DTB),
                        "dtb_addr": 0x47C80000,
                        "cmdline": "bootopt=64S3 quiet",
                    },
                )

    def test_extracts_dtb_after_a_multi_page_header(self):
        # The 2128-byte header fills two 2048-byte pages. A one-page assumption
        # starts the search in the ramdisk's last page and finds the decoy.
        decoy = device_tree({"/": {"model": b"Different\0"}})
        image = vendor_boot(self.RAMDISK + decoy, self.DTB, page=2048)
        self.assertEqual(extract.parse_vendor_boot(image)[0], self.DTB)

    def test_extract_writes_dtb_and_dtbo(self):
        overlay = dtbo(self.DTB, self.DTB)
        image = self.file("vendor_boot.img", vendor_boot(self.RAMDISK, self.DTB))
        out = self.dir / "fw"
        status, text = self.run_tool(
            extract.main,
            [image, self.file("dtbo.img", overlay), "--out", str(out)],
        )
        self.assertEqual(status, 0)
        self.assertIn("2 overlay entries", text)
        self.assertEqual((out / "jellystar.dtb").read_bytes(), self.DTB)
        self.assertEqual((out / "dtbo.img").read_bytes(), overlay)

    def test_extract_rejects_unusable_images(self):
        with self.assertRaisesRegex(SystemExit, "not a vendor_boot image"):
            extract.parse_vendor_boot(b"ANDROID!".ljust(4096, b"\0"))
        with self.assertRaisesRegex(SystemExit, "header v2 has no DTB"):
            extract.parse_vendor_boot(vendor_boot(self.RAMDISK, self.DTB, 2))
        with self.assertRaisesRegex(SystemExit, "no FDT at 0x3000"):
            extract.parse_vendor_boot(vendor_boot(self.RAMDISK, bytes(64)))
        image = self.file("vendor_boot.img", vendor_boot(self.RAMDISK, self.DTB))
        with (
            self.assertRaisesRegex(SystemExit, "not a DTBO"),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            extract.main(
                [image, self.file("bad.img", self.DTB), "--out", str(self.dir)]
            )

    def split(self, image):
        path = self.file("vendor_boot.img", image)
        self.run_tool(unpack.split, path, str(self.dir / "out"))
        return (self.dir / "out/vendor_ramdisk.bin").read_bytes()

    def test_splits_ramdisk(self):
        for version in (3, 4):
            with self.subTest(version=version):
                image = vendor_boot(self.RAMDISK, self.DTB, version)
                self.assertEqual(self.split(image), self.RAMDISK)

    def test_split_rejects_other_images(self):
        with self.assertRaisesRegex(SystemExit, "not a vendor_boot image"):
            self.split(b"ANDROID!".ljust(4096, b"\0"))
        with self.assertRaisesRegex(SystemExit, "header v2 has no vendor ramdisk"):
            self.split(vendor_boot(self.RAMDISK, self.DTB, 2))

    def test_splits_ramdisk_after_a_multi_page_header(self):
        # The 2128-byte header fills two 2048-byte pages.
        image = vendor_boot(self.RAMDISK, self.DTB, page=2048)
        self.assertEqual(self.split(image), self.RAMDISK)

    def test_rejects_a_truncated_header(self):
        for version, size in ((3, 100), (4, 2120)):
            image = vendor_boot(self.RAMDISK, self.DTB, version)[:size]
            for parse in (self.split, extract.parse_vendor_boot):
                with (
                    self.subTest(size=size, parse=parse.__name__),
                    self.assertRaisesRegex(SystemExit, "truncated vendor_boot header"),
                ):
                    parse(image)

    def test_split_rejects_a_truncated_ramdisk(self):
        with self.assertRaisesRegex(SystemExit, "truncated vendor ramdisk"):
            self.split(vendor_boot(self.RAMDISK, self.DTB)[:5000])

    def test_extract_rejects_a_truncated_dtb(self):
        image = vendor_boot(self.RAMDISK, self.DTB)
        end = image.index(self.DTB) + len(self.DTB)
        with self.assertRaisesRegex(SystemExit, "truncated DTB"):
            extract.parse_vendor_boot(image[: end - 8])


class PanelTests(FirmwareTestCase):
    PREFIX = "ST7701S_Z30043_init.d"
    # Active size, clock, then drm_display_mode's horizontal and vertical
    # fields: active, sync start, sync end, total. Every porch is distinct.
    TIMING = struct.pack(
        "<3I12H", 854, 480, 28000, 480, 494, 504, 522, 0, 854, 872, 874, 894, 0, 0, 0
    )

    def module(self, rodata=None):
        rodata = b"\x11\xff\x77\x01\0\0" + self.TIMING if rodata is None else rodata
        return elf(
            rodata,
            [
                (self.PREFIX, 1, 1, 0, 1),
                (self.PREFIX + ".1", 1, 1, 1, 3),
                (self.PREFIX + ".2", 2, 1, 0, 4),  # .bss has no bytes
                (self.PREFIX + ".3", 1, 2, 0, 1),  # a function
                (self.PREFIX + ".4", 0, 1, 0, 1),  # undefined
                ("unrelated", 1, 1, 0, 1),
            ],
        )

    def test_sections(self):
        found = panel.sections(self.module())
        self.assertEqual(
            [s["name"] for s in found],
            ["", ".rodata", ".bss", ".symtab", ".strtab", ".shstrtab"],
        )

    def test_decodes_only_initialised_sequence_objects(self):
        data = self.module()
        self.assertEqual(
            panel.decode_sequence(data, panel.sections(data), self.PREFIX),
            [
                (self.PREFIX, 0x11, b""),
                (self.PREFIX + ".1", 0xFF, b"\x77\x01"),
            ],
        )

    def test_timing_needs_a_plausible_clock(self):
        data = self.module()
        hits = panel.find_timing(data, panel.sections(data), 480, 854)
        self.assertEqual([(offset, clock) for _, offset, clock in hits], [(6, 28000)])
        data = self.module(struct.pack("<3I", 854, 480, 5).ljust(48, b"\0"))
        self.assertEqual(panel.find_timing(data, panel.sections(data), 480, 854), [])

    def report(self, data):
        with mock.patch("sys.argv", ["panel-init.py", self.file("panel.ko", data)]):
            return self.run_tool(panel.main)

    def test_report(self):
        status, text = self.report(self.module())
        self.assertEqual(status, 0)
        self.assertIn("2 objects", text)
        self.assertIn("hactive=480 vactive=854 clock=28000 kHz", text)
        self.assertRegex(text, r"h: .*sync=10 .*total=522")
        self.assertRegex(text, r"v: .*sync=2 .*total=894")
        self.assertIn("= 60.00 Hz", text)
        self.assertNotIn("NOTE", text)

    def test_report_fails_without_a_sequence(self):
        status, text = self.report(elf(bytes(48), []))
        self.assertEqual(status, 1)
        self.assertIn("none found", text)

    @unittest.expectedFailure
    def test_report_names_porches_as_drm_does(self):
        # The front porch precedes sync; the back porch follows it.
        _, text = self.report(self.module())
        self.assertIn("h: bp=18 sync=10 fp=14 total=522", text)
        self.assertIn("v: bp=20 sync=2 fp=18 total=894", text)

    def test_timing_ignores_a_size_pair_at_the_section_end(self):
        data = self.module(bytes(40) + struct.pack("<2I", 854, 480))
        self.assertEqual(panel.find_timing(data, panel.sections(data), 480, 854), [])


class CheckFactsTests(FirmwareTestCase):
    CONF = str(ROOT / "shim/soc.args")
    BOOTARGS = (
        b"quiet ramoops.mem_address=0x48090000 ramoops.mem_size=0xe0000 "
        b"ramoops.console_size=0x40000 ramoops.pmsg_size=0x10000\0"
    )

    def setUp(self):
        super().setUp()
        # load() reads an optional live capture below ROOT.
        patch = mock.patch.object(checker, "ROOT", str(self.dir))
        patch.start()
        self.addCleanup(patch.stop)

    def trees(self):
        """Encode soc.args as the trees that RULES reads it back from."""
        facts = checker.boot.facts(self.CONF)
        values = {}
        for key, (source, node, prop, kind, index) in checker.RULES.items():
            want = checker.want_list(facts[key])
            words = values.setdefault((source, node, prop), {})
            if kind == "reg64":
                words[2 * index], words[2 * index + 1] = divmod(want[0], 1 << 32)
            elif kind == "u32":
                words[index] = want[0]
            elif kind == "intid":
                words[4 * index], words[4 * index + 1] = 1, want[0] - 16
                words[4 * index + 3] = 0
            else:
                for i, number in enumerate(want):
                    words[4 * i + 1], words[4 * i + 3] = number, 0
        trees = {"dtb": {}, "dtbo": {}, "live": {}}
        for (source, node, prop), words in values.items():
            data = cells(*(words.get(i, 0) for i in range(max(words) + 1)))
            trees[source].setdefault(node, {})[prop] = data
        for mpidr in checker.want_list(facts["soc_cpu_mpidr"]):
            trees["dtb"][f"/cpus/cpu@{mpidr:x}"] = {"reg": cells(mpidr)}
        return trees

    def check(self, trees):
        self.file("fw/jellystar.dtb", device_tree(trees["dtb"]))
        # Facts may sit in any overlay entry.
        overlay = device_tree(trees["dtbo"])
        self.file("fw/dtbo.img", dtbo(device_tree({"/": {}}), overlay))
        if "live" in trees:
            self.file("recon/live.dtb", device_tree(trees["live"]))
        status, text = self.run_tool(
            checker.main, ["--fw", str(self.dir / "fw"), "--conf", self.CONF]
        )
        return status, {line.split()[0]: line for line in text.splitlines() if line}

    def test_matching_trees_pass_and_missing_live_tree_skips(self):
        trees = self.trees()
        del trees["live"]
        status, rows = self.check(trees)
        self.assertEqual(status, 0, rows)
        for key, rule in checker.RULES.items():
            expected = "SKIP" if rule[0] == "live" else "ok"
            self.assertEqual(rows[key].split()[1], expected, rows[key])
        self.assertEqual(rows["soc_cpu_mpidr"].split()[1], "ok")
        self.assertIn("requires the saved live DT", rows["soc_pmsg"])

    def test_live_rules_are_checked(self):
        trees = self.trees()
        _, rows = self.check(trees)
        for key in checker.RULES:
            self.assertEqual(rows[key].split()[1], "ok", rows[key])

    def test_reports_mismatch_missing_and_short_values(self):
        trees = self.trees()
        trees["dtb"]["/timer"]["clock-frequency"] = cells(1)
        trees["dtb"]["/soc/ufshci@11270000"]["reg"] = cells(0, 0x11270000)
        del trees["dtb"]["/soc/mali@13000000"]
        trees["dtb"]["/cpus/cpu@f00"] = {"reg": cells(0xF00)}
        del trees["live"]
        status, rows = self.check(trees)
        self.assertEqual(status, 1)
        self.assertIn("MISMATCH dt=0x1 ", rows["soc_timebase"])
        self.assertIn(" ok ", rows["soc_ufs"])
        self.assertIn("too short for index 1", rows["soc_ufs_size"])
        self.assertIn("MISSING /soc/mali@13000000", rows["soc_gpu"])
        self.assertIn("MISMATCH", rows["soc_cpu_mpidr"])

    def test_requires_firmware_files(self):
        with self.assertRaisesRegex(SystemExit, "missing .*jellystar.dtb"):
            checker.load(str(self.dir / "fw"))

    def test_decodes_property_kinds(self):
        registers = cells(1, 0x2000, 0, 0x100)
        self.assertEqual(checker.got_for(registers, "reg64", 0), [0x100002000])
        self.assertEqual(checker.got_for(registers, "reg64", None), [0x100002000, 256])
        self.assertEqual(checker.got_for(registers, "u32", 1), [0x2000])
        with self.assertRaises(IndexError):
            checker.got_for(registers, "reg64", 2)
        interrupts = cells(0, 70, 4, 0, 1, 11, 8, 0, 0, 71, 4, 0)
        self.assertEqual(checker.got_for(interrupts, "spis", None), [70, 71])
        self.assertEqual(checker.got_for(interrupts, "intid", 1), [27])
        self.assertEqual(checker.got_for(interrupts, "intid", 0), [])
        with self.assertRaises(IndexError):
            checker.got_for(interrupts, "intid", 3)

    def test_derives_ramoops_and_dram_values(self):
        trees = {
            "live": [
                {
                    "/chosen": {"bootargs": self.BOOTARGS},
                    "/reserved-memory/mblock-1-dramc-rk0": {
                        "reg": cells(0, 0x7FFFF000, 0, 0x1000)
                    },
                    "/reserved-memory/mblock-2-dramc-rk1": {
                        "reg": cells(1, 0x3FFFF000, 0, 0x1000)
                    },
                }
            ]
        }
        for key, expected in {
            "soc_pmsg": 0x48160000,
            "soc_pmsg_size": 0x10000,
            # Linux's default 4 KiB ftrace zone sits between console and pmsg.
            "soc_console": 0x4811F000,
            "soc_console_size": 0x40000,
            "soc_dram_kernel_base": 0x80000000,
            "soc_dram_kernel_size": 0xBFFF0000,
        }.items():
            with self.subTest(key=key):
                self.assertEqual(checker.derived_value(trees, key), expected)
        self.assertIsNone(checker.derived_value({}, "soc_pmsg"))


if __name__ == "__main__":
    unittest.main()
