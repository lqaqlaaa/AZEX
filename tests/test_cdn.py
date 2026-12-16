import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from azex.cdn import Asset, download, parse_manifest, script_assets

class CDNTests(unittest.TestCase):
    def test_manifest_filters_scripts_without_images(self):
        rows = parse_manifest("painting/a,1," + "a" * 32 + "\nscripts64,2," + "b" * 32 + "\nscripts32,3," + "c" * 32 + "\nsharecfgdata/ship,4," + "d" * 32)
        self.assertEqual([a.path for a in script_assets(rows)], ["scripts32", "sharecfgdata/ship"])

    def test_invalid_manifest_fails_closed(self):
        for text in ["", "../bad,1," + "a" * 32, "a,-1," + "a" * 32, "a,1,not-a-hash", "a,1," + "a" * 32 + "\na,2," + "b" * 32]:
            with self.subTest(text=text), self.assertRaises(ValueError): parse_manifest(text)

    def test_corrupt_download_never_becomes_cached_success(self):
        body = b"valid resource"
        asset = Asset("scripts32", len(body), hashlib.md5(body).hexdigest())
        with tempfile.TemporaryDirectory() as directory, patch("azex.cdn.fetch", return_value=b"invalid"):
            with self.assertRaises(ValueError): download(asset, "https://example.invalid/", directory)
            self.assertFalse((Path(directory) / asset.md5).exists())
        with tempfile.TemporaryDirectory() as directory, patch("azex.cdn.fetch", return_value=body) as fetch:
            path = download(asset, "https://example.invalid/", directory)
            self.assertEqual(path.read_bytes(), body)
            download(asset, "https://example.invalid/", directory)
            self.assertEqual(fetch.call_count, 1)

if __name__ == "__main__": unittest.main()
