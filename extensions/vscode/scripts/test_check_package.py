import json
import runpy
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
check_package = runpy.run_path(str(HERE / "check-package.py"))["check_package"]


class PackageTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.vsix = Path(directory.name) / "test.vsix"
        self.engine = self.vsix.with_name("cgc-windows.exe")
        self.engine.write_bytes(b"test-engine")

    def build(self, include_engine=True, **overrides):
        manifest = json.loads((HERE.parent / "package.json").read_text(encoding="utf-8"))
        with ZipFile(self.vsix, "w") as archive:
            archive.writestr("extension.vsixmanifest", "fixture")
            archive.writestr("extension/package.json", json.dumps({**manifest, **overrides}))
            archive.writestr("extension/out/extension.js", "fixture")
            if include_engine:
                archive.write(self.engine, "extension/bin/" + self.engine.name)

    def test_valid_package(self):
        self.build()
        self.assertIn(self.engine.name, check_package(self.vsix, self.engine))

    def test_missing_engine(self):
        self.build(include_engine=False)
        with self.assertRaisesRegex(ValueError, "Missing"):
            check_package(self.vsix, self.engine)

    def test_stale_engine(self):
        self.build()
        self.engine.write_bytes(b"different")
        with self.assertRaisesRegex(ValueError, "differs"):
            check_package(self.vsix, self.engine)

    def test_changed_publisher(self):
        self.build(publisher="other")
        with self.assertRaisesRegex(ValueError, "publisher"):
            check_package(self.vsix, self.engine)


if __name__ == "__main__":
    unittest.main()
