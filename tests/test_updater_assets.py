"""The updater must not downgrade a standalone install to the lightweight zip.

v1.5.4 shipped only `Bookbind-1.5.4-macos.zip`, the ~2 MB build that needs a
Homebrew Python and ffmpeg. `select_macos_asset` fell back to it for every Mac,
so a standalone copy that updated itself would lose its bundled engine.
"""

import importlib.util
import os
import sys
import tempfile
import types
import unittest
from unittest import mock


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

try:
    import mutagen  # noqa: F401
except ImportError:
    mutagen = types.ModuleType("mutagen")
    mutagen.File = lambda *a, **k: None
    sys.modules["mutagen"] = mutagen

SPEC = importlib.util.spec_from_file_location(
    "bookbind_app_updater", os.path.join(ROOT, "app.py"))
app = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(app)


def asset(name):
    return {"name": name,
            "browser_download_url": f"https://github.com/aghamorad/bookbind/releases/download/v9.9.9/{name}"}


FULL = [asset("Bookbind-9.9.9-macos.zip"),
        asset("Bookbind-9.9.9-macos-silicon.zip"),
        asset("Bookbind-9.9.9-macos-intel.zip"),
        asset("SHA256SUMS.txt")]
LIGHT_ONLY = [asset("Bookbind-9.9.9-macos.zip"), asset("SHA256SUMS.txt")]


class SelectMacosAssetTests(unittest.TestCase):
    def test_standalone_silicon_takes_silicon_build(self):
        name, url, sums = app.select_macos_asset(FULL, machine="arm64", bundled=True)
        self.assertEqual(name, "Bookbind-9.9.9-macos-silicon.zip")
        self.assertTrue(sums.endswith("SHA256SUMS.txt"))

    def test_standalone_intel_takes_intel_build(self):
        name, _, _ = app.select_macos_asset(FULL, machine="x86_64", bundled=True)
        self.assertEqual(name, "Bookbind-9.9.9-macos-intel.zip")

    def test_standalone_never_falls_back_to_lightweight_zip(self):
        for machine in ("arm64", "aarch64", "x86_64"):
            with self.subTest(machine=machine):
                name, url, sums = app.select_macos_asset(LIGHT_ONLY, machine=machine, bundled=True)
                self.assertIsNone(name)
                self.assertIsNone(url)
                self.assertTrue(sums.endswith("SHA256SUMS.txt"))

    def test_standalone_does_not_take_the_other_architecture(self):
        only_intel = [asset("Bookbind-9.9.9-macos.zip"), asset("Bookbind-9.9.9-macos-intel.zip")]
        name, _, _ = app.select_macos_asset(only_intel, machine="arm64", bundled=True)
        self.assertIsNone(name)

    def test_standalone_accepts_universal_build(self):
        uni = [asset("Bookbind-9.9.9-macos.zip"), asset("Bookbind-9.9.9-macos-universal.zip")]
        name, _, _ = app.select_macos_asset(uni, machine="arm64", bundled=True)
        self.assertEqual(name, "Bookbind-9.9.9-macos-universal.zip")

    def test_lightweight_still_uses_lightweight_zip_when_standalone_missing(self):
        for machine in ("arm64", "x86_64"):
            with self.subTest(machine=machine):
                name, _, _ = app.select_macos_asset(LIGHT_ONLY, machine=machine, bundled=False)
                self.assertEqual(name, "Bookbind-9.9.9-macos.zip")

    def test_lightweight_prefers_standalone_build_when_present(self):
        name, _, _ = app.select_macos_asset(FULL, machine="arm64", bundled=False)
        self.assertEqual(name, "Bookbind-9.9.9-macos-silicon.zip")
        name, _, _ = app.select_macos_asset(FULL, machine="x86_64", bundled=False)
        self.assertEqual(name, "Bookbind-9.9.9-macos-intel.zip")


class BundledDetectionTests(unittest.TestCase):
    def detect(self, here):
        with mock.patch.object(app, "HERE", here), \
                mock.patch.object(sys, "frozen", False, create=True):
            had = hasattr(sys, "_MEIPASS")
            saved = getattr(sys, "_MEIPASS", None)
            if had:
                del sys._MEIPASS
            try:
                return app.is_bundled_install()
            finally:
                if had:
                    sys._MEIPASS = saved

    def touch(self, path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write("")

    def test_frozen_server_is_bundled(self):
        with mock.patch.object(sys, "frozen", True, create=True):
            self.assertTrue(app.is_bundled_install())

    def test_pyinstaller_onedir_layout_is_bundled(self):
        # Contents/Resources/bin/{BookbindServer,ffmpeg,_internal/app.py}
        with tempfile.TemporaryDirectory() as tmp:
            res = os.path.join(tmp, "Bookbind.app", "Contents", "Resources")
            self.touch(os.path.join(res, "bin", "BookbindServer"))
            self.touch(os.path.join(res, "bin", "ffmpeg"))
            internal = os.path.join(res, "bin", "_internal")
            self.touch(os.path.join(internal, "app.py"))
            self.assertTrue(self.detect(internal))
            self.assertTrue(self.detect(os.path.join(res, "bin")))

    def test_lightweight_layout_is_not_bundled(self):
        # Contents/Resources/{app.py,static/}
        with tempfile.TemporaryDirectory() as tmp:
            res = os.path.join(tmp, "Bookbind.app", "Contents", "Resources")
            self.touch(os.path.join(res, "app.py"))
            self.touch(os.path.join(res, "static", "index.html"))
            self.assertFalse(self.detect(res))

    def test_checkout_is_not_bundled(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.touch(os.path.join(tmp, "app.py"))
            self.assertFalse(self.detect(tmp))


class UpdateCheckTests(unittest.TestCase):
    """End to end through check_self_update with the GitHub API stubbed."""

    def check(self, assets, bundled, machine):
        payload = {"tag_name": "v9.9.9", "assets": assets,
                   "html_url": "https://github.com/aghamorad/bookbind/releases/tag/v9.9.9"}

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                import json
                return json.dumps(payload).encode()

        with mock.patch.object(app, "version", return_value="1.5.4"), \
                mock.patch.object(app, "is_bundled_install", return_value=bundled), \
                mock.patch.object(app.platform, "machine", return_value=machine), \
                mock.patch.object(app.urllib.request, "urlopen", return_value=Resp()):
            return app.check_self_update()

    def test_standalone_sees_no_update_when_release_has_only_lightweight_zip(self):
        info = self.check(LIGHT_ONLY, bundled=True, machine="arm64")
        self.assertFalse(info["updateAvailable"])
        self.assertIsNone(info["downloadUrl"])

    def test_lightweight_sees_update_when_release_has_only_lightweight_zip(self):
        info = self.check(LIGHT_ONLY, bundled=False, machine="arm64")
        self.assertTrue(info["updateAvailable"])
        self.assertEqual(info["assetName"], "Bookbind-9.9.9-macos.zip")

    def test_standalone_updates_to_standalone_build(self):
        info = self.check(FULL, bundled=True, machine="x86_64")
        self.assertTrue(info["updateAvailable"])
        self.assertEqual(info["assetName"], "Bookbind-9.9.9-macos-intel.zip")


if __name__ == "__main__":
    unittest.main()
