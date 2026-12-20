"""CLI `acquire` returns the preflight cdp_url alongside the lease."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import repo_fixture  # noqa: F401  (puts tools/ on sys.path)
import browser_guard as bg


class AcquireCdpUrl(unittest.TestCase):
    def test_acquire_includes_cdp_url(self):
        pre = {"ok": True, "cdp_url": "http://127.0.0.1:9333", "browser": "Chrome"}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(bg, "preflight", return_value=pre):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = bg.main(["acquire", "--root", tmp, "--holder", "t"])
            res = json.loads(out.getvalue())
        self.assertEqual(rc, 0, res)
        self.assertEqual(res["cdp_url"], "http://127.0.0.1:9333")
        self.assertIn("token", res)


if __name__ == "__main__":
    unittest.main()
