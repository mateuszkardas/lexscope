"""Local web reader: `web` listens only on the loopback address, and the
privacy promises of README.md and INSTALL.md say that instead of claiming no port."""

import ast
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LOOPBACK = "127.0.0.1"
CLAIM = re.compile(r"[^.!?\n]*nie otwiera portu.*?[.!?](?=\s|$)")


def bind_addresses():
    """(host, port) passed to ThreadingHTTPServer(...) in tools/viewer.py."""
    source = (ROOT / "tools" / "viewer.py").read_text(encoding="utf-8")
    out = []
    for node in ast.walk(ast.parse(source)):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "ThreadingHTTPServer"
        ):
            host, port = node.args[0].elts
            out.append((ast.literal_eval(host), port))
    return out


class WebPort(unittest.TestCase):
    def test_web_listens_only_on_loopback(self):
        addresses = bind_addresses()
        self.assertEqual(len(addresses), 1)
        host, port = addresses[0]
        self.assertEqual(host, LOOPBACK)
        self.assertIsInstance(port, ast.Name)

    def test_privacy_promises_name_the_local_web_port(self):
        for name in ("README.md", "INSTALL.md"):
            text = (ROOT / name).read_text(encoding="utf-8")
            claims = CLAIM.findall(text)
            self.assertEqual(len(claims), 1, name)
            self.assertIn("web", claims[0], name)
            self.assertIn(LOOPBACK, claims[0], name)


if __name__ == "__main__":
    unittest.main()
