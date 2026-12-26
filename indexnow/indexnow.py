#!/usr/bin/env python3
"""IndexNow for the static OpenResty sites. Runs on the Ansible controller."""
import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import socket
import ssl
import sys
import tempfile
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
SITES = json.loads((HERE / "sites.json").read_text(encoding="utf-8"))
CONTENT = HERE.parent / "files/openresty/conf/content"
STATE = Path.home() / ".local/state/openresty-indexnow"
LIMIT = 8 * 1024 * 1024
KEY_RE = re.compile(r"[a-f0-9]{32}")
TLS = ssl.create_default_context()


class RateLimited(Exception):
    """The limit applies to the controller IP across sites."""


def check(ok, message):
    if not ok:
        raise ValueError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def atomic(path, data, mode=0o600):
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".indexnow-")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(name, mode)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def check_url(host, url):
    path = urlsplit(url).path
    check(host in SITES and url == "https://" + host + path and
          re.fullmatch(r"/[A-Za-z0-9_./~-]*", path) and
          "//" not in path and not {".", ".."}.intersection(path.split("/")) and
          (path.endswith("/") or path.endswith(".html")) and
          not path.endswith("/index.html"), "Неожиданный адрес страницы")


def parse_map(xml, expected=None):
    check(len(xml) <= LIMIT and b"<!DOCTYPE" not in xml.upper(), "Недопустимый XML")
    root = ET.fromstring(xml)
    check(root.tag.split("}")[-1] == "urlset", "Ожидается urlset")
    urls = {}
    host = expected
    for entry in root.findall("{*}url"):
        url = entry.findtext("{*}loc", "").strip()
        host = host or urlsplit(url).hostname
        check_url(host, url)
        check(url not in urls, "Дубликат в sitemap.xml")
        urls[url] = entry.findtext("{*}lastmod", "").strip()[:10]
    check(urls and "https://" + host + "/" in urls, "В карте нет главной страницы")
    return host, urls


def discover(content):
    roots = {}
    for file in sorted(content.rglob("sitemap.xml")):
        data = file.read_bytes()
        if not any(("https://" + h + "/").encode() in data for h in SITES):
            continue
        host, urls = parse_map(data)
        check(host not in roots, "Несколько sitemap.xml для " + host)
        check(content.resolve() in file.resolve().parents and not file.is_symlink(),
              "Карта за пределами каталога контента")
        roots[host] = (file.parent, urls)
    missing = sorted(set(SITES) - set(roots))
    check(not missing, f"В {content} не найдены карты для {', '.join(missing)}")
    return roots


class Meta(HTMLParser):
    def __init__(self):
        super().__init__()
        self.canonicals = []
        self.blocked = False

    def handle_starttag(self, tag, attrs):
        values = {k: v or "" for k, v in attrs}
        if tag == "link" and "canonical" in values.get("rel", "").lower().split():
            self.canonicals.append(values.get("href"))
        if tag == "meta" and values.get("name", "").lower() in ("robots", "yandex", "yandexbot"):
            if re.search(r"\b(noindex|none)\b", values.get("content", ""), re.I):
                self.blocked = True


def snapshot(folder, urls):
    hashes = {}
    for url in urls:
        path = urlsplit(url).path
        file = folder / (path[1:] + ("index.html" if path.endswith("/") else ""))
        check(folder.resolve() in file.resolve().parents and file.is_file(),
              "Нет локального HTML для " + url)
        data = file.read_bytes()
        meta = Meta()
        meta.feed(data.decode("utf-8-sig"))
        meta.close()
        check(meta.canonicals == [url] and not meta.blocked,
              "Проверьте canonical и robots для " + url)
        hashes[url] = digest(data)
    return hashes


def get_key(host, folder, state, action):
    private = state / (host + ".key")
    candidates = [p for p in folder.glob("*.txt") if KEY_RE.fullmatch(p.stem)
                  and not p.is_symlink() and p.is_file() and p.read_bytes() == p.stem.encode()]
    check(len(candidates) <= 1, "Найдено несколько ключей IndexNow")
    if private.is_file():
        key = private.read_text(encoding="ascii").strip()
    elif candidates:
        key = candidates[0].stem
    else:
        check(not (state / (host + ".json")).exists(), "Утрачен ключ, восстановите его из копии")
        key = secrets.token_hex(16)
    check(KEY_RE.fullmatch(key) and (not candidates or candidates[0].stem == key),
          "Несовпадение ключей в состоянии и корне сайта")
    dest = folder / (key + ".txt")
    check(not dest.is_symlink() and (not dest.exists() or dest in candidates),
          "Файл ключа уже занят")
    if action == "prepare":
        if not private.exists():
            atomic(private, key.encode())
        if not dest.exists():
            atomic(dest, key.encode(), 0o644)
            print(host, "KEY_CREATED")
    if action == "submit":
        check(private.is_file() and dest.is_file(), "Сначала выполните prepare и выкладку")
    return key


def changes(host, urls, current, previous, initial):
    if previous is None:
        if initial == "baseline":
            return []
        return sorted("https://" + host + path for path in SITES[host]
                      if urls.get("https://" + host + path) == "2026-12-22")
    old = previous["hashes"]
    return sorted(url for url in set(old) | set(current) if old.get(url) != current.get(url))


class PinnedHTTPS(http.client.HTTPSConnection):
    """Connect to a specific node while keeping the public Host, SNI and TLS checks."""
    def connect(self):
        raw = socket.create_connection((self.node, self.port), self.timeout)
        try:
            self.sock = TLS.wrap_socket(raw, server_hostname=self.host)
        except Exception:
            raw.close()
            raise


def request(host, path, node=None, body=None):
    if node is None:
        conn = http.client.HTTPSConnection(host, timeout=20, context=TLS)
    else:
        conn = PinnedHTTPS(host, timeout=12, context=TLS)
        conn.node = node
    headers = {"User-Agent": "OpenResty-IndexNow/1.0", "Accept-Encoding": "identity"}
    if body is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
    try:
        conn.request("GET" if body is None else "POST", path, body=body, headers=headers)
        response = conn.getresponse()
        data = response.read(LIMIT + 1)
        check(len(data) <= LIMIT, "Слишком большой ответ HTTP")
        return response.status, data, response.getheader("X-Robots-Tag", "")
    finally:
        conn.close()


def verify(host, nodes, key, current, delta):
    for node in [*nodes, None]:
        target = node or "публичный HTTPS"
        status, data, _ = request(host, "/" + key + ".txt", node)
        check(status == 200 and data == key.encode(),
              f"{target} — файл ключа не совпадает или недоступен, HTTP {status}")
        status, xml, _ = request(host, "/sitemap.xml", node)
        check(status == 200 and parse_map(xml, host)[1].keys() == current.keys(),
              f"{target} — sitemap.xml не соответствует выкладке, HTTP {status}")
        for url in delta:
            status, data, robots = request(host, urlsplit(url).path, node)
            if url in current:
                check(status == 200 and digest(data) == current[url] and
                      not re.search(r"\b(noindex|none)\b", robots, re.I),
                      f"{target} — проверьте HTTP {status}, HTML и X-Robots-Tag для {url}")
            else:
                check(status in (404, 410),
                      f"{target} — удаление {url} не подтверждено, HTTP {status}")


def submit(host, key, delta):
    payload = {"host": host, "key": key, "urlList": delta}
    status, _, _ = request("yandex.com", "/indexnow", body=json.dumps(payload).encode())
    print(host, "POST", len(delta), "URL, HTTP", status)
    if status == 429:
        raise RateLimited("HTTP 429 — лимит IP, отправка остановлена. Повторите запуск позже.")
    reasons = {403: "проверить ключ", 422: "проверить URL и ключ"}
    check(status in (200, 202), reasons.get(status, "ошибка API") + ", состояние сохранено без изменений")
    return status


def process(host, folder, urls, key, args):
    path = args.state / (host + ".json")
    previous = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    if previous is not None:
        check(previous["host"] == host and previous["key_id"] == digest(key.encode()) and
              isinstance(previous["hashes"], dict) and previous["hashes"],
              "Проверьте сохранённое состояние и ключ")
        for url in previous["hashes"]:
            check_url(host, url)
    current = snapshot(folder, urls)
    delta = changes(host, urls, current, previous, args.initial)
    check(len(delta) <= 10000, "В одном запросе допустимо до 10000 URL")
    print(f"{host} — страниц {len(current)}, к отправке {len(delta)}")
    for url in delta:
        print("  " + ("обновление " if url in current else "удаление ") + url)
    if args.action != "submit":
        return
    verify(host, args.node, key, current, delta)
    pending = (previous or {}).get("pending_202", [])
    if delta:
        status = submit(host, key, delta)
        pending = sorted(set(pending) | set(delta)) if status == 202 else []
    if previous is None or delta:
        record = {"host": host, "key_id": digest(key.encode()), "hashes": current,
                  "pending_202": pending}
        atomic(path, (json.dumps(record, sort_keys=True, indent=2) + "\n").encode())
    if previous is None:
        print(host, "BASELINE")
    if pending:
        print(host, f"HTTP 202 — проверка ключа, без повторной отправки ({len(pending)} URL)")
    if not delta:
        print(host, "HTTPS OK, без отправки")


def run(args):
    roots = discover(args.content)
    if args.action == "submit":
        check(len(args.node) == len(set(args.node)) == 2, "Укажите два разных --node")
    keys = {host: get_key(host, folder, args.state, args.action)
            for host, (folder, _) in roots.items()}
    check(len(set(keys.values())) == len(SITES), "Ключи доменов должны различаться")
    failed = False
    for host, (folder, urls) in roots.items():
        try:
            process(host, folder, urls, keys[host], args)
        except RateLimited as e:
            print(host, str(e), file=sys.stderr)
            return 1
        except (ValueError, KeyError, TypeError, ET.ParseError, OSError, http.client.HTTPException) as e:
            print(host, "ERROR", str(e).replace(keys[host], "***"), file=sys.stderr)
            failed = True
    return int(failed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("plan", "prepare", "submit"))
    parser.add_argument("--initial", choices=("baseline", "articles-20261222"), default="baseline")
    parser.add_argument("--content", type=Path, default=CONTENT)
    parser.add_argument("--state", type=Path, default=STATE)
    parser.add_argument("--node", action="append", default=[])
    args = parser.parse_args()
    if args.action == "plan":
        return run(args)
    import fcntl
    args.state.mkdir(parents=True, mode=0o700, exist_ok=True)
    with (args.state / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return run(args)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, ET.ParseError) as error:
        sys.exit("IndexNow — " + re.sub(r"[a-f0-9]{32}", "***", str(error)))
