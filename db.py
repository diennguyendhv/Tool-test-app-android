"""SQLite state & history tracker for real-device cross-testing."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from app_paths import data_dir

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")


def _today() -> str:
    return datetime.now(VN_TZ).date().isoformat()


class TestDatabase:
    """Persists app states, visited UI elements, screenshot hashes, and daily sessions."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        if db_path is None:
            db_path = data_dir() / "tester.db"
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS apps (
                    package_name TEXT PRIMARY KEY,
                    app_name TEXT NOT NULL,
                    owner_name TEXT DEFAULT '',
                    status TEXT DEFAULT 'active',
                    first_seen_at TEXT NOT NULL,
                    installed_at TEXT DEFAULT '',
                    last_tested_date TEXT DEFAULT '',
                    total_tests INTEGER DEFAULT 0,
                    owner_note TEXT DEFAULT '',
                    installed_by_tool INTEGER DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS test_sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    package_name TEXT NOT NULL,
                    test_date TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    duration_sec REAL DEFAULT 0,
                    visited_labels TEXT DEFAULT '[]',
                    visited_activities TEXT DEFAULT '[]',
                    screenshot_path TEXT DEFAULT '',
                    screenshot_dhash TEXT DEFAULT '',
                    report_text TEXT DEFAULT '',
                    crashes_found TEXT DEFAULT '[]',
                    submitted INTEGER DEFAULT 0,
                    outcome TEXT DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS visited_elements (
                    package_name TEXT NOT NULL,
                    element_sig TEXT NOT NULL,
                    last_visited_date TEXT NOT NULL,
                    visit_count INTEGER DEFAULT 1,
                    PRIMARY KEY (package_name, element_sig)
                );
                """
            )
            columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(apps)")}
            if "installed_by_tool" not in columns:
                self._conn.execute("ALTER TABLE apps ADD COLUMN installed_by_tool INTEGER DEFAULT 0")

    def close(self) -> None:
        self._conn.close()

    def upsert_app(
        self,
        package_name: str,
        app_name: str,
        owner_name: str = "",
        owner_note: str = "",
        installed: bool = False,
    ) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        installed_at = now if installed else ""
        with self._conn:
            existing = self._conn.execute(
                "SELECT package_name, installed_at FROM apps WHERE package_name = ?",
                (package_name,),
            ).fetchone()
            if existing:
                new_installed = existing["installed_at"] or installed_at
                self._conn.execute(
                    """
                    UPDATE apps
                    SET app_name = COALESCE(NULLIF(?, ''), app_name),
                        owner_name = COALESCE(NULLIF(?, ''), owner_name),
                        owner_note = COALESCE(NULLIF(?, ''), owner_note),
                        installed_at = COALESCE(NULLIF(?, ''), installed_at)
                    WHERE package_name = ?
                    """,
                    (app_name, owner_name, owner_note, new_installed, package_name),
                )
            else:
                self._conn.execute(
                    """
                    INSERT INTO apps (
                        package_name, app_name, owner_name, status,
                        first_seen_at, installed_at, owner_note
                    ) VALUES (?, ?, ?, 'active', ?, ?, ?)
                    """,
                    (package_name, app_name, owner_name, now, installed_at, owner_note),
                )

    def mark_app_status(self, package_name: str, status: str) -> None:
        with self._conn:
            self._conn.execute(
                "UPDATE apps SET status = ? WHERE package_name = ?",
                (status, package_name),
            )

    def mark_installed_by_tool(self, package_name: str) -> None:
        with self._conn:
            self._conn.execute(
                "UPDATE apps SET installed_by_tool = 1 WHERE package_name = ?",
                (package_name,),
            )

    def get_app_status(self, package_name: str) -> str:
        row = self._conn.execute(
            "SELECT status FROM apps WHERE package_name = ?",
            (package_name,),
        ).fetchone()
        return row["status"] if row else "active"

    def was_tested_today(self, package_name: str) -> bool:
        today = _today()
        row = self._conn.execute(
            """
            SELECT 1 FROM test_sessions
            WHERE package_name = ? AND test_date = ? AND submitted = 1
            LIMIT 1
            """,
            (package_name, today),
        ).fetchone()
        return row is not None

    def count_submitted_today(self) -> int:
        today = _today()
        row = self._conn.execute(
            "SELECT COUNT(DISTINCT package_name) AS cnt FROM test_sessions WHERE test_date = ? AND submitted = 1",
            (today,),
        ).fetchone()
        return int(row["cnt"]) if row else 0

    def get_app_retention_rows(self) -> list[dict[str, Any]]:
        """Return app records ranked by successful test history for device cleanup."""
        rows = self._conn.execute(
            """
            SELECT a.package_name, a.app_name, a.status, a.total_tests, a.installed_by_tool,
                   a.last_tested_date,
                   MAX(CASE WHEN s.submitted = 1 THEN s.started_at ELSE '' END) AS last_success_at,
                   MAX(CASE WHEN s.submitted = 1 THEN 1 ELSE 0 END) AS has_success
            FROM apps a
            LEFT JOIN test_sessions s ON s.package_name = a.package_name
            GROUP BY a.package_name
            ORDER BY has_success DESC, a.total_tests DESC, last_success_at DESC, a.app_name COLLATE NOCASE
            """
        ).fetchall()
        return [dict(row) for row in rows]

    def get_previous_dhashes(self, package_name: str) -> list[str]:
        rows = self._conn.execute(
            """
            SELECT screenshot_dhash FROM test_sessions
            WHERE package_name = ? AND screenshot_dhash != ''
            ORDER BY id DESC LIMIT 20
            """,
            (package_name,),
        ).fetchall()
        return [r["screenshot_dhash"] for r in rows]

    def get_visited_element_counts(self, package_name: str) -> dict[str, int]:
        rows = self._conn.execute(
            "SELECT element_sig, visit_count FROM visited_elements WHERE package_name = ?",
            (package_name,),
        ).fetchall()
        return {r["element_sig"]: int(r["visit_count"]) for r in rows}

    def record_visited_elements(self, package_name: str, sigs: list[str]) -> None:
        today = _today()
        with self._conn:
            for sig in sigs:
                if not sig:
                    continue
                self._conn.execute(
                    """
                    INSERT INTO visited_elements (package_name, element_sig, last_visited_date, visit_count)
                    VALUES (?, ?, ?, 1)
                    ON CONFLICT(package_name, element_sig) DO UPDATE SET
                        last_visited_date = excluded.last_visited_date,
                        visit_count = visited_elements.visit_count + 1
                    """,
                    (package_name, sig, today),
                )

    def record_session(
        self,
        package_name: str,
        duration_sec: float,
        visited_labels: list[str],
        visited_activities: list[str],
        screenshot_path: str,
        screenshot_dhash: str,
        report_text: str,
        crashes_found: list[str],
        submitted: bool,
        outcome: str,
    ) -> None:
        today = _today()
        now = datetime.now().isoformat(timespec="seconds")
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO test_sessions (
                    package_name, test_date, started_at, duration_sec,
                    visited_labels, visited_activities, screenshot_path,
                    screenshot_dhash, report_text, crashes_found, submitted, outcome
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    package_name,
                    today,
                    now,
                    round(duration_sec, 1),
                    json.dumps(visited_labels, ensure_ascii=False),
                    json.dumps(visited_activities, ensure_ascii=False),
                    screenshot_path,
                    screenshot_dhash,
                    report_text,
                    json.dumps(crashes_found, ensure_ascii=False),
                    1 if submitted else 0,
                    outcome,
                ),
            )
            if submitted:
                self._conn.execute(
                    """
                    UPDATE apps
                    SET last_tested_date = ?, total_tests = total_tests + 1
                    WHERE package_name = ?
                    """,
                    (today, package_name),
                )

    def get_summary_today(self) -> dict[str, Any]:
        today = _today()
        rows = self._conn.execute(
            """
            SELECT outcome, COUNT(*) AS cnt
            FROM test_sessions
            WHERE test_date = ?
            GROUP BY outcome
            """,
            (today,),
        ).fetchall()
        return {r["outcome"]: int(r["cnt"]) for r in rows}

    def get_sessions_today(self) -> list[dict[str, Any]]:
        today = _today()
        rows = self._conn.execute(
            """
            SELECT s.package_name, COALESCE(a.app_name, s.package_name) AS app_name,
                   MAX(s.started_at) AS last_attempt_at, MAX(s.submitted) AS submitted,
                   COUNT(*) AS attempts, GROUP_CONCAT(DISTINCT s.outcome) AS outcomes
            FROM test_sessions s
            LEFT JOIN apps a ON a.package_name = s.package_name
            WHERE s.test_date = ?
            GROUP BY s.package_name
            ORDER BY last_attempt_at
            """,
            (today,),
        ).fetchall()
        return [dict(row) for row in rows]
