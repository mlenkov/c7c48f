"""Эксплуатация: systemd unit, backup-скрипт, runbook и production env."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVICE = ROOT / "deploy" / "mais-mcp.service"
BACKUP = ROOT / "scripts" / "backup_db.sh"
RUNBOOK = ROOT / "docs" / "runbook.md"
PUBLIC = ROOT / "deploy" / "public.sh"

APP_ROOT = "/srv/mais/mcp/app"
VENV_ROOT = "/srv/mais/mcp/venv"
SECRETS_ROOT = "/srv/mais/mcp/secrets"
DATA_ROOT = "/srv/data/mcp"


class DeployFilesTest(unittest.TestCase):
    def test_service_and_runbook_exist(self):
        self.assertTrue(SERVICE.is_file(), str(SERVICE))
        self.assertTrue(RUNBOOK.is_file(), str(RUNBOOK))
        self.assertTrue(BACKUP.is_file(), str(BACKUP))

    def test_no_secrets_in_service(self):
        text = SERVICE.read_text(encoding="utf-8")
        self.assertNotIn("MAIS_MCP_API_TOKEN=", text)
        self.assertNotIn("token", text.lower())

    def test_service_runs_waitress_from_production_root(self):
        text = SERVICE.read_text(encoding="utf-8")
        self.assertIn(f"WorkingDirectory={APP_ROOT}", text)
        self.assertIn("EnvironmentFile=-/etc/mais/mcp.env", text)
        self.assertIn(f"ExecStart={VENV_ROOT}/bin/python deploy/serve.py", text)
        self.assertIn("Sockets=mais-mcp.socket", text)
        self.assertIn("Requires=mais-mcp.socket", text)
        self.assertIn("Restart=always", text)
        self.assertIn("NoNewPrivileges=true", text)
        self.assertIn("PrivateTmp=true", text)
        self.assertIn("StartLimitBurst=5", text)
        self.assertIn("StartLimitIntervalSec=60", text)
        self.assertIn("Environment=MAIS_MCP_COOKIE_SECURE=1", text)
        read_write = next(
            line for line in text.splitlines() if line.startswith("ReadWritePaths=")
        )
        self.assertIn(f"{DATA_ROOT}/runs", read_write)
        self.assertIn(SECRETS_ROOT, read_write)

    def test_backup_script_uses_sqlite_backup_and_secure_archive(self):
        text = BACKUP.read_text(encoding="utf-8")
        self.assertIn("sqlite3", text)
        self.assertIn(".backup", text)
        self.assertIn("tar", text)
        self.assertIn(".secrets", text)
        self.assertIn("u+rwX,go-rwx", text)
        self.assertIn("600", text)
        self.assertNotIn("cat .secrets", text)

    def test_shell_scripts_parse(self):
        for script in (BACKUP, PUBLIC):
            result = subprocess.run(
                ["bash", "-n", str(script)],
                cwd=ROOT,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_public_env_defaults_and_exec(self):
        text = PUBLIC.read_text(encoding="utf-8")
        for name in (
            "MAIS_MCP_DIRECT_BASE",
            "MAIS_MCP_DAILY_REQUESTS",
            "MAIS_MCP_WEEKLY_REQUESTS",
            "MAIS_MCP_MONTHLY_REQUESTS",
            "MAIS_MCP_DAILY_COST_RUB",
            "MAIS_MCP_WRITE_ENABLED",
        ):
            self.assertIn(name, text)
        self.assertIn(
            'MAIS_MCP_WRITE_ENABLED="${MAIS_MCP_WRITE_ENABLED:-false}"', text
        )
        self.assertIn("exec /srv/mais/mcp/venv/bin/waitress-serve", text)

    def test_runbook_covers_operations(self):
        text = RUNBOOK.read_text(encoding="utf-8").lower()
        for marker in (
            "предусловия",
            "запуск",
            "обновление",
            "backup",
            "rollback",
            "инцидент",
            "/healthz",
            "/mcp",
            "audit_events",
            "live-smoke",
            "ротац",
            "/agent",
            "/api/tokens",
            "mais_mcp_cookie_secure=1",
        ):
            self.assertIn(marker, text)


class BackupExecutionTest(unittest.TestCase):
    def test_backup_keeps_secrets_directory_traversable(self):
        if not shutil.which("sqlite3"):
            self.skipTest("sqlite3 is not installed")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "scripts").mkdir()
            (root / "runs").mkdir()
            (root / ".secrets").mkdir()
            script = root / "scripts" / "backup_db.sh"
            shutil.copy2(BACKUP, script)

            db = root / "runs" / "mais-mcp.sqlite3"
            subprocess.run(
                ["sqlite3", str(db), "CREATE TABLE t(x); INSERT INTO t VALUES (1);"],
                check=True,
            )
            (root / ".secrets" / "sample.enc").write_text("dummy", encoding="utf-8")

            dest = root / "out"
            env = dict(os.environ)
            env.pop("MAIS_MCP_DB_PATH", None)
            env.pop("MAIS_MCP_SKIP_LEGACY", None)
            result = subprocess.run(
                ["bash", str(script), str(dest)],
                cwd=root,
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

            db_copy = next(dest.glob("*.sqlite3"))
            archive = next(dest.glob("*.tar.gz"))
            self.assertEqual(stat.S_IMODE(db_copy.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(archive.stat().st_mode), 0o600)
            copied = subprocess.run(
                ["sqlite3", str(db_copy), "SELECT count(*) FROM t;"],
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertEqual(copied.stdout.strip(), "1")

            restore = root / "restore"
            restore.mkdir()
            subprocess.run(
                ["tar", "-xzf", str(archive), "-C", str(restore)], check=True
            )
            secrets = restore / ".secrets"
            self.assertTrue(secrets.is_dir())
            self.assertEqual(stat.S_IMODE(secrets.stat().st_mode), 0o700)
            member = secrets / "sample.enc"
            self.assertTrue(member.is_file())
            self.assertEqual(stat.S_IMODE(member.stat().st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()


class SeamlessRestartTest(unittest.TestCase):
    def test_socket_unit_owns_the_port(self):
        socket_unit = (ROOT / "deploy" / "mais-mcp.socket").read_text(encoding="utf-8")
        self.assertIn("ListenStream=127.0.0.1:18773", socket_unit)
        self.assertIn("WantedBy=sockets.target", socket_unit)

    def test_reload_script_restarts_and_checks_health(self):
        text = (ROOT / "deploy" / "reload.sh").read_text(encoding="utf-8")
        self.assertIn("systemctl restart mais-mcp", text)
        self.assertIn("/healthz", text)
        self.assertIn("build_css.py --check", text)

    def test_two_processes_can_listen_during_restart(self):
        import os
        import socket
        import sys

        sys.path.insert(0, str(ROOT / "deploy"))
        import serve

        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        old = {k: os.environ.get(k) for k in ("MAIS_MCP_HOST", "MAIS_MCP_PORT", "LISTEN_FDS", "LISTEN_PID")}
        os.environ["MAIS_MCP_HOST"] = "127.0.0.1"
        os.environ["MAIS_MCP_PORT"] = str(port)
        for key in ("LISTEN_FDS", "LISTEN_PID"):
            os.environ.pop(key, None)
        try:
            first = serve.listening_socket()
            second = serve.listening_socket()
            try:
                self.assertEqual(first.getsockname(), second.getsockname())
            finally:
                first.close()
                second.close()
        finally:
            for key, value in old.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

    def test_systemd_fd_is_ignored_for_another_process(self):
        import os
        import sys

        sys.path.insert(0, str(ROOT / "deploy"))
        import serve

        old = {k: os.environ.get(k) for k in ("LISTEN_FDS", "LISTEN_PID")}
        os.environ["LISTEN_FDS"] = "1"
        os.environ["LISTEN_PID"] = str(os.getpid() + 1)
        try:
            self.assertIsNone(serve._systemd_socket())
        finally:
            for key, value in old.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
