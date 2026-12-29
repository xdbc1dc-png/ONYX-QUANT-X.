import importlib.util
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("deployment_database", ROOT / "deploy/database.py")
database = importlib.util.module_from_spec(spec)
spec.loader.exec_module(database)

V05_SCHEMA = """
CREATE TABLE account (id INTEGER PRIMARY KEY CHECK(id=1), currency TEXT NOT NULL,
    initial_cash REAL NOT NULL, cash REAL NOT NULL, peak_equity REAL NOT NULL,
    day_start_equity REAL NOT NULL, day_key TEXT NOT NULL, created_at REAL NOT NULL);
CREATE TABLE positions (id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL UNIQUE,
    side TEXT NOT NULL CHECK(side IN ('long','short')), quantity REAL NOT NULL,
    entry_price REAL NOT NULL, entry_notional REAL NOT NULL, entry_fee REAL NOT NULL,
    stop_price REAL NOT NULL, target_price REAL NOT NULL, mark_price REAL NOT NULL,
    opened_at REAL NOT NULL, strategy TEXT NOT NULL);
CREATE TABLE trades (id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL,
    side TEXT NOT NULL, quantity REAL NOT NULL, entry_price REAL NOT NULL,
    exit_price REAL NOT NULL, gross_pnl REAL NOT NULL, entry_fee REAL NOT NULL,
    exit_fee REAL NOT NULL, net_pnl REAL NOT NULL, strategy TEXT NOT NULL,
    opened_at REAL NOT NULL, closed_at REAL NOT NULL, reason TEXT NOT NULL);
CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp REAL NOT NULL,
    event TEXT NOT NULL, details TEXT NOT NULL);
CREATE TABLE exchange_fills (id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_order_id TEXT, exchange_order_id TEXT, symbol TEXT NOT NULL, side TEXT NOT NULL,
    quantity REAL NOT NULL, price REAL NOT NULL, fee REAL NOT NULL, fee_currency TEXT,
    timestamp REAL NOT NULL);
INSERT INTO account VALUES (1,'USD',100,73,125,110,'2026-01-01',1);
INSERT INTO positions VALUES (1,'BTC/USDT','long',0.1,100,10,0.01,90,120,105,1,'test');
INSERT INTO trades VALUES (1,'ETH/USDT','short',1,20,19,1,0.01,0.01,0.98,'test',1,2,'stop');
INSERT INTO events VALUES (1,1,'START','{}');
INSERT INTO exchange_fills VALUES (1,'client-1','exchange-1','BTC-USDT',
    'BUY',0.1,100,0.01,'USDT',1);
"""


class DatabaseDeploymentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source = self.root / "legacy.db"
        self.db = sqlite3.connect(self.source)
        self.addCleanup(self.db.close)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA wal_autocheckpoint=0")
        self.db.executescript(V05_SCHEMA)
        self.db.execute("INSERT INTO events VALUES (2,2,'WAL','{}')")
        self.db.execute(
            "INSERT INTO exchange_fills VALUES "
            "(2,'client-2','exchange-2','ETH-USDT','SELL',2,50,0.02,'USDT',2)"
        )
        self.db.commit()

    def test_wal_snapshot_and_additive_migration_preserve_every_existing_row(self):
        self.assertTrue(Path(str(self.source) + "-wal").exists())
        backup = self.root / "backup.db"
        database.snapshot(self.source, backup)
        with sqlite3.connect(backup) as copy:
            self.assertEqual(copy.execute("SELECT COUNT(*) FROM events").fetchone()[0], 2)
            self.assertEqual(copy.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            before = database.inventory(copy)
        target = self.root / "migrated.db"
        database.migrate(backup, target)
        with sqlite3.connect(target) as migrated:
            after = database.inventory(migrated)
            for name, value in before.items():
                self.assertEqual(after[name], value)
            self.assertEqual(migrated.execute(
                "SELECT desired_state FROM operating_state"
            ).fetchone()[0], "STOPPED")
            self.assertEqual(migrated.execute(
                "SELECT exchange_order_id,quantity,fee FROM exchange_fills ORDER BY id"
            ).fetchall(), [("exchange-1", 0.1, 0.01), ("exchange-2", 2.0, 0.02)])
            self.assertIn("live_operating_control", after)
        self.assertEqual(self.db.execute("SELECT cash FROM account").fetchone()[0], 73)

    def test_existing_operating_state_is_preserved(self):
        self.db.execute(
            "CREATE TABLE operating_state (id INTEGER PRIMARY KEY, desired_state TEXT,"
            " status TEXT, updated_at REAL)"
        )
        self.db.execute("INSERT INTO operating_state VALUES (1,'RUNNING','RUNNING',10)")
        self.db.commit()
        target = self.root / "migrated.db"
        database.migrate(self.source, target)
        with sqlite3.connect(target) as migrated:
            self.assertEqual(migrated.execute(
                "SELECT desired_state, status FROM operating_state"
            ).fetchone(), ("RUNNING", "RUNNING"))

    def test_missing_database_and_invalid_schema_fail_without_creating_data(self):
        with self.assertRaises(ValueError):
            database.snapshot(self.root / "missing.db", self.root / "backup.db")
        bad = self.root / "bad.db"
        sqlite3.connect(bad).close()
        with self.assertRaises(ValueError):
            database.migrate(bad, self.root / "bad-target.db")
        self.assertFalse((self.root / "bad-target.db").exists())

    def test_compare_detects_writes_after_snapshot(self):
        backup = self.root / "backup.db"
        database.snapshot(self.source, backup)
        self.db.execute("UPDATE account SET cash=72 WHERE id=1")
        self.db.commit()
        with self.assertRaisesRegex(ValueError, "changed after backup"):
            database.compare(self.source, backup)

    def test_migration_failure_leaves_source_and_backup_unchanged(self):
        backup = self.root / "backup.db"
        database.snapshot(self.source, backup)
        target = self.root / "failed.db"
        with patch("onyx_quantx.paper.PaperBroker", side_effect=RuntimeError("failure")):
            with self.assertRaises(RuntimeError):
                database.migrate(backup, target)
        self.assertFalse(target.exists())
        with sqlite3.connect(backup) as saved:
            self.assertEqual(saved.execute("SELECT cash FROM account").fetchone()[0], 73)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM events").fetchone()[0], 2)

    def test_paper_service_restart_disarms_without_closing_existing_positions(self):
        from onyx_quantx.engine import PaperTradingEngine
        from onyx_quantx.paper import PaperBroker

        target = self.root / "migrated.db"
        database.migrate(self.source, target)
        broker = PaperBroker(db_path=target)
        broker.request_operating_state("RUNNING")
        engine = object.__new__(PaperTradingEngine)
        engine.broker = broker
        with patch("onyx_quantx.engine.time.sleep", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                engine.run_forever(interval=5)
        self.assertEqual(broker.operating_state()["desired_state"], "STOPPED")
        with sqlite3.connect(target) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM positions").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT cash FROM account").fetchone()[0], 73)

    def test_pending_explicit_stop_remains_pending_on_restart(self):
        from onyx_quantx.paper import PaperBroker

        target = self.root / "migrated.db"
        database.migrate(self.source, target)
        broker = PaperBroker(db_path=target)
        broker.request_operating_state("STOPPED")
        self.assertEqual(broker.disarm_on_engine_start()["status"], "STOPPING")
        self.assertFalse(broker.complete_stop_if_flat())
        with sqlite3.connect(target) as db:
            db.execute("DELETE FROM positions")
        self.assertTrue(broker.complete_stop_if_flat())
        self.assertEqual(broker.operating_state()["status"], "STOPPED")

    def test_completed_stop_does_not_override_new_start(self):
        from onyx_quantx.paper import PaperBroker

        target = self.root / "migrated.db"
        database.migrate(self.source, target)
        broker = PaperBroker(db_path=target)
        broker.request_operating_state("STOPPED")
        broker.request_operating_state("RUNNING")
        self.assertFalse(broker.complete_stop_if_flat())
        self.assertEqual(broker.operating_state()["desired_state"], "RUNNING")


class ServiceConfigurationTests(unittest.TestCase):
    def setUp(self):
        DatabaseDeploymentTests.setUp(self)

    def test_units_force_demo_and_isolate_dashboard_credentials(self):
        engine = (ROOT / "deploy/systemd/onyx-quantx-engine.service").read_text()
        dashboard = (ROOT / "deploy/systemd/onyx-quantx-dashboard.service").read_text()
        engine_start = next(line for line in engine.splitlines() if line.startswith("ExecStart="))
        dashboard_start = next(line for line in dashboard.splitlines() if line.startswith("ExecStart="))
        for start in (engine_start, dashboard_start):
            self.assertIn("TRADING_MODE=DEMO", start)
            self.assertIn("LIVE_TRADING_ENABLED=false", start)
            self.assertIn("DEMO_TRADING_ENABLED=true", start)
            self.assertIn("BINGX_DEMO_MODE=true", start)
        self.assertIn("EnvironmentFile=-/etc/onyx-quantx/credentials.env", engine)
        self.assertIn("User=onyx\n", engine)
        self.assertIn("User=onyx-dashboard\n", dashboard)
        self.assertIn("Group=onyx\n", dashboard)
        self.assertNotIn("credentials.env", dashboard)
        self.assertIn("EnvironmentFile=-/etc/onyx-quantx/dashboard.env", dashboard)
        self.assertIn("UnsetEnvironment=BINGX_API_KEY BINGX_API_SECRET", dashboard)
        self.assertIn("ExecStartPre=", engine)
        self.assertIn("Restart=on-failure", engine)
        self.assertIn("RestartPreventExitStatus=78", engine)
        self.assertIn("ExecStartPre=", dashboard)
        self.assertIn("Conflicts=onyx-quantx.service", engine)
        self.assertIn("Conflicts=onyx-dashboard.service", dashboard)
        self.assertIn("Before=onyx-quantx.service", engine)
        self.assertIn("Before=onyx-dashboard.service", dashboard)
        self.assertIn("ONYX_REQUIRE_EXISTING_DB=true", engine)
        self.assertIn("ONYX_REQUIRE_EXISTING_DB=true", dashboard)
        for unit in (engine, dashboard):
            self.assertIn("/var/lib/onyx-quantx/active/onyx.db", unit)

    def test_scripts_are_valid_shell(self):
        for script in (ROOT / "deploy").glob("*.sh"):
            subprocess.run(["bash", "-n", str(script)], check=True)

    def test_runtime_preflight_disarms_without_creating_or_emptying_database(self):
        target = self.root / "migrated.db"
        database.migrate(self.source, target)
        with sqlite3.connect(target) as db:
            db.execute(
                "UPDATE operating_state SET desired_state='RUNNING',status='RUNNING'"
            )
            db.execute("UPDATE engine_health SET status='RUNNING'")
        database.startup(target)
        database.verify_runtime(target)
        with sqlite3.connect(target) as db:
            self.assertEqual(db.execute(
                "SELECT desired_state,status FROM operating_state"
            ).fetchone(), ("STOPPED", "STOPPED"))
            self.assertEqual(db.execute(
                "SELECT status FROM engine_health"
            ).fetchone()[0], "STOPPED")
            self.assertEqual(db.execute(
                "SELECT exchange_order_id FROM exchange_fills WHERE id=1"
            ).fetchone()[0], "exchange-1")

    def test_runtime_preflight_preserves_pending_operator_stop(self):
        target = self.root / "migrated.db"
        database.migrate(self.source, target)
        with sqlite3.connect(target) as db:
            db.execute(
                "UPDATE operating_state SET desired_state='STOPPED',status='STOPPING'"
            )
        database.startup(target)
        with sqlite3.connect(target) as db:
            self.assertEqual(db.execute(
                "SELECT desired_state,status FROM operating_state"
            ).fetchone(), ("STOPPED", "STOPPING"))

    def test_service_database_guard_rejects_missing_and_empty_files(self):
        from onyx_quantx.paper import PaperBroker

        missing = self.root / "missing.db"
        empty = self.root / "empty.db"
        empty.touch()
        with patch.dict(os.environ, {"ONYX_REQUIRE_EXISTING_DB": "true"}):
            for path in (missing, empty):
                with self.subTest(path=path), self.assertRaises(RuntimeError):
                    PaperBroker(db_path=path)
        self.assertFalse(missing.exists())
        self.assertEqual(empty.stat().st_size, 0)

    def test_service_database_connections_never_recreate_a_removed_database(self):
        from onyx_quantx.paper import PaperBroker

        target = self.root / "migrated.db"
        database.migrate(self.source, target)
        with patch.dict(os.environ, {"ONYX_REQUIRE_EXISTING_DB": "true"}):
            broker = PaperBroker(db_path=target)
            target.unlink()
            with self.assertRaises((RuntimeError, sqlite3.OperationalError)):
                broker.snapshot()
        self.assertFalse(target.exists())


@unittest.skipUnless(os.geteuid() == 0, "root check is exercised with mocked host tools")
class UpgradeScriptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.log = self.root / "commands.log"
        self.prefix = self.root / "app"
        self.legacy = self.prefix / "ONYX_QUANT_X_v0.5.0"
        (self.legacy / "data").mkdir(parents=True)
        with sqlite3.connect(self.legacy / "data/onyx.db") as db:
            db.executescript(V05_SCHEMA)
        (self.root / "units").mkdir()
        self.env = {
            **os.environ,
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "LOG": str(self.log),
            "FIXTURE_ROOT": str(ROOT),
            "REAL_PYTHON": sys.executable,
            "PYTHONPATH": str(ROOT),
            "ONYX_INSTALL_PREFIX": str(self.prefix),
            "ONYX_STATE_DIR": str(self.root / "state"),
            "ONYX_BACKUP_DIR": str(self.root / "backups"),
            "ONYX_LEGACY_DB": str(self.legacy / "data/onyx.db"),
            "ONYX_UNIT_DIR": str(self.root / "units"),
            "ONYX_CONFIG_DIR": str(self.root / "config"),
        }
        self._command("systemctl", """#!/bin/bash
echo "systemctl $*" >> "$LOG"
if [[ "$1" == stop && -n "${FAKE_STOPPED_MARKER:-}" ]]; then
  touch "$FAKE_STOPPED_MARKER"
fi
if [[ "$1" == show ]]; then
  case "$3" in
    --property=LoadState) echo loaded ;;
    --property=ActiveState)
      if [[ -n "${FAKE_ACTIVE_STATE_UNTIL_STOP:-}" &&
            ! -e "${FAKE_STOPPED_MARKER:-}" ]]; then
        echo "$FAKE_ACTIVE_STATE_UNTIL_STOP"
      else
        echo "${FAKE_ACTIVE_STATE:-inactive}"
      fi ;;
    --property=MainPID) echo 0 ;;
    --property=TasksCurrent) echo "${FAKE_TASKS_CURRENT:-0}" ;;
  esac
fi
""")
        self._command("getent", """#!/bin/bash
if [[ "$1" == group && -e "$FIXTURE_ROOT_FOR_ID/group" ]]; then
  echo 'onyx:x:999:'; exit 0
fi
if [[ "$1" == passwd && "$2" == onyx && -e "$FIXTURE_ROOT_FOR_ID/onyx" ]]; then
  echo 'onyx:x:999:999::/nonexistent:/usr/sbin/nologin'; exit 0
fi
if [[ "$1" == passwd && "$2" == onyx-dashboard && -e "$FIXTURE_ROOT_FOR_ID/onyx-dashboard" ]]; then
  echo 'onyx-dashboard:x:998:999::/nonexistent:/usr/sbin/nologin'; exit 0
fi
exit 2
""")
        self.env["FIXTURE_ROOT_FOR_ID"] = str(self.root)
        self._command("groupadd", """#!/bin/bash
echo "groupadd $*" >> "$LOG"
touch "$FIXTURE_ROOT_FOR_ID/group"
""")
        self._command("useradd", """#!/bin/bash
echo "useradd $*" >> "$LOG"
touch "$FIXTURE_ROOT_FOR_ID/${@: -1}"
""")
        self._command("chown", "#!/bin/bash\nexit 0\n")
        self._command("mv", """#!/bin/bash
args=("$@")
target="${args[-1]}"
if [[ -n "${FAIL_LINK_TARGET:-}" && "$target" == "$FAIL_LINK_TARGET" &&
      ! -e "${FAIL_LINK_MARKER:-}" ]]; then
  touch "$FAIL_LINK_MARKER"
  exit 1
fi
exec /bin/mv "$@"
""")
        self._command("install", """#!/usr/bin/python3
import os, shutil, sys
args=sys.argv[1:]
with open(os.environ["LOG"], "a") as log:
    log.write("install " + " ".join(args) + "\\n")
directory='-d' in args
paths=[]
i=0
while i < len(args):
    if args[i] in ('-m','-o','-g'):
        i += 2
    elif args[i].startswith('-'):
        i += 1
    else:
        paths.append(args[i]); i += 1
if directory:
    for path in paths: os.makedirs(path, exist_ok=True)
else:
    shutil.copyfile(paths[0], paths[1])
""")
        self._command("git", """#!/bin/bash
echo "git $*" >> "$LOG"
if [[ "$1" == clone ]]; then
  dest="${@: -1}"
  mkdir -p "$dest"
  cp -r "$FIXTURE_ROOT/deploy" "$dest/"
  : > "$dest/requirements.txt"
fi
exit 0
""")
        self._command("python3", """#!/bin/bash
if [[ "$1" == "-m" && "$2" == "venv" ]]; then
  mkdir -p "$3/bin"
  cp "$0" "$3/bin/python"
  chmod +x "$3/bin/python"
  exit 0
fi
if [[ "$1" == "-m" && "$2" == "pip" ]]; then exit 0; fi
if [[ "${FAIL_MIGRATION:-}" == 1 && "$2" == "migrate" ]]; then exit 1; fi
echo "python $*" >> "$LOG"
exec "$REAL_PYTHON" "$@"
""")

    def _command(self, name, text):
        target = self.bin / name
        target.write_text(text)
        target.chmod(0o755)

    def _run(self, script, *args, **env):
        return subprocess.run(
            ["bash", str(ROOT / "deploy" / script), *args],
            env={**self.env, **env}, capture_output=True, text=True, check=False,
        )

    def test_separate_service_identities_share_sqlite_wal(self):
        os.chmod(self.root, 0o755)
        directory = self.root / "shared-db"
        directory.mkdir()
        os.chown(directory, 45001, 45000)
        directory.chmod(0o770)
        db_path = directory / "shared.db"
        db_path.touch(mode=0o660)
        os.chown(db_path, 45001, 45000)
        db_path.chmod(0o660)

        engine = subprocess.Popen(
            ["/usr/bin/python3", "-u", "-c",
             ("import sqlite3,sys; d=sqlite3.connect(sys.argv[1]);"
             "d.execute('PRAGMA journal_mode=WAL');"
             "d.execute('CREATE TABLE sample(value INTEGER)'); d.commit();"
             "print('ready',flush=True); input();"
             "print(d.execute('SELECT value FROM sample').fetchone()[0])"),
             str(db_path)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, user=45001, group=45000, extra_groups=(), umask=0o007,
        )
        try:
            self.assertEqual(engine.stdout.readline().strip(), "ready")
            dashboard = subprocess.run(
                ["/usr/bin/python3", "-c",
                 ("import sqlite3,sys; d=sqlite3.connect(sys.argv[1]);"
                  "d.execute('INSERT INTO sample VALUES (42)'); d.commit()"),
                 str(db_path)],
                capture_output=True, text=True, check=False, timeout=10,
                user=45002, group=45000, extra_groups=(), umask=0o007,
            )
            self.assertEqual(dashboard.returncode, 0, dashboard.stderr)
            output, error = engine.communicate("\n", timeout=10)
            self.assertEqual(engine.returncode, 0, error)
            self.assertEqual(output.strip(), "42")
        finally:
            if engine.poll() is None:
                engine.kill()
                engine.wait()

    def test_existing_install_stops_legacy_services_before_backup_and_sets_up_user(self):
        config = self.root / "config"
        config.mkdir()
        credentials = config / "credentials.env"
        credentials.write_text("test-only-placeholder\n")
        credentials.chmod(0o600)
        dashboard_env = config / "dashboard.env"
        dashboard_env.write_text("DASHBOARD_TOKEN=test-only-placeholder\n")
        dashboard_env.chmod(0o600)
        result = self._run("upgrade-release.sh", "release-v1", "fixture")
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = self.log.read_text().splitlines()
        stop_engine = lines.index("systemctl stop onyx-quantx.service")
        stop_dashboard = lines.index("systemctl stop onyx-dashboard.service")
        backup = next(i for i, line in enumerate(lines) if "database.py backup" in line)
        self.assertLess(stop_engine, backup)
        self.assertLess(stop_dashboard, backup)
        self.assertTrue(any(line.startswith("useradd --system") for line in lines))
        self.assertTrue(any(line.startswith("groupadd --system") for line in lines))
        self.assertIn(
            "systemctl stop onyx-quantx-demo-check.service", lines
        )
        self.assertIn(
            "systemctl mask --force onyx-quantx-demo-check.service", lines
        )
        self.assertIn(
            "install -d -m 750 -o root -g onyx "
            f"{self.root / 'state'} {self.root / 'state/databases'}",
            lines,
        )
        self.assertFalse(any("systemctl start" in line for line in lines))
        active = self.root / "state/active/onyx.db"
        with sqlite3.connect(active) as db:
            self.assertEqual(db.execute("SELECT cash FROM account").fetchone()[0], 73)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM positions").fetchone()[0], 1)
        self.assertTrue((self.legacy / "data/onyx.db").exists())
        self.assertEqual(credentials.read_text(), "test-only-placeholder\n")
        self.assertEqual(credentials.stat().st_mode & 0o777, 0o600)
        self.assertEqual(dashboard_env.read_text(), "DASHBOARD_TOKEN=test-only-placeholder\n")
        self.assertEqual(dashboard_env.stat().st_mode & 0o777, 0o600)
        self.assertNotIn("test-only-placeholder", result.stdout + result.stderr)

    def test_insecure_dashboard_environment_file_aborts_upgrade(self):
        config = self.root / "config"
        config.mkdir()
        dashboard_env = config / "dashboard.env"
        dashboard_env.write_text("DASHBOARD_TOKEN=test-only-placeholder\n")
        dashboard_env.chmod(0o644)
        result = self._run("upgrade-release.sh", "release-v1", "fixture")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must be root-owned mode 0600", result.stderr)
        self.assertNotIn("test-only-placeholder", result.stdout + result.stderr)
        self.assertFalse((self.root / "state/active").exists())

    def test_failed_service_stop_prevents_backup_and_all_changes(self):
        result = self._run(
            "upgrade-release.sh", "release-v1", "fixture", FAKE_ACTIVE_STATE="active",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root / "backups").exists())
        self.assertFalse((self.root / "state").exists())

    def test_orphan_service_tasks_prevent_backup_and_release_changes(self):
        result = self._run(
            "upgrade-release.sh", "release-v1", "fixture", FAKE_TASKS_CURRENT="1",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("tasks 1", result.stderr)
        self.assertFalse((self.root / "backups").exists())
        self.assertFalse((self.root / "state").exists())

    def test_unavailable_task_count_with_no_process_is_accepted(self):
        # Regression (2026-12-29 VPS failure): systemd returns "[not set]"
        # for TasksCurrent on units without cgroup accounting. With the
        # service inactive and MainPID 0 that must not abort deployment.
        result = self._run(
            "upgrade-release.sh", "release-v1", "fixture",
            FAKE_TASKS_CURRENT="[not set]",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.root / "state/active/onyx.db").exists())

    def test_aborted_deployment_restarts_previously_active_services(self):
        # Regression: a mid-deployment abort previously left services that
        # were running before the upgrade silently stopped.
        result = self._run(
            "upgrade-release.sh", "release-v1", "fixture",
            FAIL_MIGRATION="1",
            FAKE_ACTIVE_STATE_UNTIL_STOP="active",
            FAKE_STOPPED_MARKER=str(self.root / "stopped-once"),
        )
        self.assertNotEqual(result.returncode, 0)
        lines = self.log.read_text().splitlines()
        self.assertIn("systemctl start onyx-quantx-engine.service", lines)
        self.assertIn("systemctl start onyx-quantx-dashboard.service", lines)

    def test_successful_deployment_installs_demo_unit_and_stays_stopped(self):
        result = self._run("upgrade-release.sh", "release-v1", "fixture")
        self.assertEqual(result.returncode, 0, result.stderr)
        installed = (self.root / "units/onyx-quantx-engine.service").read_text()
        self.assertIn("TRADING_MODE=DEMO", installed)
        self.assertIn("LIVE_TRADING_ENABLED=false", installed)
        self.assertIn("BINGX_BASE_URL=https://open-api-vst.bingx.com", installed)
        self.assertNotIn("TRADING_MODE=PAPER", installed)
        lines = self.log.read_text().splitlines()
        self.assertFalse(any(line.startswith("systemctl start") for line in lines))

    def test_failed_migration_leaves_previous_release_and_database_untouched(self):
        result = self._run(
            "upgrade-release.sh", "release-v1", "fixture", FAIL_MIGRATION="1",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.prefix / "current").exists())
        self.assertFalse((self.root / "state/active").exists())
        backups = list((self.root / "backups").glob("*/onyx.db"))
        self.assertEqual(len(backups), 1)
        with sqlite3.connect(backups[0]) as db:
            self.assertEqual(db.execute("SELECT cash FROM account").fetchone()[0], 73)
        self.assertFalse(any("systemctl start" in line for line in self.log.read_text().splitlines()))

    def test_failed_upgrade_pointer_activation_restores_original_links(self):
        result = self._run(
            "upgrade-release.sh", "release-v1", "fixture",
            FAIL_LINK_TARGET=str(self.root / "state/active"),
            FAIL_LINK_MARKER=str(self.root / "failed-once"),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("original release and database pointers restored", result.stderr)
        for pointer in (
            self.prefix / "current", self.prefix / "previous",
            self.root / "state/active",
        ):
            self.assertFalse(pointer.is_symlink(), pointer)

    def test_unsafe_existing_service_identity_is_rejected(self):
        self._command("getent", """#!/bin/bash
if [[ "$1" == group ]]; then echo 'onyx:x:999:'; elif [[ "$2" == onyx ]]; then
  echo 'onyx:x:0:999::/root:/bin/bash'
else echo 'onyx-dashboard:x:998:999::/nonexistent:/usr/sbin/nologin'
fi
""")
        result = self._run("upgrade-release.sh", "release-v1", "fixture")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not a dedicated system identity", result.stderr)
        self.assertFalse((self.root / "state/active").exists())

    def test_restore_requires_confirmation_and_preserves_active_database(self):
        result = self._run("upgrade-release.sh", "release-v1", "fixture")
        self.assertEqual(result.returncode, 0, result.stderr)
        active = (self.root / "state/active").resolve()
        backup = next((self.root / "backups").glob("*/onyx.db"))
        with sqlite3.connect(active / "onyx.db") as db:
            db.execute("UPDATE account SET cash=88")
        result = self._run("restore.sh", str(backup))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.root / "state/active").resolve(), active)
        result = self._run("restore.sh", "--confirm-restore", str(backup))
        self.assertEqual(result.returncode, 0, result.stderr)
        with sqlite3.connect(active / "onyx.db") as db:
            self.assertEqual(db.execute("SELECT cash FROM account").fetchone()[0], 88)
        with sqlite3.connect(self.root / "state/active/onyx.db") as db:
            self.assertEqual(db.execute("SELECT cash FROM account").fetchone()[0], 73)
        snapshots = list((self.root / "backups").glob("*/onyx.db"))
        self.assertEqual(len(snapshots), 2)
        balances = []
        for path in snapshots:
            with sqlite3.connect(path) as db:
                balances.append(db.execute("SELECT cash FROM account").fetchone()[0])
        self.assertEqual(sorted(balances), [73, 88])

    def test_rollback_switches_release_only_and_keeps_database(self):
        result = self._run("upgrade-release.sh", "release-v1", "fixture")
        self.assertEqual(result.returncode, 0, result.stderr)
        active = (self.root / "state/active").resolve()
        result = self._run("rollback-release.sh")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.prefix / "current").resolve(), self.legacy)
        self.assertEqual((self.root / "state/active").resolve(), active)
        with sqlite3.connect(active / "onyx.db") as db:
            self.assertEqual(db.execute("SELECT cash FROM account").fetchone()[0], 73)

    def test_failed_rollback_pointer_switch_restores_original_links(self):
        result = self._run("upgrade-release.sh", "release-v1", "fixture")
        self.assertEqual(result.returncode, 0, result.stderr)
        current = (self.prefix / "current").resolve()
        previous = (self.prefix / "previous").resolve()
        active = (self.root / "state/active").resolve()
        result = self._run(
            "rollback-release.sh",
            FAIL_LINK_TARGET=str(self.prefix / "previous"),
            FAIL_LINK_MARKER=str(self.root / "failed-once"),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("original release pointers restored", result.stderr)
        self.assertEqual((self.prefix / "current").resolve(), current)
        self.assertEqual((self.prefix / "previous").resolve(), previous)
        self.assertEqual((self.root / "state/active").resolve(), active)


if __name__ == "__main__":
    unittest.main()
