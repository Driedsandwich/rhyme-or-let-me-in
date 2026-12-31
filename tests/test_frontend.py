"""Run the browser script regression tests when the Node test runner is available."""

from pathlib import Path
import shutil
import subprocess
import unittest


class FrontendTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node is unavailable")
    def test_browser_scripts(self):
        result = subprocess.run(
            ["node", "--test", str(Path(__file__).with_name("frontend.test.js"))],
            capture_output=True, text=True, timeout=25,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
