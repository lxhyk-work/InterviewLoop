"""Read-only reconstruction of past interview questions and answers."""


def restore_sources(records: list[dict], evidence: list[dict], kind: str) -> None:
    """Restore a snapshot only if both sides have exactly one match."""
    if kind not in ("live", "duel") or not isinstance(records, list) or not isinstance(evidence, list):
        return

    def key_of(item: object) -> tuple | None:
        if not isinstance(item, dict) or (kind == "duel" and item.get("role") != "candidate"):
            return None
        if "evidence_id" in item:
            eid = item["evidence_id"]
            return ("id", eid) if isinstance(eid, str) and eid.strip() else None
        ts = item.get("ts")
        if not isinstance(ts, str) or not ts.strip():
            return None
        if kind == "live":
            q = item.get("question")
            return ("live", ts, q) if isinstance(q, str) and q.strip() else None
        rnd = item.get("round")
        return ("duel", ts, rnd) if isinstance(rnd, int) and not isinstance(rnd, bool) else None

    ev_map: dict[tuple, dict | None] = {}
    for ev in evidence:
        if isinstance(ev, dict) and ev.get("kind") == kind:
            k = key_of(ev)
            if k is not None:
                ev_map[k] = None if k in ev_map else ev

    rec_map: dict[tuple, dict | None] = {}
    for rec in records:
        k = key_of(rec)
        if k is not None:
            rec_map[k] = None if k in rec_map else rec

    for k, rec in rec_map.items():
        ev = None if rec is None or rec.get("sources") else ev_map.get(k)
        srcs = ev.get("sources") if ev is not None else None
        if isinstance(srcs, list) and srcs and all(isinstance(s, dict) for s in srcs):
            rec["sources"] = [dict(s) for s in srcs]


def _turn(kind: str, number: int | None, question: str, item: dict) -> dict:
    actor = "ai" if kind == "live" else item.get("actor")
    if actor == "user" and item.get("assisted") is True:
        actor = "assisted"
    sources = item.get("sources")
    return {
        "kind": kind,
        "round": number,
        "question": question,
        "answer": item.get("text" if kind == "duel" else "answer") or "",
        "answer_by": actor if actor in ("user", "assisted", "ai") else "unknown",
        "sources": [s for s in sources if isinstance(s, dict)] if isinstance(sources, list) else [],
        "ts": item.get("ts", ""),
        "score": item.get("score"),
        "verdict": item.get("verdict"),
    }


def attach_review(data: dict, evidence: list[dict]) -> dict:
    """Rebuild a session solely from its stored turns and evidence snapshots."""
    turns = []
    for field, kind in (("qa", "live"), ("mock", "mock")):
        rows = data.get(field, [])
        if kind == "live":
            restore_sources(rows, evidence, kind)
        for index, row in enumerate(rows, 1):
            turns.append(_turn(kind, index, row.get("question", ""), row))

    duel = data.get("duel", [])
    restore_sources(duel, evidence, "duel")
    pending = None
    for row in duel:
        number = row.get("round")
        if type(number) is not int or number < 0:
            number = None
        if row.get("role") == "interviewer":
            pending = _turn("duel", number, row.get("text", ""), {})
            pending["ts"] = row.get("ts", "")
            turns.append(pending)
        elif row.get("role") == "candidate":
            if pending and number is not None and pending["round"] == number:
                turns[-1] = _turn("duel", number, pending["question"], row)
            else:
                turns.append(_turn("duel", number, "", row))
            pending = None
        else:
            pending = None
    data["review_turns"] = turns
    return data
