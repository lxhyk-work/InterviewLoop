"""CLI 入口：python -m app.cli

三种模式：
  1. 我当候选人：AI 面试官按简历/BG 提问，我作答，最后复盘
  2. 我当面试官：我提问，AI 候选人只按项目材料回答
  3. 双 Agent 自动对练：两个 AI 自动问答，我旁观
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from app.config import DATA_DIR, load_config
from app.llm.client import LLMClient

from .flows import run_auto, run_user_candidate, run_user_interviewer
from .materials import SUPPORTED, Materials, build_materials, expand_paths, summary_lines
from .scenario import Scenario, load_scenario, load_scenarios, scenario_lines
from .ui import UI

ROLE_LABEL = {
    "candidate": "我当候选人",
    "interviewer": "我当面试官",
    "auto": "双 Agent 自动对练",
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.cli",
        description="面试助手 CLI：双 Agent 隔离上下文 + 我当候选人/面试官",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  python -m app.cli
  python -m app.cli --role candidate --interviewer-dir data/cli/interviewer
  python -m app.cli --scenario backend_intern
  python -m app.cli --role interviewer --candidate-dir data/cli/candidate
  python -m app.cli --role auto --interviewer-dir data/cli/interviewer --candidate-dir data/cli/candidate
""",
    )
    parser.add_argument("--role", choices=["candidate", "interviewer", "auto"], help="你扮演的角色")
    parser.add_argument("--scenario", help="场景名称或 scenarios/*.json 路径")
    parser.add_argument("--list-scenarios", action="store_true", help="列出可用场景")
    parser.add_argument("--library", choices=["embodied", "posttraining"], help="使用正式简历与共享项目库，按题检索")
    parser.add_argument("--project", choices=["backend", "trainlab", "embodied"], help="限制共享知识库项目")
    parser.add_argument("--interviewer-dir", action="append", default=[], help="面试官侧材料目录，可重复")
    parser.add_argument("--interviewer-file", action="append", default=[], help="面试官侧文件，可重复")
    parser.add_argument("--candidate-dir", action="append", default=[], help="候选人侧材料目录，可重复")
    parser.add_argument("--candidate-file", action="append", default=[], help="候选人侧文件，可重复")
    parser.add_argument("--rounds", type=int, help="对话轮数，默认取场景或 8")
    parser.add_argument("--delay", type=float, default=0.5, help="自动对练每轮间隔秒数")
    parser.add_argument("--no-coach", action="store_true", help="结束后不生成复盘")
    parser.add_argument("--no-color", action="store_true", help="关闭颜色")
    parser.add_argument("--model", help="覆盖 config.json 里的模型名")
    parser.add_argument("--base-url", help="覆盖 config.json 里的 Base URL")
    parser.add_argument("--api-key", help="覆盖 config.json 里的 API Key（仅本次运行）")
    return parser


def _ensure_default_dirs() -> tuple[Path, Path]:
    base = DATA_DIR / "cli"
    interviewer = base / "interviewer"
    candidate = base / "candidate"
    interviewer.mkdir(parents=True, exist_ok=True)
    candidate.mkdir(parents=True, exist_ok=True)
    readme = base / "README.txt"
    if not readme.exists():
        readme.write_text(
            "interviewer/：放简历、补充背景、岗位 JD（面试官侧可见）\n"
            "candidate/：放项目材料（候选人侧可见，简历不会给候选人）\n"
            "支持 PDF / DOCX / MD / TXT；文件名含 jd/岗位 的当作 JD，含 bg/背景/备注 的当作补充背景。\n",
            encoding="utf-8",
        )
    return interviewer, candidate


def _split_paths(raw: str) -> list[str]:
    raw = raw.strip()
    if not raw:
        return []
    parts = raw.replace("\n", ";").split(";")
    return [p.strip().strip('"') for p in parts if p.strip()]


def _choose_role(ui: UI, default: str = "") -> str:
    ui.panel(
        "选择你的角色",
        "1. 我当候选人（AI 面试官按简历提问，我作答）\n"
        "2. 我当面试官（我提问，AI 候选人按项目材料回答）\n"
        "3. 双 Agent 自动对练（我旁观）\n"
        "0. 退出",
    )
    default_index = {"candidate": "1", "interviewer": "2", "auto": "3"}.get(default, "")
    prompt = f"选择 [1-3]{'，默认 ' + default_index if default_index else ''}"
    while True:
        raw = ui.ask(prompt).strip() or default_index
        if raw in ("0", "q", "quit"):
            return ""
        if raw in ("1", "candidate"):
            return "candidate"
        if raw in ("2", "interviewer"):
            return "interviewer"
        if raw in ("3", "auto"):
            return "auto"
        ui.info("请输入 1、2、3 或 0。")


def _choose_scenario(ui: UI) -> Scenario | None:
    scenarios = load_scenarios()
    if not scenarios:
        return None
    lines = ["0. 不使用预设"] + [
        f"{i}. {s.name}（{ROLE_LABEL.get(s.role, '未指定角色')}，{s.rounds} 轮）"
        + (f"\n   {s.description}" if s.description else "")
        for i, s in enumerate(scenarios, 1)
    ]
    ui.panel("面试场景", "\n".join(lines))
    raw = ui.ask("选择场景 [0]").strip() or "0"
    if raw in ("0", ""):
        return None
    try:
        index = int(raw)
        if 1 <= index <= len(scenarios):
            return scenarios[index - 1]
    except ValueError:
        pass
    ui.info("场景编号无效，使用自定义材料。")
    return None


def _ask_paths(ui: UI, label: str, default: Path) -> list[str]:
    files, _ = expand_paths([str(default)])
    if files:
        ui.info(f"{label}目录：{default}（{len(files)} 个文件）")
    else:
        ui.info(f"{label}目录为空：{default}")
    raw = ui.ask(f"{label}目录或文件（多个用 ; 分隔，回车用默认）").strip()
    return _split_paths(raw) or [str(default)]


def _ask_rounds(ui: UI, default: int) -> int:
    raw = ui.ask(f"轮数 [{default}]").strip()
    if not raw:
        return default
    try:
        return max(1, min(20, int(raw)))
    except ValueError:
        ui.info(f"无效轮数，使用 {default}")
        return default


def _ask_yes(ui: UI, prompt: str, default: bool = True) -> bool:
    raw = ui.ask(prompt).strip().lower()
    if not raw:
        return default
    return raw in ("y", "yes", "是", "1")


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    ui = UI(color=not args.no_color)
    interactive = sys.stdin.isatty() and not args.role

    if args.list_scenarios:
        ui.panel("可用场景", "\n".join(scenario_lines()))
        return 0

    scenario: Scenario | None = None
    if args.scenario:
        try:
            scenario = load_scenario(args.scenario)
        except Exception as exc:
            ui.error(str(exc))
            return 1

    if args.project and not args.library:
        ui.error("--project 需要同时指定 --library")
        return 1
    if interactive:
        ui.panel(
            "面试助手 CLI",
            "双 Agent 上下文隔离：面试官只看简历/BG/JD，候选人只看项目材料。",
        )
        role = _choose_role(ui, scenario.role if scenario else "")
        if not role:
            ui.info("已退出。")
            return 0
        chosen = _choose_scenario(ui)
        if chosen:
            scenario = chosen
    else:
        role = args.role or (scenario.role if scenario else "")
        if not role:
            ui.error("非交互模式必须指定 --role candidate|interviewer|auto")
            return 1

    interviewer_default, candidate_default = _ensure_default_dirs()

    interviewer_paths = list(args.interviewer_dir) + list(args.interviewer_file)
    candidate_paths = list(args.candidate_dir) + list(args.candidate_file)
    if scenario and not interviewer_paths:
        interviewer_paths = list(scenario.interviewer_paths)
    if scenario and not candidate_paths:
        candidate_paths = list(scenario.candidate_paths)

    if args.library and (interviewer_paths or candidate_paths):
        ui.error("--library 不能与旧版文件或目录混用，请选择一种资料来源")
        return 1
    if interactive and not args.library:
        if not interviewer_paths:
            interviewer_paths = _ask_paths(ui, "面试官侧（简历/BG/JD）", interviewer_default)
        if not candidate_paths:
            candidate_paths = _ask_paths(ui, "候选人侧（项目材料）", candidate_default)

    if not interviewer_paths:
        interviewer_paths = [str(interviewer_default)]
    if not candidate_paths:
        candidate_paths = [str(candidate_default)]

    default_rounds = args.rounds or (scenario.rounds if scenario else 8)
    rounds = _ask_rounds(ui, default_rounds) if (interactive and not args.rounds) else default_rounds
    coach_default = scenario.coach if scenario else True
    if args.no_coach:
        coach = False
    elif interactive:
        coach = _ask_yes(ui, "结束后生成教练复盘？[Y/n]", coach_default)
    else:
        coach = coach_default

    cfg = load_config()
    if args.base_url:
        cfg.setdefault("api", {})["base_url"] = args.base_url
    if args.api_key:
        cfg.setdefault("api", {})["api_key"] = args.api_key
    if args.model:
        cfg.setdefault("api", {})["model"] = args.model

    if args.library:
        from app.kb.shared import get_library

        library = get_library()
        resume = library.resume(args.library)
        if not resume:
            ui.error("指定的正式简历不可用，请检查 data/resumes 中的 main.tex")
            return 1
        mat = Materials(resume=resume, library=library, project=args.project or "",
                        interviewer_files=[args.library + "/main.tex"])
    else:
        mat = build_materials(interviewer_paths, candidate_paths)
    for err in mat.errors:
        ui.info(f"跳过：{err}")

    if role in ("candidate", "auto") and not mat.interviewer_ready():
        ui.error("面试官侧没有可用材料。把简历/BG/JD 放进 data/cli/interviewer/，或用 --interviewer-dir 指定。")
        return 1
    if role in ("interviewer", "auto") and not mat.candidate_ready():
        ui.error("候选人侧没有可用材料。把项目文档放进 data/cli/candidate/，或用 --candidate-dir 指定。")
        return 1

    api = cfg.get("api", {})
    ui.panel(
        "本次对练",
        "\n".join(
            [
                f"角色：{ROLE_LABEL.get(role, role)}",
                f"场景：{scenario.name if scenario else '自定义'}",
                f"轮数：{rounds}",
                f"模型：{api.get('model')} @ {api.get('base_url')}",
                *summary_lines(mat),
            ]
        ),
    )

    llm = LLMClient(cfg)
    try:
        if role == "candidate":
            session = run_user_candidate(
                llm,
                ui,
                mat,
                persona=scenario.persona if scenario else "",
                max_rounds=rounds,
                coach=coach,
                scenario=scenario.name if scenario else "",
            )
        elif role == "interviewer":
            session = run_user_interviewer(
                llm,
                ui,
                mat,
                max_rounds=rounds,
                coach=coach,
                scenario=scenario.name if scenario else "",
            )
        else:
            session = run_auto(
                llm,
                ui,
                mat,
                persona=scenario.persona if scenario else "",
                max_rounds=rounds,
                coach=coach,
                delay=max(0.0, args.delay),
                scenario=scenario.name if scenario else "",
            )
    except KeyboardInterrupt:
        ui.info("已中断。")
        return 130
    except Exception as exc:
        ui.error(str(exc))
        return 1

    ui.info(f"会话目录：{session.dir}")
    usage = llm.usage()
    if usage["reported_requests"]:
        ui.info(f"已回报 {usage['reported_requests']} 次请求 · 输入 {usage['prompt_tokens']} / 输出 {usage['completion_tokens']} tokens")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
