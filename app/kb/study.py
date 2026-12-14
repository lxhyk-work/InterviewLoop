from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime, timedelta
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Any

from app.config import DATA_DIR

STUDY: Path = DATA_DIR / "study.sqlite3"
_ACTORS: frozenset[str] = frozenset({"user", "assisted", "ai"})
_INTERVALS: tuple[int, ...] = (1, 3, 7, 14)
_MAX_ANSWER: int = 8000
_SCHEMA: str = (
    "CREATE TABLE IF NOT EXISTS cards (id TEXT PRIMARY KEY, sid TEXT NOT NULL, idx INTEGER NOT NULL, "
    "project TEXT NOT NULL, question TEXT NOT NULL, sources_json TEXT NOT NULL, "
    "due TEXT NOT NULL, stage INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL);"
    "CREATE TABLE IF NOT EXISTS attempts (id INTEGER PRIMARY KEY AUTOINCREMENT, "
    "card_id TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE, "
    "actor TEXT NOT NULL, answer TEXT NOT NULL, passed INTEGER NOT NULL, created_at TEXT NOT NULL);"
    "CREATE INDEX IF NOT EXISTS idx_cards_due ON cards(due);"
    "CREATE INDEX IF NOT EXISTS idx_attempts_card ON attempts(card_id, id);"
    "CREATE TABLE IF NOT EXISTS previous_sources (id INTEGER PRIMARY KEY, card_id TEXT NOT NULL, "
    "sources_json TEXT NOT NULL, replaced_at TEXT NOT NULL, last_attempt INTEGER NOT NULL);"
    "CREATE INDEX IF NOT EXISTS by_card_version ON previous_sources(card_id, id);"
)


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _card_id(sid: str, index: int, question: str, project: str) -> str:
    raw = json.dumps([sid, index, question, project], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    Path(STUDY).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(STUDY)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript(_SCHEMA)
        with conn:
            yield conn
    finally:
        conn.close()


def _row_to_card(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"], "sid": row["sid"], "idx": int(row["idx"]),
        "project": row["project"], "question": row["question"],
        "due": row["due"], "stage": int(row["stage"]),
    }


def _next_schedule(stage: int, passed: bool, today: date) -> tuple[int, str]:
    if not passed:
        return 0, (today + timedelta(days=1)).isoformat()
    next_stage = min(max(0, stage) + 1, len(_INTERVALS))
    return next_stage, (today + timedelta(days=_INTERVALS[next_stage - 1])).isoformat()


def _load_details(conn: sqlite3.Connection, card_id: str) -> dict[str, Any]:
    row = conn.execute(
        "SELECT id, sid, idx, project, question, sources_json, due, stage FROM cards WHERE id = ?", (card_id,)
    ).fetchone()
    if row is None:
        raise ValueError("找不到复习题")
    rows = conn.execute(
        "SELECT actor, answer, passed, created_at FROM attempts WHERE card_id = ? ORDER BY id ASC", (card_id,)
    ).fetchall()
    return {
        **_row_to_card(row),
        "sources": json.loads(row["sources_json"]),
        "attempts": [
            {"actor": r["actor"], "answer": r["answer"], "passed": bool(r["passed"]), "created_at": r["created_at"]}
            for r in rows
        ],
    }


def enqueue(sid: str, index: int, turn: dict[str, Any], project: str) -> dict[str, Any]:
    if not isinstance(turn, dict):
        raise ValueError("turn must be a dict")
    question = str(turn.get("question") or "").strip()
    if not question:
        raise ValueError("question must be nonblank")
    sources = [] if turn.get("sources") is None else turn.get("sources")
    if not isinstance(sources, list):
        raise ValueError("sources must be a list")
    idx = int(index)
    cid = _card_id(sid, idx, question, project)
    with _connect() as conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO cards (id, sid, idx, project, question, sources_json, due, stage, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)",
            (cid, sid, idx, project, question, json.dumps(sources, ensure_ascii=False), date.today().isoformat(), _now()),
        )
        return {"id": cid, "duplicate": cur.rowcount == 0}


def cards(project: str = "", due_only: bool = True) -> list[dict[str, Any]]:
    clauses = (["project = ?"] if project else []) + (["due <= ?"] if due_only else [])
    params: list[Any] = ([project] if project else []) + ([date.today().isoformat()] if due_only else [])
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"SELECT id, sid, idx, project, question, due, stage FROM cards{where} ORDER BY due ASC, created_at ASC, id ASC"
    with _connect() as conn:
        return [_row_to_card(r) for r in conn.execute(sql, params).fetchall()]


def details(card_id: str) -> dict[str, Any]:
    with _connect() as conn:
        result = _load_details(conn, card_id)
        result["versions"] = [
            {"sources": json.loads(row[0]), "replaced_at": row[1], "last_attempt": row[2]}
            for row in conn.execute("SELECT sources_json,replaced_at,last_attempt FROM previous_sources "
                                    "WHERE card_id=? ORDER BY id", (card_id,))
        ]
        return result


def snapshots(project: str = "") -> list[dict]:
    """A private batch read. Evidence must not be sent with the public question list."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT c.*, EXISTS(SELECT 1 FROM previous_sources p WHERE p.card_id=c.id) AS revised "
            "FROM cards c WHERE ?='' OR project=? ORDER BY due, created_at, id", (project, project))
        return [{**_row_to_card(r), "sources": json.loads(r["sources_json"]), "revised": bool(r["revised"])}
                for r in rows]


def accept_sources(card_id: str, old: list[dict], new: list[dict]) -> None:
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT sources_json FROM cards WHERE id=?", (card_id,)).fetchone()
        if row is None or json.loads(row[0]) != old or old == new:
            raise ValueError("复习卡已变化，请刷新")
        count = conn.execute("SELECT count(*) FROM attempts WHERE card_id=?", (card_id,)).fetchone()[0]
        conn.execute("INSERT INTO previous_sources(card_id,sources_json,replaced_at,last_attempt) VALUES(?,?,?,?)",
                     (card_id, row[0], _now(), count))
        conn.execute("UPDATE cards SET sources_json=?,stage=0,due=? WHERE id=?",
                     (json.dumps(new, ensure_ascii=False), date.today().isoformat(), card_id))


def record(card_id: str, answer: str, actor: str, passed: bool) -> dict[str, Any]:
    if actor not in _ACTORS:
        raise ValueError(f"invalid actor: {actor!r}")
    if not isinstance(answer, str) or not answer.strip() or len(answer) > _MAX_ANSWER:
        raise ValueError("请填写回答，最多 8000 字")
    text, passed_flag = answer.strip(), bool(passed)
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT stage FROM cards WHERE id = ?", (card_id,)).fetchone()
        if row is None:
            raise ValueError("找不到复习题")
        conn.execute(
            "INSERT INTO attempts (card_id, actor, answer, passed, created_at) VALUES (?, ?, ?, ?, ?)",
            (card_id, actor, text, int(passed_flag), _now()),
        )
        if actor == "user":
            stage, due = _next_schedule(int(row["stage"]), passed_flag, date.today())
            conn.execute("UPDATE cards SET stage = ?, due = ? WHERE id = ?", (stage, due, card_id))
        return _load_details(conn, card_id)
