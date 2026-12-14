"""核心编排：采集 -> VAD -> ASR -> 问题识别 -> 流式作答 / 模拟面试。"""
from __future__ import annotations

import difflib
import json
import logging
import queue
import random
import re
import threading
import time
from collections import deque
from pathlib import Path

from app.asr.worker import ASRWorker
from app.audio.capture import CaptureChannel, list_devices, resolve_microphone
from app.audio.recorder import WavRecorder
from app.audio.vad import EnergyVAD
from app.config import CLI_DIR, SESSIONS_DIR
from app.core.session import Session, list_sessions, load_session, recent_interviewer_questions
from app.core import coverage_plan, dialog
from app.core.batch import DuelBatch
from app.llm import prompts
from app.llm.client import LLMClient, LLMError

log = logging.getLogger(__name__)

DUEL_FALLBACK_QUESTION = "简历里还有哪个项目或经历没有展开？请挑一个讲讲你具体负责的部分。"

FILLERS = {"嗯", "啊", "哦", "噢", "好的", "好", "行", "谢谢", "ok", "okay", "明白", "对的", "是的", "嗯嗯", "对"}
PROMPT_WORDS = (
    "介绍", "说说", "讲讲", "谈谈", "聊聊", "描述", "举例", "为什么", "怎么", "如何", "哪些",
    "什么", "是否", "能不能", "可不可以", "会不会", "你负责", "你如何", "你会", "你做过",
    "项目", "经历", "难点", "挑战", "优化", "实现", "区别", "了解", "看法", "考虑", "设计",
    "排查", "定位", "方案", "思路", "选型", "性能", "追问", "细节", "负责哪", "你怎么",
    "多少", "多久", "几年",
)
STATEMENT_WORDS = (
    "我们公司", "我们团队", "这个岗位", "这个职位", "薪资", "待遇", "入职", "福利",
    "加班", "流程", "接下来我", "我先介绍", "我先说", "我先讲", "我先简单", "我先大概",
    "简历我看过", "我这边", "公司主要",
)
SUPPLEMENT_RE = re.compile(r"【待补充(?:：|:)?([^】]*)】")
_NORM_RE = re.compile(r"[^0-9a-zA-Z\u4e00-\u9fff]+")


def _norm(text: str) -> str:
    return _NORM_RE.sub("", (text or "").lower())


class ChannelPipeline(threading.Thread):
    """消费某通道的 16k 音频帧：写 WAV、跑 VAD、提交 ASR。"""

    def __init__(self, channel, frames: queue.Queue, recorder: WavRecorder, vad: EnergyVAD, asr: ASRWorker):
        super().__init__(name=f"pipeline-{channel}", daemon=True)
        self.channel = channel
        self.frames = frames
        self.recorder = recorder
        self.vad = vad
        self.asr = asr
        self._stop_evt = threading.Event()

    def stop(self) -> None:
        self._stop_evt.set()

    def run(self) -> None:
        priority = 0 if self.channel == "loopback" else 2
        while not self._stop_evt.is_set() or not self.frames.empty():
            try:
                frame = self.frames.get(timeout=0.2)
            except queue.Empty:
                if self._stop_evt.is_set():
                    break
                continue
            try:
                self.recorder.write(frame)
            except Exception:
                log.exception("写 WAV 失败")
            utt = self.vad.push(frame)
            if utt is not None:
                self.asr.submit(self.channel, utt, priority=priority)
        utt = self.vad.flush()
        if utt is not None:
            self.asr.submit(self.channel, utt, priority=priority)


class AnswerRunner(threading.Thread):
    """串行生成答案；新问题会取消上一题未完成的流。"""

    def __init__(self, engine: "Engine") -> None:
        super().__init__(name="answer-runner", daemon=True)
        self.engine = engine
        self._cv = threading.Condition()
        self._job: str | None = None
        self._cancel = threading.Event()
        self._stop_evt = threading.Event()

    def submit(self, question: str) -> None:
        with self._cv:
            self._cancel.set()  # 取消上一题
            self._cancel = threading.Event()
            self._job = question
            self._cv.notify()

    def stop(self) -> None:
        with self._cv:
            self._stop_evt.set()
            self._cancel.set()
            self._job = None
            self._cv.notify()

    def run(self) -> None:
        while not self._stop_evt.is_set():
            with self._cv:
                while self._job is None and not self._stop_evt.is_set():
                    self._cv.wait(0.5)
                job = self._job
                cancel = self._cancel
                self._job = None
            if job is None or self._stop_evt.is_set():
                continue
            try:
                self.engine.generate_answer(job, cancel)
            except Exception:
                log.exception("生成答案失败")


class DuelRunner(threading.Thread):
    """双人模拟：面试官只读简历/BG，候选人只读项目材料，上下文严格隔离。"""

    def __init__(self, engine: "Engine", settings: dict, session: Session, resume: str, materials: str) -> None:
        super().__init__(name="duel-runner", daemon=True)
        self.engine = engine
        self.settings = settings or {}
        self.session = session
        self.resume = resume
        self.materials = materials
        self.jd = str(self.settings.get("jd", "") or "")
        self.bg = str(self.settings.get("bg", "") or "")
        self.persona = str(self.settings.get("persona", "") or "")
        self.strictness = max(1, min(3, int(self.settings.get("strictness", 2) or 2)))
        self.preset_questions = [str(x) for x in (self.settings.get("preset_questions") or [])][:30]
        self.avoid_questions = [str(x) for x in (self.settings.get("avoid_questions") or [])][:30]
        self.focus_hint = str(self.settings.get("focus_hint", "") or "")
        self.max_rounds = max(1, min(20, int(self.settings.get("rounds", 10) or 10)))
        self.min_rounds = max(1, min(self.max_rounds, int(self.settings.get("min_rounds", 0) or max(3, self.max_rounds - 2))))
        self.delay = max(0.0, min(5.0, float(self.settings.get("delay", 1.0) or 0)))
        self.coach_enabled = bool(self.settings.get("coach", True))
        self.stop_evt = threading.Event()
        self.error = ""
        self.batch = None
        self.round = 0
        self.phase = "interviewer"
        self.turns: list[dict] = []
        self.report = ""

    def stop(self) -> None:
        self.stop_evt.set()

    def run(self) -> None:
        engine = self.engine
        try:
            engine._publish_duel("双人模拟开始")
            for round_no in range(1, self.max_rounds + 1):
                if self.batch and not self.batch.checkpoint():
                    break
                if self.stop_evt.is_set():
                    break
                self.round = round_no
                self.phase = "interviewer"
                engine._publish_duel()
                route = self._coverage(round_no)
                question = route["question"] or self._stream(
                    "interviewer",
                    prompts.duel_interviewer_messages(
                        self.resume, self.bg, self.jd, self.turns, round_no, self.max_rounds,
                        persona=self.persona,
                        strictness=self.strictness,
                        preset_questions=self.preset_questions,
                        avoid_questions=self.avoid_questions,
                        focus_hint=self.focus_hint,
                        min_rounds=self.min_rounds,
                        coverage_hint=route["hint"],
                    ),
                    max_tokens=200,
                ).strip()
                if self.stop_evt.is_set():
                    break
                is_end = not question or "[END]" in question.upper() or "【END】" in question
                if is_end:
                    if round_no < self.min_rounds:
                        question = DUEL_FALLBACK_QUESTION
                    else:
                        break
                self._add_turn("interviewer", question)
                self._sleep(self.delay)
                if self.stop_evt.is_set():
                    break

                self.phase = "candidate"
                engine._publish_duel()
                refs = engine._retrieve_evidence(
                    question,
                    history=self.turns[-9:-1],
                    k=4,
                    uploaded_documents=engine.duel_upload_docs,
                )
                answer = self._stream(
                    "candidate",
                    prompts.duel_candidate_messages(
                        self.materials, self.turns, question, resume=self.resume, refs=refs
                    ),
                    max_tokens=380,
                ).strip()
                if answer and not self.stop_evt.is_set():
                    self._add_turn("candidate", answer, refs)
                self._sleep(self.delay)

            self.phase = "done"
            engine._publish_duel("双人模拟结束")
            if self.coach_enabled and self.turns and not self.stop_evt.is_set():
                self.generate_report()
            if self.settings.get("auto_discuss") and not self.stop_evt.is_set():
                from app.core.explore import explore_after
                if not self.batch or self.batch.checkpoint():
                    explore_after(self)
                self.phase = "done"
        except Exception as exc:
            self.error = str(exc) or type(exc).__name__
            log.exception("双人模拟失败")
            engine._publish_duel_error(str(exc))
        finally:
            try:
                self.session.close()
            except Exception:
                pass
            engine._duel_finished(self)

    def _coverage(self, round_no: int) -> dict:
        if not self.settings.get("trainlab_only"):
            return {"hint": "", "question": ""}
        focus = self.settings.get("batch_focus") or "技术深挖"
        return coverage_plan.plan(self.resume, self.turns, focus, round_no, self.avoid_questions)

    def _stream(self, role: str, messages: list[dict], max_tokens: int) -> str:
        self.engine.bus.publish(
            {"type": "duel_turn_start", "role": role, "round": self.round}
        )
        chunks: list[str] = []
        for delta in self.engine.llm.stream(
            messages, max_tokens=max_tokens, temperature=0.7, cancel=self.stop_evt
        ):
            if self.stop_evt.is_set():
                break
            chunks.append(delta)
            self.engine.bus.publish(
                {"type": "duel_delta", "role": role, "delta": delta, "round": self.round}
            )
        text = "".join(chunks)
        self.engine.bus.publish(
            {"type": "duel_turn_done", "role": role, "text": text, "round": self.round}
        )
        return text

    def _add_turn(self, role: str, text: str, sources: list[dict] | None = None) -> None:
        record = self.engine._duel_add_turn(self.session, role, text, self.round, sources=sources)
        self.turns.append(record)

    def _sleep(self, seconds: float) -> None:
        if seconds <= 0:
            return
        deadline = time.time() + seconds
        while time.time() < deadline and not self.stop_evt.is_set():
            time.sleep(min(0.2, max(0.0, deadline - time.time())))

    def generate_report(self) -> None:
        if not self.turns:
            return
        self.phase = "coach"
        self.engine._publish_duel("正在生成教练复盘…")
        markdown = self.engine.llm.complete(
            prompts.duel_review_messages(self.resume, self.materials, self.turns),
            max_tokens=1400,
            temperature=0.5,
        ).strip()
        if markdown:
            self.report = markdown
            self.session.save_report(markdown)
            self.engine._duel_report(self.session, markdown)
        self.phase = "done"
        self.engine._publish_duel()


class InteractiveDuel:
    """GUI 交互式对练：我当候选人 / 我当面试官。

    与 DuelRunner 的区别：AI 每说完一轮就停下等用户输入，用户提交后再继续。
    """

    def __init__(
        self,
        engine: "Engine",
        settings: dict,
        session: Session,
        resume: str,
        materials: str,
        mode: str,
        persona: str,
        max_rounds: int,
        coach: bool,
    ) -> None:
        self.engine = engine
        self.settings = settings or {}
        self.session = session
        self.resume = resume
        self.materials = materials
        self.mode = mode
        self.persona = persona
        self.strictness = max(1, min(3, int(self.settings.get("strictness", 2) or 2)))
        self.preset_questions = [str(x) for x in (self.settings.get("preset_questions") or [])][:30]
        self.avoid_questions = [str(x) for x in (self.settings.get("avoid_questions") or [])][:30]
        self.focus_hint = str(self.settings.get("focus_hint", "") or "")
        self.max_rounds = max_rounds
        self.min_rounds = max(1, min(max_rounds, int(self.settings.get("min_rounds", 0) or max(3, max_rounds - 2))))
        self.coach_enabled = coach
        self.bg = str(self.settings.get("bg", "") or "")
        self.jd = str(self.settings.get("jd", "") or "")
        self.round = 0
        self.phase = "starting"
        self.turns: list[dict] = []
        self.active = True
        self.report = ""
        self._stop_evt = threading.Event()
        self._thread: threading.Thread | None = None
        self._finished = False
        self.discussion: list[dict] = []
        self.discussion_turn: dict = {}
        self.strict_mock = bool(self.settings.get("strict_mock"))
        self._lock = threading.RLock()

    # ---------- 状态 ----------
    def status(self) -> dict:
        with self._lock:
            return {
                "running": self.active,
                "mode": self.mode,
                "round": self.round,
                "max_rounds": self.max_rounds,
                "phase": self.phase,
                "session": self.session.id,
                "awaiting_user": self.active and self.phase in ("user", "discussion"),
                "discussion": list(self.discussion),
                "strict_mock": self.strict_mock,
            }

    # ---------- 生命周期 ----------
    def start(self) -> None:
        self.phase = "ai"
        self.engine._publish_duel("双人模拟开始")
        self._spawn(self._first)

    def stop(self) -> None:
        self._stop_evt.set()
        self.engine._publish_duel("正在停止…")
        threading.Thread(target=self._stop_and_finish, daemon=True).start()

    def submit(self, text: str, action: str = "answer") -> dict:
        text = (text or "").strip()
        with self._lock:
            if self.active and self.phase == "discussion":
                if action == "resume":
                    self.discussion = []
                    self.phase = "ai"
                    if self.round >= self.max_rounds:
                        self._spawn(self._finish)
                    else:
                        self.round += 1
                        self._spawn(self._next_ai)
                elif text and action == "answer":
                    self.phase = "discussing"
                    self._spawn(lambda: self._discuss(text))
                else:
                    raise ValueError("请输入讨论内容或返回面试")
                return self.status()
            if not self.active or self.phase != "user":
                raise ValueError("还没轮到你输入，等对方说完")
            if action not in ("answer", "discuss", "later") or (self.mode != "candidate" and action != "answer"):
                raise ValueError("本轮无法使用该操作")
            if self.strict_mock and action == "discuss":
                raise ValueError("严格模拟请在复盘时讨论")
            if not text:
                raise ValueError("内容为空")

            if self.mode == "candidate":
                interviewer = next(
                    (turn for turn in reversed(self.turns) if turn.get("role") == "interviewer"),
                    {},
                )
                question = str(interviewer.get("text", "") or "")
                history = list(self.turns[:-1])
                round_no = self.round
                final_answer = self.round >= self.max_rounds
                if action == "later":
                    self.session.discussion(round_no - 1, "later", [])
                if final_answer or action == "discuss":
                    self.phase = "ai"
                    self.engine._publish_duel()
                    self._spawn(
                        lambda: self._record_user_candidate(
                            text, question, history, round_no, finish=final_answer, discuss=action == "discuss"
                        )
                    )
                    return self.status()
                self.round += 1
                self.phase = "ai"
                self.engine._publish_duel()
                self._spawn(
                    lambda: self._record_user_candidate(
                        text, question, history, round_no, finish=False
                    )
                )
                return self.status()
            else:
                self.round += 1
                self._record("interviewer", text, self.round, "user")

            self.phase = "ai"
            self.engine._publish_duel()
            self._spawn(self._next_ai)
        return self.status()

    def _record_user_candidate(
        self,
        answer: str,
        question: str,
        history: list[dict],
        round_no: int,
        finish: bool,
        discuss: bool = False,
    ) -> None:
        refs = self.engine._retrieve_evidence(
            question,
            history=history[-8:],
            k=4,
            uploaded_documents=self.engine.duel_upload_docs,
        )
        self._record("candidate", answer, round_no, "user", refs)
        if discuss:
            self.discussion_turn = {"question": question, "answer": answer}
            self._discuss("")
        elif finish:
            self._finish()
        else:
            self._next_ai()

    def _discuss(self, text: str) -> None:
        try:
            reply = dialog.reply(self.engine.llm, self.discussion_turn, self.discussion, text)
            if self._stop_evt.is_set():
                return
            if text:
                self.discussion.append({"role": "user", "text": text})
            self.discussion.append({"role": "reviewer", "text": reply})
        except Exception as exc:
            self.engine._publish_duel_error("讨论未完成，可返回面试或再次提问。" + str(exc))
        if not self._stop_evt.is_set():
            self.session.discussion(self.round - 1, "discussed", self.discussion)
            self.phase = "discussion"
            self.engine._publish_duel("技术讨论不计入面试轮次")

    # ---------- 线程 ----------
    def _spawn(self, target) -> None:
        def runner():
            try:
                target()
            except Exception as exc:
                log.exception("交互式对练失败")
                self.engine._publish_duel_error(str(exc))
                self._finish()

        self._thread = threading.Thread(target=runner, name="duel-interactive", daemon=True)
        self._thread.start()

    def _stop_and_finish(self) -> None:
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=6)
        self._finish()

    # ---------- 单轮 ----------
    def _first(self) -> None:
        if self.mode == "candidate":
            self.round = 1
            self._ask_interviewer()
        else:
            self._candidate_intro()
        if self._stop_evt.is_set():
            self._finish()
            return
        if self.phase != "done":
            self.phase = "user"
            self.engine._publish_duel()

    def _next_ai(self) -> None:
        if self.mode == "candidate":
            self._ask_interviewer()
        else:
            self._answer_candidate()
        if self._stop_evt.is_set():
            self._finish()
            return
        if self.mode == "interviewer" and self.round >= self.max_rounds:
            self._finish()
            return
        if self.phase != "done":
            self.phase = "user"
            self.engine._publish_duel()

    def _ask_interviewer(self) -> None:
        route = coverage_plan.plan(
            self.resume, self.turns, "技术深挖" if self.settings.get("trainlab_only") else "",
            self.round, self.avoid_questions,
        )
        messages = prompts.duel_interviewer_messages(
            self.resume,
            self.bg,
            self.jd,
            self.turns,
            self.round,
            self.max_rounds,
            self.persona,
            strictness=self.strictness,
            preset_questions=self.preset_questions,
            avoid_questions=self.avoid_questions,
            focus_hint=self.focus_hint,
            min_rounds=self.min_rounds,
            coverage_hint=route["hint"],
        )
        text = route["question"] or self.engine._stream_duel_text(
            "interviewer", messages, self.round, self._stop_evt, 220
        ).strip()
        if self._stop_evt.is_set():
            return
        is_end = not text or "[END]" in text.upper() or "【END】" in text
        if is_end:
            if self.round < self.min_rounds:
                text = DUEL_FALLBACK_QUESTION
            else:
                self._finish()
                return
        self._record("interviewer", text, self.round, "ai")

    def _candidate_intro(self) -> None:
        question = "请先用一分钟介绍一下你在这份材料里做过的项目。"
        refs = self.engine._retrieve_evidence(
            question, history=[], k=4, uploaded_documents=self.engine.duel_upload_docs
        )
        text = self.engine._stream_duel_text(
            "candidate",
            prompts.duel_candidate_messages(
                self.materials, [], question, resume=self.resume, refs=refs
            ),
            0,
            self._stop_evt,
            380,
        ).strip()
        if self._stop_evt.is_set():
            return
        if text:
            self._record("candidate", text, 0, "ai", refs)

    def _answer_candidate(self) -> None:
        question = ""
        for turn in reversed(self.turns):
            if turn.get("role") == "interviewer":
                question = turn.get("text", "")
                break
        history = self.turns[:-1] if self.turns else []
        refs = self.engine._retrieve_evidence(
            question,
            history=history[-8:],
            k=4,
            uploaded_documents=self.engine.duel_upload_docs,
        )
        text = self.engine._stream_duel_text(
            "candidate",
            prompts.duel_candidate_messages(
                self.materials, history, question, resume=self.resume, refs=refs
            ),
            self.round,
            self._stop_evt,
            380,
        ).strip()
        if self._stop_evt.is_set():
            return
        if text:
            self._record("candidate", text, self.round, "ai", refs)

    def _record(
        self, role: str, text: str, round_no: int, actor: str, sources: list[dict] | None = None
    ) -> None:
        record = self.engine._duel_add_turn(self.session, role, text, round_no, actor, sources)
        with self._lock:
            self.turns.append(record)

    # ---------- 收尾 ----------
    def _finish(self) -> None:
        with self._lock:
            if self._finished:
                return
            self._finished = True

        try:
            if self.coach_enabled and self.turns and not self._stop_evt.is_set():
                self.phase = "coach"
                self.engine._publish_duel("正在生成教练复盘…")
                try:
                    markdown = self.engine.llm.complete(
                        prompts.duel_review_messages(self.resume, self.materials, self.turns),
                        max_tokens=1400,
                        temperature=0.5,
                    ).strip()
                except Exception as exc:
                    log.warning("教练复盘失败: %s", exc)
                    markdown = ""
                if markdown:
                    self.report = markdown
                    self.session.save_report(markdown)
                    self.engine._duel_report(self.session, markdown)
        finally:
            self.phase = "done"
            try:
                self.session.close()
            except Exception:
                pass
            self.active = False
            self.engine._duel_finished(self)


class Engine:
    def __init__(self, cfg: dict, bus, kb, sessions_root: Path | None = None) -> None:
        self.cfg = cfg
        self.bus = bus
        self.kb = kb
        # The application entry point attaches the shared Library after construction.
        # Keeping it optional preserves legacy tests and older embedders.
        self.library = None
        self.sessions_root = Path(sessions_root) if sessions_root else SESSIONS_DIR
        self.llm = LLMClient(cfg)
        self.asr = ASRWorker(cfg.get("asr", {}), kb, self._on_transcript, self._on_asr_status)
        self.session: Session | None = None
        self.mock_session: Session | None = None
        self.running = False
        self.paused = False
        self.asr_state = "idle"
        self.asr_detail = ""
        self.captures: dict[str, CaptureChannel] = {}
        self.pipelines: dict[str, ChannelPipeline] = {}
        self.recorders: dict[str, WavRecorder] = {}
        self.capture_errors: dict[str, str] = {}

        self.last_transcripts: deque[dict] = deque(maxlen=80)
        self.last_answers: deque[dict] = deque(maxlen=10)
        self._recent_loopback: deque[tuple[float, str]] = deque(maxlen=10)
        self._recent_mic: deque[tuple[float, str]] = deque(maxlen=10)
        self._question_buffer: list[str] = []
        self._question_timer: threading.Timer | None = None
        self._q_lock = threading.Lock()
        self._history: deque[dict] = deque(maxlen=max(1, int(cfg.get("behavior", {}).get("context_turns", 6))))
        self._answer_runner = AnswerRunner(self)
        self._answer_runner.start()
        self._answer_seq = 0
        self._level_at: dict[str, float] = {}
        self.mock_questions: list[dict] = []
        self.duel_runner: DuelRunner | None = None
        self.interactive_duel: InteractiveDuel | None = None
        self.duel_session: Session | None = None
        self.duel_turns: list[dict] = []
        self.duel_report_text = ""
        self.duel_materials = ""
        self.duel_resume = ""
        self.duel_upload_docs: list[dict] | None = None
        self._duel_lock = threading.RLock()
        self.batch = DuelBatch(self)

    def _library_settings(self) -> dict:
        value = self.cfg.get("library", {}) if isinstance(self.cfg, dict) else {}
        return value if isinstance(value, dict) else {}

    def _selected_resume(self) -> tuple[str, str, dict]:
        """Return the selected resume, its display name, and source metadata."""
        settings = self._library_settings()
        selected = str(settings.get("resume", "uploaded") or "uploaded")
        if self.library is None or selected == "uploaded":
            try:
                text = self.kb.resume_text()
                name = self.kb.resume_name()
            except Exception:
                text, name = "", ""
            return text, name, {"type": "uploaded", "name": name}

        if selected not in {"embodied", "posttraining"}:
            return "", "", {"type": "library", "id": selected, "name": ""}
        try:
            text = self.library.resume(selected) or ""
        except Exception as exc:
            log.warning("读取正式简历失败: %s", exc)
            text = ""
        name = selected
        try:
            status = self.library.status() or {}
            name = next(
                (str(item.get("name", selected)) for item in status.get("resumes", [])
                 if str(item.get("id", "")) == selected),
                selected,
            )
        except Exception:
            pass
        return text, name, {"type": "library", "id": selected, "name": name}

    def _retrieve_evidence(
        self,
        query: str,
        history: list[dict] | None = None,
        k: int = 4,
        project: str | None = None,
        uploaded_documents: list[dict] | None = None,
    ) -> list[dict]:
        query = (query or "").strip()
        if not query:
            return []
        found: list[dict] = []
        settings = self._library_settings()
        selected_resume = str(settings.get("resume", "uploaded") or "uploaded")
        if self.library is not None and selected_resume != "uploaded":
            try:
                selected_project = str(
                    settings.get("project", "") if project is None else project
                )
                found.extend(
                    self.library.search(query, project=selected_project, history=history, k=k) or []
                )
            except Exception as exc:
                log.warning("正式知识库检索失败: %s", exc)
        # The uploaded mode is isolated from the private shared library.
        if self.library is None or selected_resume == "uploaded":
            if uploaded_documents is not None:
                found.extend(self._search_selected_documents(query, uploaded_documents, k))
            else:
                try:
                    found.extend(self.kb.search(query, k=k) or [])
                except Exception as exc:
                    log.warning("上传资料检索失败: %s", exc)

        deduped: list[dict] = []
        seen = set()
        for raw in found:
            item = dict(raw)
            text = str(item.get("text", "") or "").strip()
            if not text:
                continue
            key = (
                str(item.get("project", "")),
                str(item.get("source", "")),
                str(item.get("section", "")),
                str(item.get("line", "")),
                text,
            )
            if key in seen:
                continue
            seen.add(key)
            deduped.append(item)
        return deduped[: max(1, int(k or 4))]

    def _search_selected_documents(self, query: str, documents: list[dict], k: int) -> list[dict]:
        """Small lexical retrieval over only the files explicitly selected for this duel."""
        latin = set(re.findall(r"[a-z0-9+#._-]+", query.lower()))
        han = re.findall(r"[\u4e00-\u9fff]+", query)
        cjk = {part[i : i + 2] for part in han for i in range(max(0, len(part) - 1))}
        hits = []
        for document in documents:
            lines = str(document.get("text", "") or "").splitlines()
            source = str(document.get("name", "资料"))
            for start in range(0, len(lines), 6):
                chunk_lines = lines[start : start + 6]
                text = "\n".join(chunk_lines).strip()
                if not text:
                    continue
                lower = text.lower()
                score = sum(lower.count(term) for term in latin)
                for term in cjk:
                    score += text.count(term)
                if score <= 0:
                    continue
                section = next(
                    (line.lstrip("# ").strip() for line in chunk_lines if line.strip().startswith("#")),
                    "",
                )
                hits.append({
                    "project": "上传资料",
                    "source": source,
                    "section": section,
                    "line": start + 1,
                    "text": text[:900],
                    "score": float(score),
                })
        hits.sort(key=lambda item: item.get("score", 0), reverse=True)
        return hits[: max(1, int(k or 4))]

    def _save_evidence(self, session: Session, kind: str, record: dict, sources: list[dict]) -> None:
        if not sources:
            return
        item = {
            "kind": kind,
            "evidence_id": record.get("evidence_id", ""),
            "ts": record.get("ts", ""),
            "question": record.get("question", ""),
            "role": record.get("role", ""),
            "round": record.get("round", 0),
            "sources": sources,
        }
        path = session.dir / "evidence.jsonl"
        try:
            with session._lock:
                with path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(item, ensure_ascii=False) + "\n")
        except Exception:
            log.exception("保存检索来源失败")

    def library_status(self) -> dict:
        status = {"projects": [], "resumes": [], "chunks": 0, "mode": "unavailable", "warnings": [], "version": ""}
        if self.library is not None:
            try:
                status.update(self.library.status() or {})
            except Exception as exc:
                status["warnings"] = [f"读取共享资料库状态失败：{exc}"]
        resume, resume_name, resume_source = self._selected_resume()
        configured = self._library_settings()
        status["selection"] = {
            "resume": str(configured.get("resume", "uploaded") or "uploaded"),
            "project": str(configured.get("project", "") or ""),
            "resume_name": resume_name,
            "resume_available": bool(resume.strip()),
            "resume_source": resume_source,
        }
        try:
            status["usage"] = self.llm.usage() if hasattr(self.llm, "usage") else {}
        except Exception:
            status["usage"] = {}
        return status

    def library_preview(self, query: str, project: str = "", k: int = 4) -> dict:
        refs = self._retrieve_evidence(query, history=[], k=k, project=project)
        return {"sources": refs, "query": query, "status": self.library_status()}

    # ================= 状态 =================
    def status(self) -> dict:
        return {
            "running": self.running,
            "paused": self.paused,
            "session": self.session.id if self.session else None,
            "mock_session": self.mock_session.id if self.mock_session else None,
            "asr": self.asr_state,
            "asr_detail": self.asr_detail,
            "asr_model": self.cfg.get("asr", {}).get("model", ""),
            "auto_answer": bool(self.cfg.get("behavior", {}).get("auto_answer", True)),
            "channels": {ch: ch in self.pipelines for ch in ("loopback", "mic")},
            "capture_errors": dict(self.capture_errors),
        }

    def state_snapshot(self) -> dict:
        with self._duel_lock:
            duel_turns = list(self.duel_turns)
            duel_report = self.duel_report_text
        return {
            "status": self.status(),
            "recent": {
                "transcripts": list(self.last_transcripts)[-30:],
                "answers": list(self.last_answers)[-3:],
            },
            "duel": {
                "status": self.duel_status(),
                "turns": duel_turns,
                "report": duel_report,
            },
        }

    def _publish_status(self, message: str = "") -> None:
        event = {"type": "status", **self.status()}
        if message:
            event["message"] = message
        self.bus.publish(event)

    # ================= 采集 =================
    def start_capture(self) -> dict:
        if self.running:
            return self.status()
        self.capture_errors = {}
        self.session = Session(self.sessions_root, mode="live")
        self.paused = False
        self.running = True
        self._recent_loopback.clear()
        self._recent_mic.clear()
        self.last_transcripts.clear()
        self.last_answers.clear()
        self._history.clear()
        with self._q_lock:
            self._question_buffer.clear()
        if not self._answer_runner.is_alive():
            self._answer_runner = AnswerRunner(self)
            self._answer_runner.start()

        audio_cfg = self.cfg.get("audio", {})
        sample_rate = int(audio_cfg.get("sample_rate", 16000))
        block_ms = int(audio_cfg.get("block_ms", 30))
        preferred = int(audio_cfg.get("capture_rate", 48000))

        for channel, kind, device_key in (
            ("loopback", "loopback", "loopback_device"),
            ("mic", "mic", "mic_device"),
        ):
            try:
                mic = resolve_microphone(kind, audio_cfg.get(device_key, ""))
                frames: queue.Queue = queue.Queue(maxsize=500)
                cap = CaptureChannel(
                    channel,
                    mic,
                    frames,
                    sample_rate=sample_rate,
                    preferred_rate=preferred,
                    block_ms=block_ms,
                    on_level=self._on_level,
                    on_status=self._on_capture_status,
                )
                cap.open()  # 同步打开，失败立即反馈
                recorder = WavRecorder(self.session.audio_paths[channel], sample_rate)
                vad = EnergyVAD(
                    sample_rate=sample_rate,
                    block_ms=block_ms,
                    silence_ms=int(audio_cfg.get("silence_ms", 650)),
                    min_speech_ms=int(audio_cfg.get("min_speech_ms", 300)),
                    max_utterance_s=float(audio_cfg.get("max_utterance_s", 30)),
                    margin_db=float(audio_cfg.get("margin_db", 8.0)),
                    floor_db=float(audio_cfg.get("floor_db", -52.0)),
                )
                pipeline = ChannelPipeline(channel, frames, recorder, vad, self.asr)
                self.captures[channel] = cap
                self.recorders[channel] = recorder
                self.pipelines[channel] = pipeline
                cap.start()
                pipeline.start()
            except Exception as exc:
                log.warning("[%s] 启动失败: %s", channel, exc)
                self.capture_errors[channel] = str(exc)

        if not self.pipelines:
            self.running = False
            if self.session:
                self.session.close()
                self.session = None
            detail = "；".join(f"{'系统声音' if k == 'loopback' else '麦克风'}: {v}" for k, v in self.capture_errors.items())
            raise RuntimeError(f"没有可用的音频通道。{detail}")

        self.asr.start()
        if self.capture_errors:
            self._publish_status("部分通道不可用：" + "；".join(f"{k}: {v}" for k, v in self.capture_errors.items()))
            self.bus.publish(
                {
                    "type": "toast",
                    "level": "warn",
                    "message": "部分音频通道打开失败，请到设置页换设备（详情见状态栏）。",
                }
            )
        else:
            self._publish_status("已开始采集：系统声音 + 麦克风分两路转写")
        return self.status()

    def stop_capture(self) -> dict:
        if not self.running and not self.pipelines:
            return self.status()
        with self._q_lock:
            if self._question_timer:
                self._question_timer.cancel()
                self._question_timer = None
            self._question_buffer.clear()
        self._answer_runner.stop()
        for pipeline in self.pipelines.values():
            pipeline.stop()
        for cap in self.captures.values():
            cap.stop()
        for pipeline in self.pipelines.values():
            pipeline.join(timeout=3)
        for cap in self.captures.values():
            cap.join(timeout=2)
        for rec in self.recorders.values():
            rec.close()
        self.asr.stop()
        self.captures.clear()
        self.pipelines.clear()
        self.recorders.clear()
        if self.session:
            self.session.close()
            self.session = None
        self.running = False
        self.paused = False
        self.asr_state = "idle"
        self.asr_detail = ""
        self._publish_status("已停止采集，录音与记录已保存")
        return self.status()

    def shutdown(self) -> None:
        self.batch.stop()
        try:
            self.stop_capture()
        except Exception:
            pass
        try:
            runner = self.duel_runner
            if runner is not None and runner.is_alive():
                runner.stop()
        except Exception:
            pass
        self._answer_runner.stop()

    # ================= 回调 =================
    def _on_level(self, channel: str, db: float) -> None:
        now = time.monotonic()
        if now - self._level_at.get(channel, 0.0) < 0.1:
            return
        self._level_at[channel] = now
        self.bus.publish({"type": "level", "channel": channel, "db": round(db, 1)})

    def _on_capture_status(self, channel: str, message: str) -> None:
        self.bus.publish({"type": "capture_status", "channel": channel, "message": message})

    def _on_asr_status(self, state: str, detail: str) -> None:
        self.asr_state = state
        self.asr_detail = detail
        self._publish_status(detail)

    def _on_transcript(self, channel: str, text: str) -> None:
        text = text.strip()
        if not text:
            return
        norm = _norm(text)
        now = time.monotonic()

        if channel == "mic":
            if self._is_echo(norm, now):
                log.info("忽略回采片段: %s", text[:40])
                return
            for ts, prev in reversed(self._recent_mic):
                if now - ts < 5 and prev == norm:
                    return
            self._recent_mic.append((now, norm))
        else:
            self._recent_loopback.append((now, norm))

        item = self.session.add_transcript(channel, text) if self.session else {"channel": channel, "text": text, "ts": ""}
        self.last_transcripts.append({"channel": channel, "text": text, "ts": item.get("ts", "")})
        self.bus.publish({"type": "transcript", "channel": channel, "text": text, "ts": item.get("ts", "")})

        if channel == "loopback":
            self._schedule_question(text)

    def _is_echo(self, mic_norm: str, now: float) -> bool:
        if len(mic_norm) < 6:
            return False
        window = float(self.cfg.get("behavior", {}).get("echo_window_s", 3.5))
        threshold = float(self.cfg.get("behavior", {}).get("echo_similarity", 0.75))
        for ts, norm in reversed(self._recent_loopback):
            if now - ts > window:
                break
            if len(norm) < 6:
                continue
            ratio = difflib.SequenceMatcher(None, mic_norm, norm).ratio()
            if ratio >= threshold:
                return True
        return False

    # ================= 问题识别 =================
    def _schedule_question(self, text: str) -> None:
        if self.paused or not bool(self.cfg.get("behavior", {}).get("auto_answer", True)):
            return
        debounce = float(self.cfg.get("behavior", {}).get("debounce_s", 1.5))
        with self._q_lock:
            self._question_buffer.append(text)
            if len(self._question_buffer) > 6:
                self._question_buffer = self._question_buffer[-6:]
            if self._question_timer:
                self._question_timer.cancel()
            timer = threading.Timer(debounce, self._fire_question)
            timer.daemon = True
            self._question_timer = timer
            timer.start()

    def _fire_question(self) -> None:
        with self._q_lock:
            question = "".join(self._question_buffer).strip()
            self._question_buffer.clear()
            self._question_timer = None
        if not question or self.paused:
            return
        if not self._is_question(question):
            log.info("不是问题，跳过：%s", question[:40])
            return
        self._answer_runner.submit(question)

    def _is_question(self, text: str) -> bool:
        norm = _norm(text)
        if len(norm) < 4:
            return False
        if norm in {_norm(f) for f in FILLERS}:
            return False
        score = 0
        if "？" in text or "?" in text:
            score += 3
        if re.search(r"(吗|呢|吧|么|嘛)[。！!?？]*$", norm):
            score += 2
        if any(w in norm for w in PROMPT_WORDS):
            score += 2
        if len(norm) <= 45:
            score += 1
        score -= sum(1 for w in STATEMENT_WORDS if w in norm)
        return score >= int(self.cfg.get("behavior", {}).get("question_threshold", 2))

    def ask_manual(self, question: str = "") -> dict:
        q = (question or "").strip()
        if not q:
            for item in reversed(self.last_transcripts):
                if item.get("channel") == "loopback" and item.get("text"):
                    q = item["text"]
                    break
        if not q:
            self.bus.publish({"type": "toast", "level": "warn", "message": "还没有识别到问题，请先说话或在输入框里手动输入"})
            return {"ok": False, "message": "没有可用的问题"}
        if not self._answer_runner.is_alive():
            self._answer_runner = AnswerRunner(self)
            self._answer_runner.start()
        self._answer_runner.submit(q)
        return {"ok": True, "question": q}

    def set_paused(self, paused: bool) -> dict:
        self.paused = bool(paused)
        if self.paused:
            with self._q_lock:
                if self._question_timer:
                    self._question_timer.cancel()
                    self._question_timer = None
                self._question_buffer.clear()
        self._publish_status("已暂停自动作答" if self.paused else "已恢复自动作答")
        return self.status()

    def toggle_pause(self) -> None:
        self.set_paused(not self.paused)

    # ================= 作答 =================
    def generate_answer(self, question: str, cancel: threading.Event) -> None:
        with self._q_lock:
            self._answer_seq += 1
            answer_id = self._answer_seq
        self.bus.publish({"type": "answer_start", "id": answer_id, "question": question})

        behavior = self.cfg.get("behavior", {})
        history = list(self._history)
        refs = self._retrieve_evidence(question, history=history, k=4)
        resume, _, _ = self._selected_resume()

        messages = prompts.live_answer_messages(
            question,
            resume,
            refs,
            history,
            max_chars=int(behavior.get("max_answer_chars", 240)),
        )
        text = ""
        try:
            for delta in self.llm.stream(
                messages,
                max_tokens=min(480, int(self.cfg.get("api", {}).get("max_tokens", 420))),
                cancel=cancel,
            ):
                if cancel.is_set():
                    break
                text += delta
                self.bus.publish({"type": "answer_delta", "id": answer_id, "delta": delta})
        except LLMError as exc:
            self.bus.publish({"type": "answer_error", "id": answer_id, "message": str(exc)})
            return
        except Exception as exc:
            log.exception("答题失败")
            self.bus.publish({"type": "answer_error", "id": answer_id, "message": f"生成失败：{exc}"})
            return

        if cancel.is_set():
            self.bus.publish({"type": "answer_cancelled", "id": answer_id})
            return
        text = text.strip()
        if not text:
            self.bus.publish({"type": "answer_error", "id": answer_id, "message": "模型返回为空，请检查模型名与额度"})
            return

        supplements = [m.group(1).strip() for m in SUPPLEMENT_RE.finditer(text) if m.group(1).strip()]
        event = {
            "type": "answer_done",
            "id": answer_id,
            "question": question,
            "text": text,
            "supplement": supplements,
            "sources": refs,
        }
        self.bus.publish(event)
        last = {
            "question": question,
            "answer": text,
            "supplement": supplements,
            "sources": refs,
            "ts": time.strftime("%H:%M:%S"),
        }
        self.last_answers.append(last)
        self._history.append({"question": question, "answer": text})
        session = self._ensure_live_session()
        saved = session.add_qa(question, text, supplements)
        self._save_evidence(session, "live", {**saved, "question": question}, refs)

    # ================= 模拟面试 =================
    def _ensure_live_session(self) -> Session:
        if self.session is None:
            self.session = Session(self.sessions_root, mode="live")
        return self.session

    def _ensure_mock_session(self) -> Session:
        if self.mock_session is None:
            self.mock_session = Session(self.sessions_root, mode="mock")
        return self.mock_session

    def mock_prepare(self, jd: str, count: int = 0) -> dict:
        count = int(count or self.cfg.get("mock", {}).get("question_count", 10))
        count = max(5, min(15, count))
        resume, resume_name, _ = self._selected_resume()
        refs = self._retrieve_evidence(f"{jd}\n{resume[:1200]}", history=[], k=6)
        messages = prompts.question_gen_messages(resume, jd, count, refs=refs)
        raw = self.llm.complete(messages, max_tokens=1800, temperature=0.75)
        questions = _parse_json_array(raw)
        if not questions:
            questions = _fallback_questions(raw, count)
        cleaned = []
        for i, q in enumerate(questions[:count], 1):
            if isinstance(q, str):
                q = {"category": "综合", "question": q, "focus": ""}
            text = str(q.get("question", "")).strip()
            if not text:
                continue
            cleaned.append(
                {
                    "id": i,
                    "category": str(q.get("category", "综合")).strip() or "综合",
                    "question": text,
                    "focus": str(q.get("focus", "")).strip(),
                }
            )
        if not cleaned:
            raise LLMError("出题失败：模型没有返回可解析的题目，请重试或换模型")
        self.mock_questions = cleaned
        session = self._ensure_mock_session()
        self._publish_status(f"已生成 {len(cleaned)} 道模拟题")
        return {
            "session_id": session.id,
            "questions": cleaned,
            "resume_name": resume_name,
            "resume_source": self._selected_resume()[2],
            "sources": refs,
        }

    def mock_followup(self, chain: list[dict], category: str = "", jd: str = "", max_rounds: int = 3) -> dict:
        cleaned = []
        for item in (chain or [])[: max_rounds + 1]:
            question = str(item.get("question", "")).strip()
            answer = str(item.get("answer", "")).strip()
            if question:
                cleaned.append({"question": question, "answer": answer})
        if not cleaned or not cleaned[-1]["answer"]:
            raise ValueError("先回答当前问题，才能继续追问")
        asked = len(cleaned) - 1
        if asked >= max_rounds:
            raise ValueError(f"本链最多追问 {max_rounds} 轮，可以回到原题或进入下一题")

        resume, _, _ = self._selected_resume()
        latest = cleaned[-1]
        query = f"{latest['question']}\n{latest['answer']}"
        refs = self._retrieve_evidence(query, history=cleaned, k=4)
        messages = prompts.followup_messages(cleaned, resume, jd, max_rounds=max_rounds, refs=refs)
        raw = self.llm.complete(messages, max_tokens=240, temperature=0.8)
        data = _parse_json_object(raw)
        question = ""
        focus = ""
        if isinstance(data, dict):
            question = str(data.get("question", "")).strip()
            focus = str(data.get("focus", "")).strip()
        if not question:
            lines = [ln.strip(" -•*0123456789.、") for ln in raw.splitlines() if ln.strip()]
            lines = [ln for ln in lines if not ln.startswith(("{", "["))]
            question = lines[0][:80] if lines else ""
        if not question or question.startswith(("{", "[")):
            raise LLMError("追问生成失败：模型没有返回题目，请重试")

        existing = {_norm(item["question"]) for item in cleaned}
        if _norm(question) in existing:
            retry = messages + [{"role": "user", "content": "不要重复上面的问题，换一个角度追问，只输出 JSON。"}]
            raw2 = self.llm.complete(retry, max_tokens=240, temperature=0.85)
            data2 = _parse_json_object(raw2)
            if isinstance(data2, dict) and str(data2.get("question", "")).strip():
                question = str(data2["question"]).strip()
                focus = str(data2.get("focus", "")).strip() or focus
        if _norm(question) in existing:
            question = "能举一个你亲手处理过的具体例子，说明当时的情况、你的动作和最终数据吗？"
            focus = focus or "具体性与真实性"
        if not question.endswith(("？", "?")):
            question = question.rstrip("。.！!") + "？"

        return {
            "question": question,
            "focus": focus,
            "round": asked + 1,
            "max_rounds": max_rounds,
            "category": (category or "综合").strip() + f" · 追问{asked + 1}",
            "sources": refs,
        }

    def mock_evaluate(
        self,
        question: str,
        answer: str,
        category: str = "",
        depth: int = 0,
        thread: list[dict] | None = None,
        assisted: bool = False,
    ) -> dict:
        if not (question or "").strip():
            raise ValueError("题目为空")
        context = []
        for item in (thread or [])[-4:]:
            q = str(item.get("question", "")).strip()
            a = str(item.get("answer", "")).strip()
            if q and a:
                context.append({"question": q, "answer": a})
        resume, _, _ = self._selected_resume()
        query = f"{question}\n{answer}"
        refs = self._retrieve_evidence(query, history=context, k=4)
        messages = prompts.evaluate_messages(question, answer, category, resume, context, refs=refs)
        raw = self.llm.complete(messages, max_tokens=800, temperature=0.4)
        data = _parse_json_object(raw)
        if not isinstance(data, dict):
            data = {"score": None, "verdict": raw.strip()[:300], "strengths": [], "improvements": [], "better_answer": ""}
        data.setdefault("score", None)
        data.setdefault("verdict", "")
        data.setdefault("strengths", [])
        data.setdefault("improvements", [])
        data.setdefault("better_answer", "")
        data["sources"] = refs
        session = self._ensure_mock_session()
        session.add_mock(
            {
                "actor": "user",
                "assisted": assisted,
                "category": category or "综合",
                "question": question,
                "answer": answer,
                "depth": int(depth or 0),
                "score": data.get("score"),
                "verdict": data.get("verdict"),
                "strengths": data.get("strengths"),
                "improvements": data.get("improvements"),
                "better_answer": data.get("better_answer"),
                "sources": refs,
            }
        )
        return data

    def mock_report(self, items: list[dict], jd: str = "") -> dict:
        session = self._ensure_mock_session()
        messages = prompts.report_messages(items or [], jd)
        markdown = self.llm.complete(messages, max_tokens=1400, temperature=0.5).strip()
        if not markdown:
            raise LLMError("报告生成为空，请重试")
        path = session.save_report(markdown)
        return {"markdown": markdown, "path": str(path), "session_id": session.id}

    # ================= 双人模拟 =================
    def duel_status(self) -> dict:
        with self._duel_lock:
            interactive = self.interactive_duel
            runner = self.duel_runner
            session = self.duel_session
            if interactive is not None:
                return interactive.status()
            if runner is not None and runner.is_alive():
                return {
                    "running": True,
                    "mode": "auto",
                    "round": runner.round,
                    "max_rounds": runner.max_rounds,
                    "phase": runner.phase,
                    "session": runner.session.id,
                    "awaiting_user": False,
                }
            return {
                "running": False,
                "mode": "auto",
                "round": runner.round if runner else 0,
                "max_rounds": runner.max_rounds if runner else int(self.cfg.get("mock", {}).get("question_count", 10)),
                "phase": runner.phase if runner else "idle",
                "session": session.id if session else None,
                "awaiting_user": False,
            }

    def duel_start(self, settings: dict | None = None, *, _batch=None) -> dict:
        settings = dict(settings or {})
        mode = str(settings.get("mode", "auto") or "auto")
        if mode not in ("candidate", "interviewer", "auto"):
            raise ValueError("mode 必须是 candidate / interviewer / auto")

        scenario = None
        ref = str(settings.get("scenario", "") or "").strip()
        if ref:
            try:
                from app.cli.scenario import load_scenario

                scenario = load_scenario(ref)
            except Exception as exc:
                raise ValueError(f"场景加载失败：{exc}")

        with self._duel_lock:
            if _batch is None and self.batch.running():
                raise RuntimeError("三场连练尚未结束")
            if _batch is not None and not _batch.running():
                raise RuntimeError("连练已停止")
            if self.interactive_duel is not None and self.interactive_duel.active:
                raise RuntimeError("已有对练正在进行，先停止再开始")
            if self.duel_runner is not None and self.duel_runner.is_alive():
                raise RuntimeError("已有对练正在进行，先停止再开始")

            kb_resume, resume_name, resume_source = self._selected_resume()
            formal_resume_selected = resume_source.get("type") == "library"
            trainlab = formal_resume_selected and self._library_settings().get("project") == "trainlab"
            excerpt = coverage_plan.project_excerpt(kb_resume) if trainlab else ""
            settings["trainlab_only"] = bool(excerpt)
            if excerpt:
                kb_resume = excerpt

            interviewer_paths = [] if formal_resume_selected else [str(x) for x in (settings.get("interviewer_paths") or [])]
            candidate_paths = [] if formal_resume_selected else [str(x) for x in (settings.get("candidate_paths") or [])]
            if scenario and not formal_resume_selected:
                interviewer_paths = interviewer_paths or list(scenario.interviewer_paths)
                candidate_paths = candidate_paths or list(scenario.candidate_paths)

            # 悬浮窗默认直接读取 data/cli 下的两个目录（CLI 也用同一套目录）
            if settings.get("default_dirs") and not formal_resume_selected:
                if not interviewer_paths:
                    interviewer_paths = [str(CLI_DIR / "interviewer")]
                if not candidate_paths:
                    candidate_paths = [str(CLI_DIR / "candidate")]

            file_resume = file_bg = file_jd = file_materials = ""
            file_names_i: list[str] = []
            file_names_c: list[str] = []
            if interviewer_paths or candidate_paths:
                try:
                    from app.cli.materials import build_materials

                    cm = build_materials(interviewer_paths, candidate_paths)
                except Exception as exc:
                    raise ValueError(f"读取目录/文件失败：{exc}")
                file_resume, file_bg, file_jd, file_materials = cm.resume, cm.bg, cm.jd, cm.materials
                file_names_i, file_names_c = cm.interviewer_files, cm.candidate_files

            def merge(primary: str, secondary: str, limit: int) -> str:
                parts = []
                if (primary or "").strip():
                    parts.append(primary.strip())
                if (secondary or "").strip() and secondary.strip()[:80] not in (primary or ""):
                    parts.append(secondary.strip())
                return "\n\n".join(parts)[:limit]

            user_bg = str(settings.get("bg", "") or "").strip()
            user_jd = str(settings.get("jd", "") or "").strip()
            resume = kb_resume if formal_resume_selected else merge(file_resume, kb_resume, 4000)
            bg = merge(user_bg, file_bg, 1800)
            jd = merge(user_jd, file_jd, 1500)

            ids = [] if formal_resume_selected else [str(x) for x in (settings.get("material_ids") or [])]
            docs = self.kb.selected_texts(ids, limit_per=1800)
            extra = str(settings.get("extra_material", "") or "").strip()[:3000]
            parts = []
            if file_materials.strip():
                parts.append(file_materials)
            for doc in docs:
                parts.append(f"【{doc['name']}】\n{doc['text']}")
            if extra:
                parts.append("【补充材料】\n" + extra)
            materials = "\n\n".join(p for p in parts if p.strip())[:8000]

            if mode in ("candidate", "auto") and not (resume.strip() or bg.strip()):
                raise ValueError("面试官侧需要简历或背景：上传简历、填写补充背景，或指定面试官目录")
            if mode in ("interviewer", "auto") and not materials.strip() and not formal_resume_selected:
                raise ValueError("候选人侧需要项目材料：勾选资料、粘贴补充材料，或指定候选人目录")

            persona = scenario.persona if scenario else str(settings.get("persona", "") or "")
            if excerpt:
                persona += " 本场仅讨论 Train-Lab，围绕这一项目的不同技术主题切换。"
            strictness = max(1, min(3, int(settings.get("strictness", 2) or 2)))
            settings["strictness"] = strictness

            raw_questions = settings.get("questions") or []
            if isinstance(raw_questions, str):
                raw_questions = raw_questions.splitlines()
            preset_questions = []
            for q in raw_questions:
                q = " ".join(str(q).split())[:160]
                if q:
                    preset_questions.append(q)
                if len(preset_questions) >= 30:
                    break
            if excerpt:
                # Keep other sessions and projects out of the focused interview.
                avoid_questions = [q["question"] for q in _batch.status()["summary"]] if _batch else []
            else:
                avoid_questions = recent_interviewer_questions(self.sessions_root, limit=20)
            focus_hint = "、".join(
                random.sample(
                    ["数据口径与指标", "个人贡献与边界", "故障与降级", "技术选型", "性能优化", "协作与推进", "方案取舍"],
                    2,
                )
            )
            settings["preset_questions"] = preset_questions
            settings["avoid_questions"] = avoid_questions
            if _batch is not None:
                focus_hint = settings["batch_focus"]
            settings["focus_hint"] = focus_hint

            if settings.get("rounds"):
                rounds = max(1, min(20, int(settings["rounds"])))
            elif scenario:
                rounds = max(1, min(20, scenario.rounds))
            else:
                rounds = 10
            coach_enabled = bool(settings.get("coach", True)) and (scenario.coach if scenario else True)
            min_rounds = min(rounds, max(3, rounds - 2))
            settings["min_rounds"] = min_rounds

            session = Session(self.sessions_root, mode="duel")
            self.duel_session = session
            self.duel_turns = []
            self.duel_report_text = ""
            self.duel_materials = materials
            self.duel_resume = resume
            self.duel_upload_docs = None if formal_resume_selected else docs
            self.interactive_duel = None
            self.duel_runner = None

            if mode == "auto":
                merged = {
                    **settings,
                    "bg": bg,
                    "jd": jd,
                    "persona": persona,
                    "rounds": rounds,
                    "strictness": strictness,
                }
                runner = DuelRunner(self, merged, session, resume, materials)
                runner.batch = _batch
                self.duel_runner = runner
                runner.start()
                rounds_used = runner.max_rounds
            else:
                interactive = InteractiveDuel(
                    self, settings, session, resume, materials, mode, persona, rounds, coach_enabled
                )
                self.interactive_duel = interactive
                interactive.start()
                rounds_used = rounds

        self._publish_duel("对练开始")
        return {
            "session": session.id,
            "mode": mode,
            "rounds": rounds_used,
            "min_rounds": min_rounds,
            "scenario": scenario.name if scenario else "",
            "persona": persona,
            "strictness": strictness,
            "resume_name": resume_name,
            "resume_source": resume_source,
            "preset_questions": len(preset_questions),
            "focus": focus_hint,
            "avoid_count": len(avoid_questions),
            "materials": file_names_c + [doc["name"] for doc in docs],
            "interviewer_sees": (["简历"] if resume else [])
            + (["补充背景"] if bg else [])
            + (["JD"] if jd else []),
            "candidate_sees": (["简历", "按题检索共享项目库"] if formal_resume_selected else file_names_c)
            + [doc["name"] for doc in docs]
            + (["补充材料"] if extra else []),
            "interviewer_files": file_names_i,
            "candidate_files": file_names_c,
        }

    def duel_submit(self, text: str, action: str = "answer") -> dict:
        with self._duel_lock:
            interactive = self.interactive_duel
        if interactive is None or not interactive.active:
            raise ValueError("当前不是交互式对练，或已经结束")
        status = interactive.submit(text, action)
        self._publish_duel()
        return status

    def duel_stop(self) -> dict:
        if self.batch.running():
            self.batch.stop()
        with self._duel_lock:
            interactive = self.interactive_duel
            runner = self.duel_runner
        if interactive is not None and interactive.active:
            interactive.stop()
        elif runner is not None and runner.is_alive():
            runner.stop()
        self._publish_duel("正在停止双人模拟…")
        return self.duel_status()

    def _stream_duel_text(
        self,
        role: str,
        messages: list[dict],
        round_no: int,
        stop_evt: threading.Event,
        max_tokens: int,
    ) -> str:
        self.bus.publish(
            {"type": "duel_turn_start", "role": role, "round": round_no}
        )
        chunks: list[str] = []
        for delta in self.llm.stream(
            messages, max_tokens=max_tokens, temperature=0.7, cancel=stop_evt
        ):
            if stop_evt.is_set():
                break
            chunks.append(delta)
            self.bus.publish(
                {"type": "duel_delta", "role": role, "delta": delta, "round": round_no}
            )
        text = "".join(chunks)
        self.bus.publish(
            {"type": "duel_turn_done", "role": role, "text": text, "round": round_no}
        )
        return text

    def _duel_add_turn(
        self,
        session: Session,
        role: str,
        text: str,
        round_no: int,
        actor: str = "ai",
        sources: list[dict] | None = None,
    ) -> dict:
        stored = session.add_duel(role, text, round_no, actor)
        record = {
            "role": role,
            "text": text,
            "round": int(round_no),
            "actor": actor,
            "ts": stored.get("ts", ""),
            "sources": sources or [],
        }
        if role == "candidate":
            self._save_evidence(
                session,
                "duel",
                stored,
                record["sources"],
            )
        with self._duel_lock:
            self.duel_turns.append(record)
        self.bus.publish({"type": "duel_turn", **record})
        return record

    def _duel_finished(self, duel) -> None:
        with self._duel_lock:
            if duel is self.duel_runner or duel is self.interactive_duel:
                self.duel_turns = list(getattr(duel, "turns", []))
        # 此时仍在对练线程内，is_alive()/active 可能还是进行中，需要显式标记结束
        status = {
            "running": False,
            "mode": getattr(duel, "mode", "auto"),
            "round": getattr(duel, "round", 0),
            "max_rounds": getattr(duel, "max_rounds", 0),
            "phase": "done",
            "session": duel.session.id,
            "awaiting_user": False,
        }
        self.bus.publish({"type": "duel_status", **status, "message": "双人模拟已结束"})

    def _duel_report(self, session: Session, markdown: str) -> None:
        with self._duel_lock:
            self.duel_report_text = markdown
        self.bus.publish({"type": "duel_report", "markdown": markdown, "session": session.id})

    def _publish_duel_error(self, message: str) -> None:
        self.bus.publish({"type": "duel_error", "message": message})

    def _publish_duel(self, message: str = "") -> None:
        event = {"type": "duel_status", **self.duel_status()}
        if message:
            event["message"] = message
        self.bus.publish(event)

    def duel_coach(self) -> dict:
        with self._duel_lock:
            runner = self.duel_runner
            interactive = self.interactive_duel
            if runner is not None and runner.is_alive():
                raise RuntimeError("对练还在进行，停止或结束后再生成复盘")
            if interactive is not None and interactive.active:
                raise RuntimeError("对练还在进行，停止或结束后再生成复盘")
            turns = list(self.duel_turns)
            session = self.duel_session
            materials = self.duel_materials
        if not turns:
            raise ValueError("还没有可复盘的对话")
        if session is None:
            raise ValueError("找不到本次对练会话")

        resume = self.duel_resume
        markdown = self.llm.complete(
            prompts.duel_review_messages(resume, materials, turns),
            max_tokens=1400,
            temperature=0.5,
        ).strip()
        if not markdown:
            raise LLMError("复盘生成为空，请重试")
        session.save_report(markdown)
        self._duel_report(session, markdown)
        return {"markdown": markdown, "session": session.id}

    # ================= 配置 =================
    def update_config(self, patch: dict) -> dict:
        from app.config import update_config as merge_config

        old = self.cfg
        if "library" in patch:
            settings = patch["library"]
            if not isinstance(settings, dict) or set(settings) - {"resume", "project"}:
                raise ValueError("资料来源设置无效")
            if settings.get("resume", "uploaded") not in ("uploaded", "embodied", "posttraining"):
                raise ValueError("未识别的简历方向")
            if settings.get("project", "") not in ("", "embodied", "trainlab", "backend"):
                raise ValueError("未识别的项目范围")
            if self.duel_status().get("running") or self.running:
                raise ValueError("请先结束当前对练或实时采集，再切换资料来源")
            self._history.clear()
        new = merge_config(old, patch or {})
        asr_changed = new.get("asr") != old.get("asr")
        audio_changed = new.get("audio") != old.get("audio")
        self.cfg = new
        self.llm.cfg = new
        if asr_changed:
            self.asr.reload(new.get("asr", {}))
            self._publish_status("语音模型配置已更新，正在重新加载")
        if audio_changed and self.running:
            self._publish_status("音频设置已保存，重启采集后生效")
        self._publish_status("设置已保存")
        return new

    def test_llm(self, cfg: dict | None = None) -> str:
        return self.llm.test(cfg)

    # ================= 查询 =================
    def devices(self) -> dict:
        return list_devices()

    def sessions(self) -> list[dict]:
        return list_sessions(self.sessions_root)

    def session_detail(self, sid: str) -> dict:
        return load_session(self.sessions_root, sid)


def _parse_json_array(raw: str) -> list:
    text = (raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start, end = text.find("["), text.rfind("]")
    if start != -1 and end > start:
        try:
            data = json.loads(text[start : end + 1])
            if isinstance(data, list):
                return data
            if isinstance(data, dict) and isinstance(data.get("questions"), list):
                return data["questions"]
        except Exception:
            pass
    return []


def _parse_json_object(raw: str):
    text = (raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(text[start : end + 1])
        except Exception:
            return None
    return None


def _fallback_questions(raw: str, count: int) -> list[dict]:
    items = []
    for line in (raw or "").splitlines():
        line = re.sub(r"^\s*(?:[-*•]|\d+[.、)])\s*", "", line).strip()
        if line.startswith(("{", "[")):
            continue
        if len(line) >= 8:
            items.append({"category": "综合", "question": line, "focus": ""})
        if len(items) >= count:
            break
    return items
