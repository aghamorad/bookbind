"""The updater must not downgrade a standalone install to the lightweight zip,
while still preserving exact tag, owner-URL, and SHA256SUMS.txt verification.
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


TAG = "v9.9.9"


def asset(name, tag=TAG, base=None):
    root = base or f"https://github.com/aghamorad/bookbind/releases/download/{tag}/"
    return {"name": name, "browser_download_url": root + name}


FULL = [
    asset("Bookbind-9.9.9-macos.zip"),
    asset("Bookbind-9.9.9-macos-silicon.zip"),
    asset("Bookbind-9.9.9-macos-intel.zip"),
    asset("SHA256SUMS.txt"),
]
LIGHT_ONLY = [asset("Bookbind-9.9.9-macos.zip"), asset("SHA256SUMS.txt")]


class SelectMacosAssetTests(unittest.TestCase):
    def test_standalone_silicon_takes_silicon_build(self):
        name, url, sums = app.select_macos_asset(FULL, machine="arm64", tag=TAG, bundled=True)
        self.assertEqual(name, "Bookbind-9.9.9-macos-silicon.zip")
        self.assertTrue(url.endswith("/Bookbind-9.9.9-macos-silicon.zip"))
        self.assertTrue(sums.endswith("/SHA256SUMS.txt"))

    def test_standalone_intel_takes_intel_build(self):
        name, _, _ = app.select_macos_asset(FULL, machine="x86_64", tag=TAG, bundled=True)
        self.assertEqual(name, "Bookbind-9.9.9-macos-intel.zip")

    def test_standalone_never_falls_back_to_lightweight_zip(self):
        for machine in ("arm64", "aarch64", "x86_64"):
            with self.subTest(machine=machine):
                name, url, sums = app.select_macos_asset(LIGHT_ONLY, machine=machine, tag=TAG, bundled=True)
                self.assertIsNone(name)
                self.assertIsNone(url)
                self.assertIsNone(sums)

    def test_standalone_does_not_take_the_other_architecture(self):
        only_intel = [
            asset("Bookbind-9.9.9-macos.zip"),
            asset("Bookbind-9.9.9-macos-intel.zip"),
            asset("SHA256SUMS.txt"),
        ]
        name, _, _ = app.select_macos_asset(only_intel, machine="arm64", tag=TAG, bundled=True)
        self.assertIsNone(name)

    def test_standalone_accepts_universal_build(self):
        uni = [
            asset("Bookbind-9.9.9-macos.zip"),
            asset("Bookbind-9.9.9-macos-universal.zip"),
            asset("SHA256SUMS.txt"),
        ]
        name, url, sums = app.select_macos_asset(uni, machine="arm64", tag=TAG, bundled=True)
        self.assertEqual(name, "Bookbind-9.9.9-macos-universal.zip")
        self.assertTrue(app.is_allowed_update_url(url))
        self.assertTrue(sums.endswith("/SHA256SUMS.txt"))

    def test_lightweight_still_uses_lightweight_zip_when_standalone_missing(self):
        for machine in ("arm64", "x86_64"):
            with self.subTest(machine=machine):
                name, url, sums = app.select_macos_asset(LIGHT_ONLY, machine=machine, tag=TAG, bundled=False)
                self.assertEqual(name, "Bookbind-9.9.9-macos.zip")
                self.assertTrue(app.is_allowed_update_url(url))
                self.assertTrue(sums.endswith("/SHA256SUMS.txt"))

    def test_lightweight_prefers_standalone_build_when_present(self):
        name, _, _ = app.select_macos_asset(FULL, machine="arm64", tag=TAG, bundled=False)
        self.assertEqual(name, "Bookbind-9.9.9-macos-silicon.zip")
        name, _, _ = app.select_macos_asset(FULL, machine="x86_64", tag=TAG, bundled=False)
        self.assertEqual(name, "Bookbind-9.9.9-macos-intel.zip")

    def test_missing_tag_or_spoofed_url_rejected_even_for_lightweight(self):
        self.assertEqual(app.select_macos_asset(LIGHT_ONLY, machine="arm64", bundled=False), (None, None, None))
        spoofed = [
            asset("Bookbind-9.9.9-macos.zip", base="https://evil.invalid/download/v9.9.9/"),
            asset("SHA256SUMS.txt"),
        ]
        self.assertEqual(app.select_macos_asset(spoofed, machine="arm64", tag=TAG, bundled=False), (None, None, None))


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
        with tempfile.TemporaryDirectory() as tmp:
            res = os.path.join(tmp, "Bookbind.app", "Contents", "Resources")
            self.touch(os.path.join(res, "bin", "BookbindServer"))
            self.touch(os.path.join(res, "bin", "ffmpeg"))
            internal = os.path.join(res, "bin", "_internal")
            os.makedirs(internal, exist_ok=True)
            self.assertTrue(self.detect(internal))

    def test_lightweight_bundle_layout_is_not_bundled(self):
        with tempfile.TemporaryDirectory() as tmp:
            res = os.path.join(tmp, "Bookbind.app", "Contents", "Resources")
            os.makedirs(res, exist_ok=True)
            self.assertFalse(self.detect(res))


class CheckSelfUpdateHeadFallbackTests(unittest.TestCase):
    SUM_UNI = "a" * 64
    SUM_LIGHT = "b" * 64
    SUM_INTEL = "c" * 64

    def run_fallback(self, sums_body, machine="arm64", bundled=True, tag="v9.9.9"):
        calls = []
        tag_url = f"{app._RELEASES}/tag/{tag}"
        sums_url = f"{app._RELEASES}/download/{tag}/SHA256SUMS.txt"

        def fake_fetch(url, limit, sink=None, method="GET"):
            calls.append((method, url, limit))
            if url.startswith("https://api.github.com/"):
                raise OSError("API rate-limited")
            if method == "HEAD" and url == f"{app._RELEASES}/latest":
                return tag_url
            if url == sums_url:
                if isinstance(sums_body, Exception):
                    raise sums_body
                return sums_body.encode("utf-8")
            raise AssertionError(f"Unexpected fetch: {method} {url}")

        with mock.patch.object(app, "version", return_value="1.5.5"), \
                mock.patch.object(app, "_release_fetch", side_effect=fake_fetch), \
                mock.patch.object(app, "is_bundled_install", return_value=bundled), \
                mock.patch.object(app.platform, "machine", return_value=machine):
            with app._REVIEW_LOCK:
                app._REVIEWS.clear()
            res = app.check_self_update()
            with app._REVIEW_LOCK:
                review = app._REVIEWS.get(res.get("reviewId"))
        return res, review, calls

    def test_api_failure_with_universal_only_release_succeeds_for_bundled(self):
        body = f"{self.SUM_UNI}  Bookbind-9.9.9-macos-universal.zip\n"
        res, review, calls = self.run_fallback(body, machine="arm64", bundled=True)
        self.assertTrue(res["updateAvailable"])
        self.assertEqual(res["assetName"], "Bookbind-9.9.9-macos-universal.zip")
        self.assertIsNotNone(review)
        self.assertEqual(review[0], "Bookbind-9.9.9-macos-universal.zip")
        self.assertEqual(review[1], f"{app._RELEASES}/download/v9.9.9/Bookbind-9.9.9-macos-universal.zip")
        self.assertEqual(review[2], self.SUM_UNI)
        # SHA256SUMS.txt fetched once, bounded to 256 KiB
        sums_calls = [c for c in calls if c[1].endswith("/SHA256SUMS.txt")]
        self.assertEqual(len(sums_calls), 1)
        self.assertEqual(sums_calls[0][2], 256 * 1024)

    def test_api_failure_with_lightweight_only_succeeds_for_nonbundled(self):
        body = f"{self.SUM_LIGHT}  Bookbind-9.9.9-macos.zip\n"
        res, review, _ = self.run_fallback(body, machine="arm64", bundled=False)
        self.assertTrue(res["updateAvailable"])
        self.assertEqual(res["assetName"], "Bookbind-9.9.9-macos.zip")
        self.assertIsNotNone(review)
        self.assertEqual(review[2], self.SUM_LIGHT)

    def test_api_failure_with_lightweight_only_never_downgrades_bundled(self):
        body = f"{self.SUM_LIGHT}  Bookbind-9.9.9-macos.zip\n"
        res, review, _ = self.run_fallback(body, machine="arm64", bundled=True)
        self.assertFalse(res["updateAvailable"])
        self.assertIsNone(review)
        self.assertIn("error", res)

    def test_api_failure_with_wrong_arch_only_fails_closed_for_bundled(self):
        body = f"{self.SUM_INTEL}  Bookbind-9.9.9-macos-intel.zip\n"
        res, review, _ = self.run_fallback(body, machine="arm64", bundled=True)
        self.assertFalse(res["updateAvailable"])
        self.assertIsNone(review)
        self.assertIn("error", res)

    def test_api_failure_with_missing_checksum_file_fails_closed(self):
        res, review, _ = self.run_fallback(OSError("404"), machine="arm64", bundled=True)
        self.assertFalse(res["updateAvailable"])
        self.assertIsNone(review)
        self.assertIn("error", res)

    def test_api_failure_with_ambiguous_checksum_fails_closed(self):
        body = (
            f"{self.SUM_UNI}  Bookbind-9.9.9-macos-universal.zip\n"
            f"{self.SUM_LIGHT}  Bookbind-9.9.9-macos-universal.zip\n"
        )
        res, review, _ = self.run_fallback(body, machine="arm64", bundled=True)
        self.assertFalse(res["updateAvailable"])
        self.assertIsNone(review)
        self.assertIn("error", res)


if __name__ == "__main__":
    unittest.main()
