"""终端输出：rich 优先，缺依赖时退化为纯文本。"""
from __future__ import annotations

import sys
from typing import Callable, Iterable

ROLE_STYLE = {
    "面试官": "bold blue",
    "候选人": "bold green",
    "教练": "bold yellow",
    "参考": "bold magenta",
}


class UI:
    def __init__(self, color: bool = True, input_fn: Callable[[str], str] | None = None) -> None:
        self.input_fn = input_fn
        self._rich = False
        self.console = None
        try:
            from rich.console import Console

            self.console = Console(no_color=not color, highlight=False)
            self._rich = True
        except Exception:
            self.console = None

    # ---------- 普通输出 ----------
    def info(self, text: str) -> None:
        if self._rich:
            from rich.text import Text

            self.console.print(Text(str(text), style="dim"))
        else:
            print(text)

    def success(self, text: str) -> None:
        if self._rich:
            from rich.text import Text

            self.console.print(Text(str(text), style="bold green"))
        else:
            print(text)

    def error(self, text: str) -> None:
        if self._rich:
            from rich.text import Text

            self.console.print(Text("错误：" + str(text), style="bold red"))
        else:
            print("错误：" + str(text), file=sys.stderr)

    def panel(self, title: str, body: str) -> None:
        if self._rich:
            from rich.panel import Panel
            from rich.text import Text

            self.console.print(Panel(Text(str(body)), title=str(title), border_style="cyan"))
        else:
            print(f"--- {title} ---")
            print(body)
            print("---")

    def rule(self, text: str = "") -> None:
        if self._rich:
            self.console.rule(str(text) if text else None)
        else:
            print(("-" * 10) + (f" {text} " if text else "") + ("-" * 10))

    # ---------- 流式 ----------
    def stream(self, role: str, chunks: Iterable[str]) -> str:
        style = ROLE_STYLE.get(role, "bold")
        if self._rich:
            from rich.text import Text

            self.console.print(Text(role, style=style))
        else:
            print(f"[{role}]")
        parts: list[str] = []
        for chunk in chunks:
            if not chunk:
                continue
            parts.append(chunk)
            sys.stdout.write(chunk)
            sys.stdout.flush()
        print()
        return "".join(parts)

    # ---------- 输入 ----------
    def ask(self, prompt: str) -> str:
        if self.input_fn is not None:
            return self.input_fn(prompt)
        if self._rich:
            return self.console.input(f"[bold]{prompt}[/] ")
        return input(prompt + " ")

    def ask_multiline(self, prompt: str = "回答") -> str:
        self.info("多行输入：单独一行输入 . 结束。")
        lines: list[str] = []
        while True:
            line = self.ask(prompt)
            if line.strip() == ".":
                break
            lines.append(line)
        return "\n".join(lines)

    def pause(self, text: str = "按回车继续…") -> None:
        try:
            self.ask(text)
        except (EOFError, KeyboardInterrupt):
            pass
