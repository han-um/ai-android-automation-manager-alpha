"""기록 저장소. 실행 건의 상태는 여기 한 곳에만 있다 (SQLite 파일 하나).

자동 재시도는 앞 실행 건에 이어지는 새 실행 건으로 기록한다(retry_of).
"""
from __future__ import annotations

import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

KST = ZoneInfo("Asia/Seoul")

# 상태
WAITING = "대기"
RUNNING = "실행 중"
APPROVAL = "승인 대기"
SUCCESS = "성공"
FAILED = "실패"
STOPPED = "중단"
SKIPPED = "건너뜀"
OPEN_STATES = (WAITING, RUNNING, APPROVAL)
END_STATES = (SUCCESS, FAILED, STOPPED, SKIPPED)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    task        TEXT NOT NULL,
    device      TEXT NOT NULL,
    date        TEXT NOT NULL,           -- 한국 날짜 YYYY-MM-DD
    scheduled   TEXT,                    -- 예정 시각 HH:MM. 수동 실행은 NULL
    attempt     INTEGER NOT NULL DEFAULT 1,
    retry_of    INTEGER,                 -- 자동 재시도면 앞 실행 건의 id
    state       TEXT NOT NULL,
    summary     TEXT NOT NULL DEFAULT '',
    evidence    TEXT NOT NULL DEFAULT '',
    failure     TEXT,                    -- 실패 종류 (기기 연결 안 됨, 사용량 한도 등)
    approved    INTEGER NOT NULL DEFAULT 0,  -- 승인이 한 번이라도 떨어졌는지
    not_before  TEXT,                    -- 이 시각 전에는 시작하지 않는다 (재시도 대기)
    created_at  TEXT NOT NULL,
    started_at  TEXT,
    ended_at    TEXT
);
-- 같은 예정 건이 두 번 만들어지지 않게 한다
CREATE UNIQUE INDEX IF NOT EXISTS one_per_schedule
    ON runs (task, device, date, scheduled, attempt) WHERE scheduled IS NOT NULL;
-- 디스코드 알림 메시지가 어느 실행 건의 것인지 (답장으로 대상을 찾는 데 쓴다)
CREATE TABLE IF NOT EXISTS messages (
    message_id  INTEGER PRIMARY KEY,
    run_id      INTEGER NOT NULL
);
-- 그날 일어났어야 할 일. 지난 날의 기록을 볼 때, 그 뒤에 바뀐 지침서가 아니라 그날의 예정을 기준으로 삼기 위해 남긴다
CREATE TABLE IF NOT EXISTS expected (
    date    TEXT NOT NULL,
    task    TEXT NOT NULL,
    device  TEXT NOT NULL,
    hm      TEXT NOT NULL,
    PRIMARY KEY (date, task, device, hm)
);
-- 러너 자신의 상태 (마지막으로 살아 있던 시각 등)
CREATE TABLE IF NOT EXISTS meta (
    key    TEXT PRIMARY KEY,
    value  TEXT NOT NULL
);
"""

RUNNER_DOWN = "러너 꺼짐"  # 실패 종류: 러너가 꺼져 있어 예정 시각에 실행하지 못한 건


@dataclass
class Run:
    id: int
    task: str
    device: str
    date: str
    scheduled: str | None
    attempt: int
    retry_of: int | None
    state: str
    summary: str
    evidence: str
    failure: str | None
    approved: bool
    not_before: str | None
    created_at: str
    started_at: str | None
    ended_at: str | None

    @property
    def label(self) -> str:
        return f"{self.task}/{self.device}"

    @property
    def open(self) -> bool:
        return self.state in OPEN_STATES


def now() -> datetime:
    return datetime.now(KST)


def _iso(t: datetime | None) -> str | None:
    return t.isoformat(timespec="seconds") if t else None


class Store:
    def __init__(self, path: Path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock, self._db:
            self._db.executescript(_SCHEMA)

    def _run(self, row: sqlite3.Row) -> Run:
        d = dict(row)
        d["approved"] = bool(d["approved"])
        return Run(**d)

    def create(
        self,
        task: str,
        device: str,
        *,
        scheduled: str | None = None,
        date: str | None = None,
        retry_of: Run | None = None,
        not_before: datetime | None = None,
        state: str = WAITING,
        summary: str = "",
        failure: str | None = None,
    ) -> Run | None:
        """실행 건을 만든다. 같은 예정 건이 이미 있으면 만들지 않고 None."""
        t = now()
        if retry_of is not None:
            date, scheduled, attempt = retry_of.date, retry_of.scheduled, retry_of.attempt + 1
        else:
            date, attempt = date or t.strftime("%Y-%m-%d"), 1
        try:
            with self._lock, self._db:
                cur = self._db.execute(
                    "INSERT INTO runs (task, device, date, scheduled, attempt, retry_of, state, not_before,"
                    " created_at, ended_at, summary, failure) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (task, device, date, scheduled, attempt, retry_of.id if retry_of else None, state,
                     _iso(not_before), _iso(t), _iso(t) if state in END_STATES else None, summary, failure),
                )
        except sqlite3.IntegrityError:
            return None
        return self.get(cur.lastrowid)

    def get(self, run_id: int) -> Run | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        return self._run(row) if row else None

    def set_state(self, run_id: int, state: str, **fields) -> Run:
        """상태를 바꾼다. 이미 끝난 실행 건은 바꾸지 않는다."""
        t = _iso(now())
        if state == RUNNING:
            fields.setdefault("started_at", t)
        if state in END_STATES:
            fields.setdefault("ended_at", t)
        cols = ", ".join(f"{k} = ?" for k in ("state", *fields))
        marks = ",".join("?" * len(END_STATES))
        with self._lock, self._db:
            self._db.execute(
                f"UPDATE runs SET {cols} WHERE id = ? AND state NOT IN ({marks})",
                (state, *fields.values(), run_id, *END_STATES),
            )
        return self.get(run_id)  # type: ignore[return-value]

    def mark_approved(self, run_id: int) -> None:
        with self._lock, self._db:
            self._db.execute("UPDATE runs SET approved = 1 WHERE id = ?", (run_id,))

    def open_runs(self) -> list[Run]:
        marks = ",".join("?" * len(OPEN_STATES))
        with self._lock:
            rows = self._db.execute(
                f"SELECT * FROM runs WHERE state IN ({marks}) ORDER BY id", OPEN_STATES
            ).fetchall()
        return [self._run(r) for r in rows]

    def on_date(self, date: str) -> list[Run]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM runs WHERE date = ? ORDER BY id", (date,)).fetchall()
        return [self._run(r) for r in rows]

    def find_open(self, task: str, device: str) -> Run | None:
        return next((r for r in self.open_runs() if r.task == task and r.device == device), None)

    def note_expected(self, date: str, items: list[tuple[str, str, str]]) -> None:
        """그날의 예정 목록 (작업, 기기, HH:MM)을 기록해 둔다. 이미 있는 것은 그대로 둔다."""
        with self._lock, self._db:
            self._db.executemany("INSERT OR IGNORE INTO expected VALUES (?, ?, ?, ?)",
                                 [(date, task, device, hm) for task, device, hm in items])

    def expected_on(self, date: str) -> list[tuple[str, str, str]]:
        with self._lock:
            rows = self._db.execute("SELECT task, device, hm FROM expected WHERE date = ?", (date,)).fetchall()
        return [(r["task"], r["device"], r["hm"]) for r in rows]

    def set_alive(self, t: datetime) -> None:
        """러너가 이 시각에 살아 있었다고 적어 둔다."""
        with self._lock, self._db:
            self._db.execute("INSERT OR REPLACE INTO meta VALUES ('alive', ?)", (_iso(t),))

    def last_alive(self) -> datetime | None:
        with self._lock:
            row = self._db.execute("SELECT value FROM meta WHERE key = 'alive'").fetchone()
        return datetime.fromisoformat(row["value"]) if row else None

    def link_message(self, message_id: int, run_id: int) -> None:
        with self._lock, self._db:
            self._db.execute("INSERT OR REPLACE INTO messages VALUES (?, ?)", (message_id, run_id))

    def run_for_message(self, message_id: int) -> Run | None:
        with self._lock:
            row = self._db.execute("SELECT run_id FROM messages WHERE message_id = ?", (message_id,)).fetchone()
        return self.get(row["run_id"]) if row else None

    def retry_of(self, run_id: int) -> Run | None:
        """이 실행 건의 자동 재시도로 만들어진 실행 건."""
        with self._lock:
            row = self._db.execute("SELECT * FROM runs WHERE retry_of = ?", (run_id,)).fetchone()
        return self._run(row) if row else None
