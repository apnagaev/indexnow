"""Offline tests. No network, Ansible or secrets required."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

import indexnow as app


class Publication(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.root, self.state = base / "content", base / "state"
        self.state.mkdir()
        self.host = "whereit.ru"
        self.one = "https://whereit.ru/articles/findtag2traccar.html"
        fixture = getattr(self, "fixture", None)
        self.folders = {}
        self.dates = {}
        for i, (host, paths) in enumerate(app.SITES.items()):
            folder = self.root / str(i) / "public"
            self.folders[host] = folder
            self.dates[host] = {}
            rows = fixture or [("https://" + host + path, "2026-12-22")
                               for path in ["/", "/articles/", *paths]]
            for url, date in rows:
                if app.urlsplit(url).hostname == host:
                    self.add(url, date)
            self.map(host)
        self.posts = []
        self.status = 200
        self.fault = {}
        mock = patch.object(app, "request", side_effect=self.reply)
        self.requests = mock.start()
        self.addCleanup(mock.stop)

    def file(self, url):
        parsed = app.urlsplit(url)
        path = parsed.path[1:]
        return self.folders[parsed.hostname] / (path + ("index.html" if url.endswith("/") else ""))

    def add(self, url, date="2026-12-26", content="page"):
        self.dates[app.urlsplit(url).hostname][url] = date
        dest = self.file(url)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(f'<link rel="canonical" href="{url}"><h1>{content}</h1>', encoding="utf-8")

    def map(self, host):
        root = ET.Element("urlset", xmlns="http://www.sitemaps.org/schemas/sitemap/0.9")
        for url, when in self.dates[host].items():
            entry = ET.SubElement(root, "url")
            ET.SubElement(entry, "loc").text = url
            ET.SubElement(entry, "lastmod").text = when
        ET.ElementTree(root).write(self.folders[host] / "sitemap.xml", encoding="utf-8")

    def reply(self, host, path, node=None, body=None):
        if body is not None:
            self.assertEqual((host, path, node), ("yandex.com", "/indexnow", None))
            record = json.loads(body)
            self.assertEqual(set(record), {"key", "host", "urlList"})
            self.assertTrue(all(u.startswith("https://" + record["host"] + "/")
                                for u in record["urlList"]))
            self.assertEqual((self.folders[record["host"]] / (record["key"] + ".txt")).read_bytes(),
                             record["key"].encode())
            self.posts.append(record)
            return self.status, b"", ""
        if (host, path, node) in self.fault:
            return self.fault[host, path, node]
        file = self.file("https://" + host + path)
        return (200, file.read_bytes(), "") if file.is_file() else (404, b"", "")

    def operate(self, action="submit", initial="baseline", code=0):
        args = SimpleNamespace(action=action, initial=initial, content=self.root,
                               state=self.state, node=["node1", "node2"])
        out = io.StringIO()
        with contextlib.redirect_stderr(out), contextlib.redirect_stdout(out):
            rc = app.run(args)
        self.assertEqual(rc, code, out.getvalue())
        for key in self.state.glob("*.key"):
            self.assertNotIn(key.read_text(), out.getvalue())
        return out.getvalue()

    def baseline(self):
        self.operate("prepare")
        self.operate()
        self.assertFalse(self.posts)

    def test_plan_and_keys(self):
        self.operate("plan")
        self.assertFalse(list(self.state.iterdir()))
        self.assertFalse(list(self.root.rglob("*.txt")))
        self.operate("prepare")
        keys = set(self.root.rglob("*.txt"))
        self.assertEqual(len({p.stem for p in keys}), 7)
        self.assertTrue(all(p.read_bytes() == p.stem.encode() for p in keys))
        self.operate("prepare")
        self.assertEqual(keys, set(self.root.rglob("*.txt")))
        self.assertFalse(self.requests.called)

    def test_baseline_and_no_op(self):
        self.baseline()
        self.dates[self.host][self.one] = "2026-12-26"
        self.map(self.host)
        self.operate()
        self.assertFalse(self.posts)

    def test_initial_articles(self):
        self.operate("prepare", "articles-20261222")
        self.operate(initial="articles-20261222")
        self.assertEqual(len(self.posts), 7)
        self.assertEqual(sum(len(x["urlList"]) for x in self.posts), 15)
        self.assertIn(self.one, [url for x in self.posts for url in x["urlList"]])
        self.operate(initial="articles-20261222")
        self.assertEqual(len(self.posts), 7)

    def test_delta(self):
        self.baseline()
        self.add(self.one, content="edited")
        added = "https://whereit.ru/articles/new.html"
        self.add(added)
        removed = "https://whereit.ru/articles/poezdki-i-ostanovki.html"
        self.file(removed).unlink()
        del self.dates[self.host][removed]
        self.map(self.host)
        self.operate()
        self.assertEqual([x["urlList"] for x in self.posts], [sorted([self.one, added, removed])])
        self.operate()
        self.assertEqual(len(self.posts), 1)

    def test_no_false_deletion(self):
        self.baseline()
        del self.dates[self.host][self.one]
        self.map(self.host)
        self.assertIn("не подтверждено", self.operate(code=1))
        self.assertFalse(self.posts)

    def test_stale_second_node(self):
        self.baseline()
        self.add(self.one, content="edited")
        self.fault[self.host, app.urlsplit(self.one).path, "node2"] = (200, b"old", "")
        self.operate(code=1)
        self.assertFalse(self.posts)
        self.fault.clear()
        self.operate()
        self.assertEqual(self.posts[0]["urlList"], [self.one])

    def test_missing_public_key(self):
        self.operate("prepare")
        key = (self.state / (self.host + ".key")).read_text()
        self.fault[self.host, "/" + key + ".txt", None] = (302, b"", "")
        self.operate(initial="articles-20261222", code=1)
        self.assertEqual(len(self.posts), 6)
        self.fault.clear()
        self.operate(initial="articles-20261222")
        self.assertEqual(len(self.posts), 7)
        self.assertEqual(self.posts[-1]["host"], self.host)

    def test_noindex_and_canonical(self):
        self.baseline()
        file = self.file(self.one)
        original = file.read_bytes()
        for bad in [original + b'<meta name="robots" content="noindex">', b"<html>404</html>"]:
            file.write_bytes(bad)
            self.operate(code=1)
        file.write_bytes(original + b" ")
        self.fault[self.host, app.urlsplit(self.one).path, None] = (200, file.read_bytes(), "noindex")
        self.operate(code=1)
        self.assertFalse(self.posts)

    def test_retry_and_pending(self):
        self.baseline()
        self.add(self.one, content="edit")
        for status in (403, 422, 429, 503):
            self.status = status
            self.operate(code=1)
        self.assertEqual(len(self.posts), 4)
        self.status = 202
        self.assertIn("проверка ключа", self.operate())
        self.operate()
        self.assertEqual(len(self.posts), 5)
        self.status = 200
        self.add("https://whereit.ru/", content="edit")
        self.assertNotIn("проверка ключа", self.operate())
        self.assertEqual(self.posts[-1]["urlList"], ["https://whereit.ru/"])

    def test_bad_map(self):
        for suffix in ["https://example.org/", "https://whereit.ru/../x.html", "http://whereit.ru/",
                       "https://whereit.ru/foo.html?x=1", "https://whereit.ru/index.html"]:
            xml = f"<urlset><url><loc>https://whereit.ru/</loc></url><url><loc>{suffix}</loc></url></urlset>"
            with self.assertRaises(ValueError):
                app.parse_map(xml.encode())

    def test_ip_limit_stops_other_sites(self):
        self.operate("prepare")
        self.status = 429
        self.operate(initial="articles-20261222", code=1)
        self.assertEqual(len(self.posts), 1)
        self.assertFalse(list(self.state.glob("*.json")))
        self.status = 200
        self.operate(initial="articles-20261222")
        self.assertEqual(len(self.posts), 8)

    def test_wrong_live_map(self):
        self.baseline()
        self.add(self.one, content="edited")
        self.fault[self.host, "/sitemap.xml", None] = (200, b"<html/>", "")
        self.operate(code=1)
        self.assertFalse(self.posts)

    def test_missing_site(self):
        (self.folders[self.host] / "sitemap.xml").unlink()
        with self.assertRaisesRegex(ValueError, "whereit.ru"):
            self.operate("prepare")
        self.assertFalse(list(self.root.rglob("*.txt")))


if __name__ == "__main__":
    unittest.main()
