from __future__ import annotations

import contextlib
import hashlib
import math
import pathlib
import re
import sqlite3
import time
from typing import Callable, Iterable

MAX_SNIPPET, CHUNK_SIZE, CHUNK_OVERLAP = 420, 800, 120
KIND_BOOST = {"tool": 1.28, "log": 1.24, "code": 1.12, "report": 1.10, "user": 1.0, "assistant": 0.94}

_RATIO_RE = re.compile(r"(?<![0-9/])\d+/\d+(?![0-9/])")
_IDENT_RE = re.compile(r"[A-Za-z0-9_]+(?:[.\-][A-Za-z0-9_]+)*")
_CAMEL_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z]|\d|$)|[A-Z]?[a-z]+|\d+")
_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]+")
_WS_RE = re.compile(r"\s+")


def _tokenize(text: str, for_query: bool = False) -> list[str]:
    toks = [f"ratio_{m.group(0).replace('/', '_')}" for m in _RATIO_RE.finditer(text)]
    scan = _RATIO_RE.sub(" ", text) if for_query else text
    for m in _IDENT_RE.finditer(scan):
        raw = m.group(0)
        full = raw.lower().replace(".", "_").replace("-", "_")
        if full.strip("_"):
            toks.append(full)
        for part in re.split(r"[.\-]+", raw):
            pl = part.lower()
            if pl and pl != full and pl.strip("_"):
                toks.append(pl)
            for sp in part.split("_"):
                if not sp:
                    continue
                spl = sp.lower()
                if spl != pl and spl != full:
                    toks.append(spl)
                camel = _CAMEL_RE.findall(sp)
                if len(camel) > 1:
                    toks.extend(c.lower() for c in camel if c.lower() != spl and (len(c) >= 2 or c.isdigit()))
    for m in _CJK_RE.finditer(scan):
        run = m.group(0)
        toks.extend([run] if len(run) == 1 else (run[i : i + 2] for i in range(len(run) - 1)))
    return toks


def _extract_anchors(query: str) -> list[str]:
    anchors = [m.group(0).lower() for m in _RATIO_RE.finditer(query)]
    rest = _RATIO_RE.sub(" ", query)
    for m in _IDENT_RE.finditer(rest):
        w = m.group(0).lower()
        if len(w) >= 2 or w.isdigit():
            anchors.append(w)
    for m in _CJK_RE.finditer(rest):
        run = m.group(0)
        anchors.append(run)
        if len(run) > 2:
            anchors.extend(run[i : i + 2] for i in range(len(run) - 1))
    return list(dict.fromkeys(anchors))


def _chunk_text(text: str, size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP) -> list[str]:
    text = text.strip()
    if len(text) <= size:
        return [text] if text else []
    out, n, start = [], len(text), 0
    while start < n:
        end = min(n, start + size)
        if end < n:
            floor = start + int(size * 0.65)
            cut = text.rfind("\n", floor, end)
            if cut == -1:
                cut = text.rfind(" ", floor, end)
            if cut > start:
                end = cut
        piece = text[start:end].strip()
        if piece:
            out.append(piece)
        if end >= n:
            break
        nxt = max(end - overlap, start + 1)
        nl = text.find("\n", nxt, min(end, nxt + 60))
        start = nl + 1 if nl != -1 and nl + 1 < end else nxt
    return out


def _make_snippet(text: str, anchors: list[str], limit: int = MAX_SNIPPET) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    low, hits = text.lower(), []
    for idx, a in enumerate(anchors):
        pos = -1
        for _ in range(3):
            pos = low.find(a, pos + 1)
            if pos == -1:
                break
            hits.append((pos, idx))
    if not hits:
        cut = text.rfind("\n", int(limit * 0.6), limit - 1)
        if cut == -1:
            cut = text.rfind(" ", int(limit * 0.6), limit - 1)
        return (text[: cut if cut > 0 else limit - 1].rstrip() + "…")[:limit]
    hits.sort()
    best_pos = max(
        (p for p, _ in hits),
        key=lambda p: (len({i for q, i in hits if max(0, p - 90) <= q < max(0, p - 90) + limit - 2}), -p),
    )
    start = max(0, best_pos - 90)
    end = min(len(text), start + limit - 2)
    if end == len(text):
        start = max(0, end - (limit - 2))
    if start > 0:
        nl = text.find("\n", start, min(best_pos, start + 45))
        if nl != -1 and nl + 1 <= best_pos:
            start = nl + 1
    if end < len(text):
        cut = text.rfind("\n", max(best_pos + 1, end - 50), end)
        if cut == -1:
            cut = text.rfind(" ", max(best_pos + 1, end - 30), end)
        if cut > start:
            end = cut
    pre, suf = ("…" if start > 0 else ""), ("…" if end < len(text) else "")
    body = text[start:end].strip()[: limit - len(pre) - len(suf)].rstrip()
    return f"{pre}{body}{suf}"


class MemoryIndex:
    """本地增量 SQLite FTS5 记忆索引。"""

    def __init__(self, db: pathlib.Path) -> None:
        self.db = pathlib.Path(db)
        self.db.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            for i in range(6):
                try:
                    conn.execute("PRAGMA journal_mode = WAL")
                    conn.execute("PRAGMA synchronous = NORMAL")
                    break
                except sqlite3.OperationalError as exc:
                    if ("locked" in str(exc).lower() or "busy" in str(exc).lower()) and i < 5:
                        time.sleep(0.02 * (i + 1))
                        continue
                    raise
            with self._write_tx(conn):
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS sources ("
                    "project TEXT NOT NULL, source_id TEXT NOT NULL, version TEXT NOT NULL, "
                    "PRIMARY KEY (project, source_id))"
                )
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS chunks ("
                    "id INTEGER PRIMARY KEY AUTOINCREMENT, project TEXT NOT NULL, "
                    "source_id TEXT NOT NULL, kind TEXT NOT NULL, ref TEXT NOT NULL, text TEXT NOT NULL)"
                )
                conn.execute("CREATE INDEX IF NOT EXISTS idx_chunks_ps ON chunks(project, source_id)")
                conn.execute(
                    "CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts "
                    "USING fts5(tokens, tokenize=\"unicode61 tokenchars '_'\")"
                )

    @contextlib.contextmanager
    def _connect(self):
        conn = sqlite3.connect(str(self.db), timeout=30.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout = 15000")
            yield conn
        finally:
            conn.close()

    @contextlib.contextmanager
    def _write_tx(self, conn: sqlite3.Connection):
        for i in range(8):
            try:
                conn.execute("BEGIN IMMEDIATE")
                break
            except sqlite3.OperationalError as exc:
                if ("locked" in str(exc).lower() or "busy" in str(exc).lower()) and i < 7:
                    time.sleep(0.015 * (i + 1))
                    continue
                raise
        try:
            yield
            conn.execute("COMMIT")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise

    @staticmethod
    def _delete_source(conn: sqlite3.Connection, project: str, source_id: str) -> None:
        conn.execute(
            "DELETE FROM chunks_fts WHERE rowid IN (SELECT id FROM chunks WHERE project=? AND source_id=?)",
            (project, source_id),
        )
        conn.execute("DELETE FROM chunks WHERE project=? AND source_id=?", (project, source_id))
        conn.execute("DELETE FROM sources WHERE project=? AND source_id=?", (project, source_id))

    def sync(self, project: str, sources: dict[str, str], reader: Callable[[str], Iterable[dict]]) -> dict[str, int]:
        counts = {"updated": 0, "unchanged": 0, "removed": 0, "failed": 0}
        with self._connect() as conn:
            existing = {
                r["source_id"]: r["version"]
                for r in conn.execute("SELECT source_id, version FROM sources WHERE project=?", (project,))
            }
            stale = [sid for sid in existing if sid not in sources]
            if stale:
                with self._write_tx(conn):
                    for sid in stale:
                        self._delete_source(conn, project, sid)
                counts["removed"] = len(stale)
            for sid, ver in sources.items():
                if existing.get(sid) == ver:
                    counts["unchanged"] += 1
                    continue
                try:
                    prepared, seen = [], set()
                    for rec in reader(sid):
                        if not isinstance(rec, dict):
                            raise TypeError("记录必须为字典")
                        kind, ref = str(rec.get("kind") or "log"), str(rec.get("ref") or sid)
                        raw_text = rec.get("text")
                        if raw_text is None:
                            continue
                        for chunk in _chunk_text(str(raw_text)):
                            h = hashlib.sha1(_WS_RE.sub(" ", chunk.lower()).encode("utf-8")).hexdigest()
                            if (kind, h) in seen:
                                continue
                            seen.add((kind, h))
                            toks = _tokenize(f"{ref} {chunk}")
                            if toks:
                                prepared.append((kind, ref, chunk, " ".join(toks)))
                except Exception:
                    with self._write_tx(conn):
                        self._delete_source(conn, project, sid)
                    counts["failed"] += 1
                    continue
                with self._write_tx(conn):
                    self._delete_source(conn, project, sid)
                    for kind, ref, chunk, tok_str in prepared:
                        cur = conn.execute(
                            "INSERT INTO chunks(project, source_id, kind, ref, text) VALUES (?, ?, ?, ?, ?)",
                            (project, sid, kind, ref, chunk),
                        )
                        conn.execute("INSERT INTO chunks_fts(rowid, tokens) VALUES (?, ?)", (cur.lastrowid, tok_str))
                    conn.execute(
                        "INSERT OR REPLACE INTO sources(project, source_id, version) VALUES (?, ?, ?)",
                        (project, sid, ver),
                    )
                counts["updated"] += 1
        return counts

    def search(self, project: str, query: str, k: int = 6) -> list[dict]:
        if k <= 0 or not query or not query.strip():
            return []
        q_tokens = list(dict.fromkeys(_tokenize(query, for_query=True)))[:32]
        if not q_tokens:
            return []
        anchors, q_set = _extract_anchors(query), set(q_tokens)
        fts_expr = " OR ".join(f'"{t}"' for t in q_tokens)
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT c.source_id, c.kind, c.ref, c.text, chunks_fts.tokens, bm25(chunks_fts) AS rank "
                "FROM chunks_fts JOIN chunks c ON c.id = chunks_fts.rowid "
                "WHERE chunks_fts MATCH ? AND c.project = ? ORDER BY rank LIMIT ?",
                (fts_expr, project, max(k * 12, 60)),
            ).fetchall()
        cands = []
        # A standalone identifier is a named lookup. A shared suffix such as
        # "_token" by itself is too weak to identify the requested record.
        identifier = query.strip().lower()
        named = "_" in identifier and re.fullmatch(r"\w+", identifier)
        for r in rows:
            if named and identifier not in (r["ref"] + " " + r["text"]).lower():
                continue
            cov = len(q_set & set(r["tokens"].split())) / len(q_set)
            if cov <= 0.0:
                continue
            low_txt, low_ref = r["text"].lower(), r["ref"].lower()
            exact = sum(1 for a in anchors if a in low_txt or a in low_ref) / len(anchors) if anchors else 0.0
            base = (
                (1.5 * cov + 1.2 * exact + 0.35 * math.log1p(max(0.0, -float(r["rank"]))))
                * KIND_BOOST.get(r["kind"], 1.0)
                * (0.85 if len(r["text"].strip()) < 15 else 1.0)
            )
            snip = _make_snippet(r["text"], anchors)
            cands.append({
                "kind": r["kind"], "ref": r["ref"], "text": snip, "source_id": r["source_id"],
                "base": base, "norm": _WS_RE.sub(" ", snip.lower()).strip(), "stoks": set(_tokenize(snip)),
            })
        selected, sel_norms, sel_toks = [], set(), []
        src_cnt, ref_cnt, kind_cnt = {}, {}, {}
        while cands and len(selected) < k:
            best_i, best_score = -1, -1.0
            for i, c in enumerate(cands):
                if c["norm"] in sel_norms or (
                    c["stoks"] and any(len(c["stoks"] & s) / len(c["stoks"] | s) >= 0.82 for s in sel_toks if s)
                ):
                    continue
                adj = (
                    c["base"]
                    * (0.76 ** src_cnt.get(c["source_id"], 0))
                    * (0.70 ** ref_cnt.get((c["source_id"], c["ref"]), 0))
                    * (0.94 ** kind_cnt.get(c["kind"], 0))
                )
                if adj > best_score:
                    best_i, best_score = i, adj
            if best_i == -1:
                break
            p = cands.pop(best_i)
            sel_norms.add(p["norm"])
            sel_toks.append(p["stoks"])
            src_cnt[p["source_id"]] = src_cnt.get(p["source_id"], 0) + 1
            ref_cnt[(p["source_id"], p["ref"])] = ref_cnt.get((p["source_id"], p["ref"]), 0) + 1
            kind_cnt[p["kind"]] = kind_cnt.get(p["kind"], 0) + 1
            selected.append({
                "kind": p["kind"], "ref": p["ref"], "text": p["text"],
                "score": round(best_score, 4), "source_id": p["source_id"],
            })
        return selected
