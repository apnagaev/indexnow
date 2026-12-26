"""Offline installer tests. If available, also exercise Ansible on loopback only."""
import contextlib
import io
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import integrate as app

PLAYS = b"""---
# Existing OpenResty tasks
- name: Deploy OpenResty
  hosts: balancers
  gather_facts: false
  serial: 1
  tasks:
    - name: Record a local deployment
      ansible.builtin.shell: echo deploy >> events
"""


class Integration(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / app.MAIN
        self.path.write_bytes(PLAYS)
        self.backups = self.root / "backups"

    def install(self, **kw):
        with patch.object(app, "validate") as check, contextlib.redirect_stdout(io.StringIO()):
            app.install(self.root, backup_root=self.backups, **kw)
        check.assert_called_once()

    def test_roundtrip(self):
        for body in (PLAYS, PLAYS[4:], b"# header\n" + PLAYS + b"...\n",
                     PLAYS.replace(b"\n", b"\r\n"), b"\xef\xbb\xbf" + PLAYS,
                     PLAYS + b"- hosts: docker\n  tasks: []\n"):
            merged = app.render(body)
            self.assertLess(merged.index(b"BEGIN IndexNow prepare"), merged.index(b"Deploy OpenResty"))
            self.assertLess(merged.index(b"Deploy OpenResty"), merged.index(b"BEGIN IndexNow submit"))
            self.assertNotIn(b"import_playbook", merged)
            self.assertEqual(app.render(merged), merged)
            self.assertEqual(app.render(merged, True), body)

    def test_reject_unsafe(self):
        for content in (b"", PLAYS + PLAYS, b"- import_playbook: install_openresty_indexnow.yaml\n",
                        PLAYS + b"# END IndexNow submit\n",
                        app.render(PLAYS).replace(b"indexnow_enabled", b"edited")):
            with self.assertRaises(ValueError):
                app.render(content)

    def test_preserve_local_edits(self):
        other = app.render(PLAYS).replace(b"serial: 1", b"serial: 2")
        self.assertEqual(app.render(other, True), PLAYS.replace(b"serial: 1", b"serial: 2"))

    def test_dry_run_and_reinstall(self):
        self.install()
        self.assertEqual(list(self.root.iterdir()), [self.path])
        self.install(write=True)
        self.assertEqual(next(self.backups.rglob(app.MAIN)).read_bytes(), PLAYS)
        sites = self.root / "indexnow/sites.json"
        sites.write_bytes(b'{"custom": []}')
        self.install(write=True)
        self.assertEqual(len(list(self.backups.iterdir())), 1)
        self.install(write=True, remove=True)
        self.assertEqual(self.path.read_bytes(), PLAYS)
        self.assertEqual(sites.read_bytes(), b'{"custom": []}')

    def test_custom_wrapper(self):
        (self.root / app.WRAPPER).write_bytes(b"custom wrapper")
        with self.assertRaises(ValueError):
            self.install(write=True)
        self.assertEqual(self.path.read_bytes(), PLAYS)

    def test_syntax_error(self):
        with patch.object(subprocess, "run", side_effect=subprocess.CalledProcessError(1, "syntax-check")):
            with self.assertRaises(subprocess.CalledProcessError):
                app.install(self.root, write=True, backup_root=self.backups)
        self.assertEqual(list(self.root.iterdir()), [self.path])
        self.assertEqual(self.path.read_bytes(), PLAYS)

    def test_failed_write(self):
        original_replace = app.replace

        def fail_on_main(path, old, new):
            if path == self.path:
                raise OSError("test")
            original_replace(path, old, new)

        with patch.object(app, "replace", side_effect=fail_on_main), self.assertRaises(OSError):
            self.install(write=True)
        self.assertEqual(self.path.read_bytes(), PLAYS)
        self.assertFalse(any((self.root / name).exists() for name in app.RUNTIME))

    @unittest.skipUnless(shutil.which("ansible-playbook"), "requires ansible-playbook")
    def test_local_ansible(self):
        # No real sites, SSH, API calls or credentials.
        (self.root / "hosts").write_text(
            "[docker]\ndocker1 ansible_connection=local\ndocker2 ansible_connection=local\n"
            "[balancers:children]\ndocker\n", encoding="utf-8")
        (self.root / "ansible.cfg").write_text("[defaults]\n", encoding="utf-8")
        env = dict(os.environ, ANSIBLE_CONFIG=str(self.root / "ansible.cfg"))
        self.path.write_bytes(app.render(PLAYS))
        shutil.copyfile(app.SOURCE / app.WRAPPER, self.root / app.WRAPPER)
        (self.root / "indexnow").mkdir()
        (self.root / "indexnow/indexnow.py").write_text(
            "import sys\nwith open('events', 'a') as f: print(sys.argv[1], file=f)\n",
            encoding="utf-8")
        for book, opts, events in (
            (app.MAIN, [], ["prepare", "deploy", "deploy", "submit"]),
            (app.WRAPPER, [], ["prepare", "deploy", "deploy", "submit"]),
            (app.MAIN, ["-e", "indexnow_enabled=false"], ["deploy", "deploy"]),
            (app.MAIN, ["--limit", "docker1"], ["deploy"]),
            (app.MAIN, ["--check"], ["plan"]),
        ):
            marker = self.root / "events"
            marker.write_bytes(b"")
            proc = subprocess.run(["ansible-playbook", book, "-i", "hosts", *opts], cwd=self.root,
                                  text=True, capture_output=True, env=env)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertEqual(marker.read_text().splitlines(), events, proc.stdout)


if __name__ == "__main__":
    unittest.main()
