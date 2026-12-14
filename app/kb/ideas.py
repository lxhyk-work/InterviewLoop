from __future__ import annotations

import json
import re
import sqlite3
import time
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any
from app.config import DATA_DIR

IDEAS: Path = DATA_DIR / "ideas.sqlite3"
PROJECTS = frozenset({"trainlab", "backend", "embodied", "general"})
STATES = frozenset({"open", "deferred"})
NOTES = ("objection", "experiment", "criterion", "revisit", "question", "related")
FIELDS = ("topic", *NOTES)
_SCHEMA = (
    "PRAGMA foreign_keys=ON;"
    "CREATE TABLE IF NOT EXISTS ideas(id TEXT PRIMARY KEY,project TEXT NOT NULL,norm_topic TEXT NOT NULL,state TEXT NOT NULL,topic TEXT NOT NULL,objection TEXT NOT NULL,experiment TEXT NOT NULL,criterion TEXT NOT NULL,revisit TEXT NOT NULL,question TEXT NOT NULL,related TEXT NOT NULL,updated_at INTEGER NOT NULL,UNIQUE(project,norm_topic));"
    "CREATE TABLE IF NOT EXISTS idea_origins(idea_id TEXT NOT NULL,sid TEXT NOT NULL,idx INTEGER NOT NULL,history_json TEXT NOT NULL,seq INTEGER NOT NULL,PRIMARY KEY(idea_id,sid,idx),FOREIGN KEY(idea_id) REFERENCES ideas(id) ON DELETE CASCADE);"
    "CREATE TABLE IF NOT EXISTS idea_turns(id INTEGER PRIMARY KEY AUTOINCREMENT,idea_id TEXT NOT NULL,role TEXT NOT NULL,text TEXT NOT NULL,FOREIGN KEY(idea_id) REFERENCES ideas(id) ON DELETE CASCADE);"
)


def _connect() -> sqlite3.Connection:
    IDEAS.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(IDEAS)
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    return conn


def _norm_topic(topic: str) -> str:
    return re.sub(r"[\W_]+", "", topic.casefold())


def _check_project(project: str, allow_empty: bool = False) -> str:
    if not isinstance(project, str) or (not (allow_empty and project == "") and project not in PROJECTS):
        raise ValueError(f"无效的项目名称: {project}")
    return project


def _check_id(idea_id: str) -> str:
    if not isinstance(idea_id, str) or not idea_id.strip():
        raise ValueError("想法 ID 不能为空")
    return idea_id.strip()


def _norm_summary(summary: dict[str, Any]) -> dict[str, str]:
    if not isinstance(summary, dict):
        raise ValueError("摘要必须为字典")
    out: dict[str, str] = {}
    for k in FIELDS:
        v = "" if summary.get(k) is None else summary.get(k)
        if not isinstance(v, str):
            raise ValueError(f"摘要字段 {k} 必须为字符串")
        out[k] = v.strip()
    if not _norm_topic(out["topic"]):
        raise ValueError("想法主题不能为空")
    return out


def _norm_history(history: list[dict[str, Any]]) -> list[dict[str, str]]:
    if not isinstance(history, list):
        raise ValueError("历史记录必须为列表")
    out: list[dict[str, str]] = []
    for item in history:
        if not isinstance(item, dict):
            raise ValueError("历史记录条目必须为字典")
        r, t = ("" if item.get(k) is None else item.get(k) for k in ("role", "text"))
        if not isinstance(r, str) or not isinstance(t, str):
            raise ValueError("历史记录字段 role 和 text 必须为字符串")
        if r.strip() and t.strip():
            out.append({"role": r.strip(), "text": t.strip()})
    return out


def _merge_note(old: str, new: str) -> str:
    if not new or not old:
        return old or new
    seen = {ln.strip() for ln in old.splitlines() if ln.strip()}
    add = [ln for ln in new.splitlines() if ln.strip() and ln.strip() not in seen]
    return f"{old}\n" + "\n".join(add) if add else old


def _merge_history(old: list[dict[str, str]], new: list[dict[str, str]]) -> list[dict[str, str]]:
    if not new or (len(old) >= len(new) and old[: len(new)] == new):
        return list(old)
    if not old or (len(new) >= len(old) and new[: len(old)] == old):
        return list(new)
    return old + [t for t in new if t not in old]


def put(project: str, sid: str, index: int, summary: dict[str, Any], history: list[dict[str, Any]]) -> dict[str, Any]:
    proj = _check_project(project)
    if not isinstance(sid, str) or not sid.strip():
        raise ValueError("来源会话 ID 不能为空")
    if isinstance(index, bool) or not isinstance(index, int) or index < 0:
        raise ValueError("来源索引必须为非负整数")
    src_sid, data, turns = sid.strip(), _norm_summary(summary), _norm_history(history)
    norm = _norm_topic(data["topic"])
    if not norm:
        raise ValueError("请给出具体的假设")
    with closing(_connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        now = max(time.time_ns(), conn.execute("SELECT COALESCE(MAX(updated_at),0) FROM ideas").fetchone()[0] + 1)
        row = conn.execute("SELECT * FROM ideas WHERE project=? AND norm_topic=?", (proj, norm)).fetchone()
        if row is None:
            idea_id, duplicate = uuid.uuid4().hex, False
            conn.execute("INSERT INTO ideas(id,project,norm_topic,state,topic,objection,experiment,criterion,revisit,question,related,updated_at) VALUES(?,?,?,'open',?,?,?,?,?,?,?,?)", (idea_id, proj, norm, *(data[k] for k in FIELDS), now))
        else:
            idea_id, duplicate = row["id"], True
            conn.execute("UPDATE ideas SET objection=?,experiment=?,criterion=?,revisit=?,question=?,related=?,updated_at=? WHERE id=?", (*(_merge_note(row[k], data[k]) for k in NOTES), now, idea_id))
        seq = conn.execute("SELECT COALESCE(MAX(seq),0)+1 FROM idea_origins WHERE idea_id=?", (idea_id,)).fetchone()[0]
        orig = conn.execute("SELECT history_json FROM idea_origins WHERE idea_id=? AND sid=? AND idx=?", (idea_id, src_sid, index)).fetchone()
        hjson = json.dumps(turns if orig is None else _merge_history(json.loads(orig["history_json"]), turns), ensure_ascii=False)
        conn.execute("INSERT INTO idea_origins(idea_id,sid,idx,history_json,seq) VALUES(?,?,?,?,?) ON CONFLICT(idea_id,sid,idx) DO UPDATE SET history_json=excluded.history_json,seq=excluded.seq", (idea_id, src_sid, index, hjson, seq))
    return {"id": idea_id, "duplicate": duplicate}


def list_ideas(project: str = "") -> list[dict[str, Any]]:
    proj = _check_project(project, allow_empty=True)
    params = (proj,) if proj else ()
    with closing(_connect()) as conn:
        rows = conn.execute("SELECT * FROM ideas" + (" WHERE project=?" if proj else "") + " ORDER BY updated_at DESC,rowid DESC", params).fetchall()
        orig_rows = conn.execute("SELECT o.idea_id,o.sid,o.idx FROM idea_origins o JOIN ideas i ON i.id=o.idea_id" + (" WHERE i.project=?" if proj else "") + " ORDER BY o.rowid ASC", params).fetchall()
    omap: dict[str, list[dict[str, Any]]] = {}
    for o in orig_rows:
        omap.setdefault(o["idea_id"], []).append({"sid": o["sid"], "index": o["idx"]})
    return [{k: r[k] for k in ("id", "project", "state", *FIELDS)} | {"origins": omap.get(r["id"], [])} for r in rows]


def get_idea(idea_id: str) -> dict[str, Any]:
    iid = _check_id(idea_id)
    with closing(_connect()) as conn:
        row = conn.execute("SELECT * FROM ideas WHERE id=?", (iid,)).fetchone()
        if row is None:
            raise ValueError(f"未找到想法: {iid}")
        orig_rows = conn.execute("SELECT sid,idx,history_json,seq FROM idea_origins WHERE idea_id=? ORDER BY rowid ASC", (iid,)).fetchall()
        turn_rows = conn.execute("SELECT role,text FROM idea_turns WHERE idea_id=? ORDER BY id ASC", (iid,)).fetchall()
    origins = [{"sid": r["sid"], "index": r["idx"]} for r in orig_rows]
    history = [t for r in orig_rows for t in json.loads(r["history_json"])] + [{"role": t["role"], "text": t["text"]} for t in turn_rows]
    latest = max(orig_rows, key=lambda r: r["seq"]) if orig_rows else None
    return {k: row[k] for k in ("id", "project", "state", *FIELDS)} | {"origins": origins, "history": history, "sid": latest["sid"] if latest else "", "index": latest["idx"] if latest else 0}


def set_state(idea_id: str, state: str) -> None:
    iid = _check_id(idea_id)
    if not isinstance(state, str) or state not in STATES:
        raise ValueError(f"无效的状态: {state}")
    with closing(_connect()) as conn, conn:
        if conn.execute("UPDATE ideas SET state=? WHERE id=?", (state, iid)).rowcount == 0:
            raise ValueError(f"未找到想法: {iid}")


def append(idea_id: str, user: str, reviewer: str) -> None:
    iid = _check_id(idea_id)
    if not isinstance(user, str) or not isinstance(reviewer, str):
        raise ValueError("追问和评审内容必须为字符串")
    u, r = user.strip(), reviewer.strip()
    if not u and not r:
        raise ValueError("追问和评审内容不能同时为空")
    with closing(_connect()) as conn, conn:
        if conn.execute("SELECT 1 FROM ideas WHERE id=?", (iid,)).fetchone() is None:
            raise ValueError(f"未找到想法: {iid}")
        now = max(time.time_ns(), conn.execute("SELECT COALESCE(MAX(updated_at),0) FROM ideas").fetchone()[0] + 1)
        conn.executemany("INSERT INTO idea_turns(idea_id,role,text) VALUES(?,?,?)", [(iid, role, txt) for role, txt in (("user", u), ("reviewer", r)) if txt])
        conn.execute("UPDATE ideas SET updated_at=? WHERE id=?", (now, iid))
