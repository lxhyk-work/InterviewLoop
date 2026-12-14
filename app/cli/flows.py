"""三种 CLI 交互流程：我当候选人 / 我当面试官 / 双 Agent 自动对练。"""
from __future__ import annotations

import time
from pathlib import Path

from app.llm import prompts
from app.llm.client import LLMClient

from .materials import Materials, summary_lines
from .session import CliSession
from .ui import UI

HELP = "/end 结束并复盘 · /skip 跳过 · /hint 参考回答 · /multi 多行 · /files 上下文 · /quit 退出"


def _interviewer_question(
    llm: LLMClient,
    ui: UI,
    mat: Materials,
    turns: list[dict],
    round_no: int,
    max_rounds: int,
    persona: str = "",
) -> str:
    messages = prompts.duel_interviewer_messages(
        mat.resume, mat.bg, mat.jd, turns, round_no, max_rounds, persona=persona
    )
    return ui.stream("面试官", llm.stream(messages, max_tokens=220, temperature=0.7)).strip()


def _evidence(mat: Materials, ui: UI, question: str, turns: list[dict]) -> str:
    if mat.library is None:
        return mat.materials
    refs = mat.library.search(question, project=mat.project, history=turns[-8:], k=4)
    snippets = []
    for item in refs:
        source = f"{item['source']}:{item['line']} {item['section']}"
        mat.references[source] = item["text"]
        snippets.append(f"【{source}】\n{item['text']}")
        ui.info("依据 · " + source)
    if not refs:
        ui.info("知识库未命中，不使用其他项目的答案填补。")
    return "\n\n".join(snippets)


def _candidate_answer(
    llm: LLMClient,
    ui: UI,
    mat: Materials,
    turns: list[dict],
    question: str,
    label: str = "候选人",
) -> str:
    messages = prompts.duel_candidate_messages(_evidence(mat, ui, question, turns), turns, question, resume=mat.resume)
    return ui.stream(label, llm.stream(messages, max_tokens=380, temperature=0.7)).strip()


def _hint(llm: LLMClient, ui: UI, mat: Materials, turns: list[dict], question: str) -> str:
    if mat.candidate_ready():
        return _candidate_answer(llm, ui, mat, turns, question, label="参考")
    else:
        messages = prompts.live_answer_messages(question, mat.resume, [], turns, max_chars=240)
    return ui.stream("参考", llm.stream(messages, max_tokens=340, temperature=0.6)).strip()


def _coach(llm: LLMClient, ui: UI, mat: Materials, turns: list[dict]) -> str:
    if mat.library is not None and not mat.references:
        for i, turn in enumerate(turns):
            if turn["role"] == "interviewer":
                _evidence(mat, ui, turn["text"], turns[:i])
    evidence = "\n\n".join(f"【{source}】\n{text}" for source, text in mat.references.items())
    messages = prompts.duel_review_messages(mat.resume, evidence or mat.materials, turns)
    return ui.stream("教练", llm.stream(messages, max_tokens=1400, temperature=0.5)).strip()


def _finish(
    llm: LLMClient,
    ui: UI,
    mat: Materials,
    turns: list[dict],
    session: CliSession,
    coach: bool,
) -> CliSession:
    if coach and turns:
        ui.info("正在生成教练复盘…")
        try:
            report = _coach(llm, ui, mat, turns)
            if report:
                session.save_report(report)
        except Exception as exc:
            ui.error(f"复盘生成失败：{exc}")
    session.close()
    ui.success(f"记录已保存：{session.dir}")
    if session.report_path.exists():
        ui.info(f"复盘文件：{session.report_path}")
    return session


def _read_user_answer(
    ui: UI,
    llm: LLMClient,
    mat: Materials,
    turns: list[dict],
    question: str,
) -> tuple[str, str]:
    while True:
        raw = ui.ask("你的回答（/hint /skip /end /multi）")
        text = raw.strip()
        if not text:
            continue
        if text == "/end":
            return "end", ""
        if text == "/quit":
            return "quit", ""
        if text == "/skip":
            return "skip", ""
        if text == "/multi":
            return "answer", ui.ask_multiline("回答")
        if text == "/hint":
            _hint(llm, ui, mat, turns, question)
            ui.info("以上仅供参考，不要照读；请用自己的话回答。")
            continue
        if text == "/files":
            ui.panel("当前上下文", "\n".join(summary_lines(mat)))
            continue
        if text.startswith("/"):
            ui.info(HELP)
            continue
        return "answer", raw


def run_user_candidate(
    llm: LLMClient,
    ui: UI,
    mat: Materials,
    persona: str = "",
    max_rounds: int = 8,
    coach: bool = True,
    scenario: str = "",
    session_root: Path | None = None,
) -> CliSession:
    if not mat.interviewer_ready():
        raise ValueError("我当候选人时，面试官侧至少需要简历或背景（--interviewer-dir / --interviewer-file）")

    session = CliSession("candidate", "candidate", scenario, root=session_root)
    turns: list[dict] = []
    ui.rule("我当候选人")
    ui.info("面试官只读简历/BG/JD，看不到候选人材料。输入 /end 结束并复盘。")

    stop_report = False
    try:
        for round_no in range(1, max_rounds + 1):
            question = _interviewer_question(
                llm, ui, mat, turns, round_no, max_rounds, persona
            )
            if not question or "[END]" in question.upper():
                break
            turns.append({"role": "interviewer", "text": question, "round": round_no})
            session.add_turn(round_no, "interviewer", question, "ai")

            action, answer = _read_user_answer(ui, llm, mat, turns, question)
            if action == "end":
                break
            if action == "quit":
                stop_report = True
                break
            if action == "skip" or not answer.strip():
                ui.info("已跳过这一题。")
                continue
            turns.append(session.add_turn(round_no, "candidate", answer, "user"))
    except KeyboardInterrupt:
        ui.info("已中断，保存当前记录。")

    return _finish(llm, ui, mat, turns, session, coach=coach and not stop_report)


def run_user_interviewer(
    llm: LLMClient,
    ui: UI,
    mat: Materials,
    max_rounds: int = 8,
    coach: bool = True,
    scenario: str = "",
    session_root: Path | None = None,
) -> CliSession:
    if not mat.candidate_ready():
        raise ValueError("我当面试官时，候选人侧需要项目材料（--candidate-dir / --candidate-file）")

    session = CliSession("interviewer", "interviewer", scenario, root=session_root)
    turns: list[dict] = []
    ui.rule("我当面试官")
    ui.info("候选人只读项目材料，看不到简历。直接输入问题；输入 /end 结束并复盘。")

    intro_question = "请先用一分钟介绍一下你在这份材料里做过的项目。"
    intro = _candidate_answer(llm, ui, mat, turns, intro_question)
    if intro:
        turns.append({"role": "candidate", "text": intro, "round": 0})
        session.add_turn(0, "candidate", intro, "ai")

    stop_report = False
    try:
        for round_no in range(1, max_rounds + 1):
            raw = ui.ask("你的问题（/end /multi /files）")
            cmd = raw.strip()
            if not cmd:
                continue
            if cmd == "/end":
                break
            if cmd == "/quit":
                stop_report = True
                break
            if cmd == "/files":
                ui.panel("当前上下文", "\n".join(summary_lines(mat)))
                continue
            if cmd == "/multi":
                question = ui.ask_multiline("问题").strip()
            elif cmd.startswith("/"):
                ui.info("可用命令：/end /multi /files /quit")
                continue
            else:
                question = raw.strip()
            if not question:
                continue

            turns.append({"role": "interviewer", "text": question, "round": round_no})
            session.add_turn(round_no, "interviewer", question, "user")
            answer = _candidate_answer(llm, ui, mat, turns, question)
            if answer:
                turns.append({"role": "candidate", "text": answer, "round": round_no})
                session.add_turn(round_no, "candidate", answer, "ai")
    except KeyboardInterrupt:
        ui.info("已中断，保存当前记录。")

    return _finish(llm, ui, mat, turns, session, coach=coach and not stop_report)


def run_auto(
    llm: LLMClient,
    ui: UI,
    mat: Materials,
    persona: str = "",
    max_rounds: int = 8,
    coach: bool = True,
    delay: float = 0.0,
    scenario: str = "",
    session_root: Path | None = None,
) -> CliSession:
    if not mat.interviewer_ready() or not mat.candidate_ready():
        raise ValueError("自动对练需要面试官侧（简历/BG）和候选人侧（项目材料）都就绪")

    session = CliSession("auto", "", scenario, root=session_root)
    turns: list[dict] = []
    ui.rule("双 Agent 自动对练")
    ui.info("两个 Agent 使用隔离上下文；按 Ctrl+C 可中断并生成复盘。")

    try:
        for round_no in range(1, max_rounds + 1):
            question = _interviewer_question(
                llm, ui, mat, turns, round_no, max_rounds, persona
            )
            if not question or "[END]" in question.upper():
                break
            turns.append({"role": "interviewer", "text": question, "round": round_no})
            session.add_turn(round_no, "interviewer", question, "ai")

            answer = _candidate_answer(llm, ui, mat, turns, question)
            if answer:
                turns.append({"role": "candidate", "text": answer, "round": round_no})
                session.add_turn(round_no, "candidate", answer, "ai")
            if delay > 0:
                time.sleep(delay)
    except KeyboardInterrupt:
        ui.info("已中断，保存当前记录。")

    return _finish(llm, ui, mat, turns, session, coach=coach)
