#!/usr/bin/env python3
"""Integrate the two IndexNow plays into the local OpenResty playbook."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

SOURCE = Path(__file__).resolve().parent
MAIN = "install_openresty.yaml"
WRAPPER = "install_openresty_indexnow.yaml"
# Only replace the unmodified wrapper shipped in the original release.
LEGACY = "6b4b774e81843d5cf4a3cbe277925d4b3b938f770a2a5a441afb85597c2f7c1e"
RUNTIME = ("indexnow/indexnow.py", "indexnow/sites.json", "indexnow/test_indexnow.py")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def hooks():
    source = (SOURCE / WRAPPER).read_text(encoding="utf-8")
    for action in ("prepare", "submit"):
        start, end = "# BEGIN IndexNow " + action, "# END IndexNow " + action
        require(source.count(start) == source.count(end) == 1, "Некорректный шаблон IndexNow")
        yield source[source.index(start):source.index(end) + len(end)] + "\n"


def render(original, remove=False):
    """Keep local plays byte-for-byte, including comments and YAML markers."""
    bom = b"\xef\xbb\xbf" if original.startswith(b"\xef\xbb\xbf") else b""
    text = original[len(bom):].decode("utf-8")
    newline = "\r\n" if "\r\n" in text else "\n"
    require("\r" not in text.replace(newline, "") and "\n" not in text.replace(newline, ""),
            "Смешанные окончания строк")
    text = text.replace(newline, "\n")
    before, after = hooks()
    if "# BEGIN IndexNow" in text or "# END IndexNow" in text:
        require(text.count(before) == text.count(after) == 1 and
                text.index(before) < text.index(after) and
                text.count("# BEGIN IndexNow") == text.count("# END IndexNow") == 2,
                "Блоки IndexNow изменены или неполны. Проверьте файл вручную.")
        without = text.replace(before, "", 1).replace(after, "", 1)
        if not remove:
            require(render(bom + without.replace("\n", newline).encode()) == original,
                    "Порядок блоков IndexNow нарушен. Проверьте границы плейбука.")
            return original
        return bom + without.replace("\n", newline).encode()
    if remove:
        return original
    require(not re.search(r"(?m)^\s*(?:-\s*)?(?:ansible\.builtin\.)?import_playbook:\s*.*install_openresty(?:_indexnow)?\.yaml", text)
            and "indexnow/indexnow.py" not in text,
            "Найден вызов IndexNow или рекурсивный импорт в исходном плейбуке")
    lines = text.splitlines(keepends=True)
    significant = [i for i, line in enumerate(lines) if line.strip() and not line.lstrip().startswith("#")]
    require(significant, "Пустой плейбук")
    start = significant[0]
    if re.fullmatch(r"---[ \t]*(?:#.*)?\n?", lines[start]):
        start += 1
    end = len(lines)
    if re.fullmatch(r"\.\.\.[ \t]*(?:#.*)?\n?", lines[significant[-1]]):
        end = significant[-1]
    core = lines[start:end]
    body = "".join(core)
    require(any(re.match(r"^-(?:\s|$)", l) for l in core) and
            not re.search(r"(?m)^(?:---|\.\.\.)(?:\s|$)", body),
            "Нужен один YAML-документ со списком plays верхнего уровня")
    if not body.endswith("\n"):
        body += "\n"
    merged = "".join(lines[:start]) + before + body + after + "".join(lines[end:])
    return bom + merged.replace("\n", newline).encode()


def read(path):
    require(not path.is_symlink() and (not path.exists() or path.is_file()),
            f"Ожидается обычный файл {path}")
    return path.read_bytes() if path.exists() else None


def prepare(root, remove):
    main = root / MAIN
    original = read(main)
    require(original is not None, f"Не найден {main}")
    updated = render(original, remove)
    changes = {}
    if not remove:
        require(not (root / "indexnow").is_symlink(), "Каталог indexnow является ссылкой")
        for name in RUNTIME:
            path = root / name
            current, wanted = read(path), (SOURCE / name).read_bytes()
            if current is None:
                changes[path] = (None, wanted)
            elif name != "indexnow/sites.json":
                require(current == wanted, f"Локальные изменения в {path}. Сравните с {SOURCE / name}")
        wrapper = root / WRAPPER
        old, new = read(wrapper), (SOURCE / WRAPPER).read_bytes()
        if old is not None and old != new:
            require(hashlib.sha256(old).hexdigest() == LEGACY,
                    f"Локально изменён {wrapper}. Сохраните изменения перед обновлением.")
            changes[wrapper] = (old, new)
    if updated != original:
        changes[main] = (original, updated)
    return changes, updated


def validate(root, content, inventory):
    # Keep the temporary file beside the playbook so relative imports work.
    with tempfile.NamedTemporaryFile(dir=root, suffix=".yaml", prefix=".check-indexnow-",
                                     delete=False) as tmp:
        path = Path(tmp.name)
        tmp.write(content)
    try:
        subprocess.run(["ansible-playbook", str(path), "-i", inventory, "--syntax-check"],
                       cwd=root, check=True)
    finally:
        path.unlink(missing_ok=True)


def replace(path, expected, data):
    require(read(path) == expected, f"Файл изменился во время установки — {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    old = path.stat() if expected is not None else None
    fd, filename = tempfile.mkstemp(dir=path.parent, prefix=".indexnow-")
    temp = Path(filename)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if old and hasattr(os, "chown") and (old.st_uid, old.st_gid) != (temp.stat().st_uid, temp.stat().st_gid):
            os.chown(temp, old.st_uid, old.st_gid)
        os.chmod(temp, stat.S_IMODE(old.st_mode) if old else 0o644)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def install(root, remove=False, write=False, inventory="hosts", backup_root=None):
    changes, candidate = prepare(root, remove)
    validate(root, candidate, inventory)
    if not changes:
        print("Изменения не требуются.")
        return
    for target in changes:
        print("Изменение", target)
    if not write:
        print("Только проверка. Для установки добавьте --apply.")
        return
    backup_root = backup_root or Path.home() / ".local/state/openresty-indexnow/backups"
    backup_root.mkdir(parents=True, mode=0o700, exist_ok=True)
    backup = Path(tempfile.mkdtemp(dir=backup_root, prefix="openresty-"))
    print("Резервная копия", backup)
    for path, (old, _) in changes.items():
        if old is not None:
            (backup / path.name).write_bytes(old)
    done = []
    try:
        for path, (old, new) in changes.items():
            replace(path, old, new)
            done.append(path)
    except BaseException:
        for path in reversed(done):
            old, new = changes[path]
            if old is None:
                if read(path) == new:
                    path.unlink()
            else:
                replace(path, new, old)
        raise
    print("Интеграция отключена." if remove else "IndexNow подключён к install_openresty.yaml.")
    print("Выкладка и отправка URL не запускались.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="Каталог проекта Ansible")
    parser.add_argument("-i", "--inventory", default="hosts")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="Применить после проверки синтаксиса")
    mode.add_argument("--remove", action="store_true", help="Удалить только два блока IndexNow")
    opts = parser.parse_args()
    try:
        install(opts.root.resolve(), opts.remove, opts.apply or opts.remove, opts.inventory)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f"IndexNow — {error}")
