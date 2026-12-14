"""面试场景预设：scenarios/*.json。"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
SCENARIO_DIR = ROOT / "scenarios"


@dataclass
class Scenario:
    name: str
    description: str = ""
    persona: str = ""
    rounds: int = 8
    role: str = ""
    interviewer_paths: list[str] = field(default_factory=list)
    candidate_paths: list[str] = field(default_factory=list)
    coach: bool = True
    path: str = ""


def _resolve_paths(base: Path, values: list[str]) -> list[str]:
    out = []
    for value in values or []:
        value = str(value).strip()
        if not value:
            continue
        path = Path(value)
        if not path.is_absolute():
            path = (base / path).resolve()
        out.append(str(path))
    return out


def _from_json(path: Path) -> Scenario:
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    base = path.parent
    return Scenario(
        name=str(data.get("name") or path.stem),
        description=str(data.get("description") or ""),
        persona=str(data.get("persona") or ""),
        rounds=max(1, min(20, int(data.get("rounds", 8) or 8))),
        role=str(data.get("role") or ""),
        interviewer_paths=_resolve_paths(base, data.get("interviewer_paths") or []),
        candidate_paths=_resolve_paths(base, data.get("candidate_paths") or []),
        coach=bool(data.get("coach", True)),
        path=str(path),
    )


def load_scenarios() -> list[Scenario]:
    if not SCENARIO_DIR.is_dir():
        return []
    scenarios = []
    for path in sorted(SCENARIO_DIR.glob("*.json")):
        try:
            scenarios.append(_from_json(path))
        except Exception:
            continue
    return scenarios


def load_scenario(ref: str) -> Scenario:
    """ref 可以是名称、文件名或不带扩展名的 stem，也可以是 JSON 路径。"""
    if not ref:
        raise KeyError("场景为空")
    candidate = Path(ref).expanduser()
    if candidate.is_file():
        return _from_json(candidate)

    scenarios = load_scenarios()
    low = ref.strip().lower()
    for item in scenarios:
        names = {
            item.name.lower(),
            Path(item.path).stem.lower(),
            Path(item.path).name.lower(),
        }
        if low in names:
            return item
    raise KeyError(f"找不到场景：{ref}")


def scenario_lines() -> list[str]:
    items = load_scenarios()
    if not items:
        return ["scenarios/ 下还没有预设"]
    lines = []
    for i, item in enumerate(items, 1):
        role = {"candidate": "我当候选人", "interviewer": "我当面试官", "auto": "双 Agent 自动"}.get(
            item.role, "未指定"
        )
        lines.append(f"{i}. {item.name}（{role}，{item.rounds} 轮）")
        if item.description:
            lines.append(f"   {item.description}")
    return lines
