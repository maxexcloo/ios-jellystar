"""Check the pinned build-script rewrite without fetching any sources."""

import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tools.jelly_common import load

ROOT = Path(__file__).resolve().parents[1]
kernel = load("prepare_kernel", ROOT / "tools/prepare-kernel.py")


class BuildScriptTests(unittest.TestCase):
    def prepare(self, text):
        with tempfile.TemporaryDirectory() as directory:
            script = Path(directory) / "dxb/build.sh"
            script.parent.mkdir()
            script.write_text(text)
            with (
                mock.patch.object(kernel, "source", lambda path, spec: path),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                kernel.prepare(Path(directory), Path(directory))
            return script.read_text()

    def test_rewrites_the_architectures(self):
        text = self.prepare('make ARCHS="x86_64 arm64e" VALID_ARCHS="x86_64 arm64e" X')
        self.assertIn('ARCHS="arm64" VALID_ARCHS="arm64" ', text)
        self.assertIn("-mcpu=cortex-a53", text)
        self.assertNotIn("x86_64", text)

    def test_fails_when_the_expected_line_is_absent(self):
        with self.assertRaisesRegex(SystemExit, "build.sh: expected ARCHS="):
            self.prepare('make ARCHS="arm64e x86_64"')


if __name__ == "__main__":
    unittest.main()
