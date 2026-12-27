"""python3 -m unittest discover -s NAS"""
import hashlib
import http.server
import io
import json
import re
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path

import sync

REPO = "me/repo"


def make_zip(files=None, extra=None):
    ipk = b"fake ipk"
    if files is None:
        sha = hashlib.sha256(ipk).hexdigest()
        files = {"a_1.0_x86_64.ipk": ipk, "Packages.gz": b"x", "Packages.sig": b"x",
                 "Packages": f"Package: a\nFilename: a_1.0_x86_64.ipk\nSHA256sum: {sha}\nDescription: a\n more: text\n\n".encode()}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for k, v in {**files, **(extra or {})}.items():
            z.writestr(k, v)
    return buf.getvalue()


class FakeGitHub:
    def __init__(self):
        self.runs, self.blobs, self.auth = [], {}, {}
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a): pass

            def do_GET(self):
                path = self.path.split("?")[0]
                outer.auth[path] = self.headers.get("Authorization")
                if path.endswith("/runs"):
                    body = json.dumps({"workflow_runs": [r for r, _ in outer.runs]}).encode()
                elif m := re.search(r"/actions/runs/(\d+)/artifacts$", path):
                    body = json.dumps({"artifacts": next(a for r, a in outer.runs if r["id"] == int(m[1]))}).encode()
                elif path.startswith("/zip/"):
                    self.send_response(302)
                    self.send_header("Location", path.replace("/zip/", "/blob/"))
                    self.end_headers()
                    return
                else:
                    body = outer.blobs[path.removeprefix("/blob/")]
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_port}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def add(self, n, blob=None, digest=None, **run):
        blob = blob or make_zip()
        self.blobs[str(n)] = blob
        r = {"id": n, "event": "schedule", "head_branch": "master", "head_repository": {"full_name": REPO}, **run}
        art = {"name": f"opkg-repo-v{n}", "expired": False, "size_in_bytes": len(blob),
               "created_at": f"2026-01-{n:02}T00:00:00Z", "archive_download_url": f"{self.url}/zip/{n}",
               "digest": digest or "sha256:" + hashlib.sha256(blob).hexdigest()}
        self.runs.insert(0, (r, [art]))


class SyncTest(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.dir = tempfile.TemporaryDirectory()
        self.data = Path(self.dir.name)
        self.addCleanup(self.dir.cleanup)
        self.addCleanup(self.gh.srv.server_close)
        self.addCleanup(self.gh.srv.shutdown)

    def sync(self, **env):
        return sync.Sync({"GITHUB_API": self.gh.url, "GITHUB_REPO": REPO, "GITHUB_TOKEN": "t",
                          "DATA_DIR": str(self.data), **env}).run()

    def names(self):
        return sorted(p.name for p in self.data.iterdir())

    def test_downloads_and_hides_token_from_storage(self):
        self.gh.add(1)
        self.assertTrue(self.sync())
        self.assertEqual(self.names(), ["v1"])
        self.assertTrue((self.data / "v1/a_1.0_x86_64.ipk").is_file())
        self.assertEqual(self.gh.auth["/zip/1"], "Bearer t")
        self.assertIsNone(self.gh.auth["/blob/1"])

    def test_keeps_newest_and_pinned(self):
        for n in (1, 2):
            self.gh.add(n)
        self.sync(KEEP="2")
        for n in (3, 4):
            self.gh.add(n)
        self.assertTrue(self.sync(KEEP="2", PINNED="v1"))
        self.assertEqual(self.names(), ["v1", "v3", "v4"])

    def test_ignores_untrusted_runs(self):
        self.gh.add(1, event="pull_request")
        self.gh.add(2, head_branch="other")
        self.gh.add(3, head_repository={"full_name": "evil/repo"})
        self.gh.add(4, head_repository=None)
        self.assertTrue(self.sync())
        self.assertEqual(self.names(), [])

    def test_rejects_bad_content_and_keeps_old(self):
        self.gh.add(1)
        self.sync(KEEP="1")
        good = make_zip()
        bad = {
            "digest": dict(blob=good, digest="sha256:0"),
            "traversal": dict(blob=make_zip(extra={"../x.ipk": b"x"})),
            "unexpected": dict(blob=make_zip(extra={"run.sh": b"x"})),
            "tampered": dict(blob=make_zip({**{f: b"x" for f in ("Packages.gz", "Packages.sig")},
                                            "a.ipk": b"evil",
                                            "Packages": b"Package: a\nFilename: a.ipk\nSHA256sum: 00\n\n"})),
            "no index": dict(blob=make_zip({"a.ipk": b"x"})),
        }
        for n, (label, kw) in enumerate(bad.items(), 2):
            with self.subTest(label):
                self.gh.add(n, **kw)
                self.assertFalse(self.sync(KEEP="1"))
                self.assertEqual(self.names(), ["v1"])
                self.gh.runs.pop(0)


if __name__ == "__main__":
    unittest.main()
