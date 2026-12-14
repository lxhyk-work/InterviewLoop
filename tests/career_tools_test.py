"""Offline MCP and CLI contract checks. Writes suggestions only into a temp DB."""
from __future__ import annotations

import asyncio
import sys
import tempfile
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import career_mcp as tools
from app.cli.flows import _candidate_answer, _interviewer_question
from app.cli.materials import Materials
from app.llm.client import LLMClient
from app.llm.prompts import duel_review_messages
from cli_test import FakeLLM, FakeUI


class Library:
    version = "one"

    def status(self):
        return {"version": self.version}

    def resume(self, direction):
        return "简历摘录 " + direction

    def search(self, query, project, history, k):
        assert project == "backend" and query == "问题"
        return [{"project": project, "source": "测试.md", "section": "章节", "line": 2, "text": "项目独有依据"}]


def test_handoff(folder):
    library = Library()
    with patch.object(tools.inbox, "INBOX", folder / "inbox.db"), patch.object(tools.inbox, "get_library", return_value=library), patch.object(tools, "_library", return_value=library):
        assert not tools.inbox.career_inbox()["items"]
        proposal = tools.inbox.career_propose("kb:backend", "测试.md:2", "核实项目细节")
        assert tools.inbox.career_propose("kb:backend", "测试.md:2", "核实项目细节") == proposal
        assert len(tools.inbox.career_inbox()["items"]) == 1
        assert not tools.inbox.career_inbox()["items"][0]["version_changed"]
        library.version = "two"
        assert tools.inbox.career_inbox()["items"][0]["version_changed"]
        tools.inbox.career_set_state(proposal["id"], "closed")
        assert tools.inbox.career_inbox()["items"] == []
        assert tools.inbox.career_inbox(state="closed")["items"][0]["id"] == proposal["id"]
        assert tools.career_search("问题", "backend")["evidence"][0]["line"] == 2


def test_cli_isolation():
    mat = Materials(resume="简历", library=Library(), project="backend")
    llm, ui = FakeLLM(), FakeUI([])
    _candidate_answer(llm, ui, mat, [], "问题")
    _interviewer_question(llm, ui, mat, [], 1, 2)
    assert "项目独有依据" in llm.calls[0]["user"]
    assert "项目独有依据" not in llm.calls[1]["user"]
    assert "测试.md:2 章节" in mat.references
    turns = [{"role": "candidate", "actor": "user", "text": "开场本人回答"}]
    turns += [{"role": "candidate", "actor": "ai", "text": "模拟内容"}] * 9
    review = duel_review_messages("", "", turns)[1]["content"]
    assert "本人作答）：开场本人回答" in review and "AI 模拟）：模拟内容" in review


def test_usage():
    client = LLMClient({"api": {"base_url": "https://api.deepseek.com/v1"}})
    usage = SimpleNamespace(prompt_tokens=30, completion_tokens=7)
    chunks = [SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="收到"))]),
              SimpleNamespace(choices=[], usage=usage)]
    with patch.object(client, "_ensure") as ensure:
        create = ensure.return_value.chat.completions.create
        create.return_value = chunks
        assert client.complete([]) == "收到"
        assert create.call_args.kwargs["stream_options"]["include_usage"]
        assert client.usage() == {"reported_requests": 1, "prompt_tokens": 30, "completion_tokens": 7}
        client.cfg["api"]["base_url"] = "http://localhost:7500/v1"
        create.return_value = chunks[:1]
        assert client.complete([]) == "收到"
        assert "stream_options" not in create.call_args.kwargs and client.usage()["reported_requests"] == 1


async def test_stdio():
    params = StdioServerParameters(command=sys.executable, args=[str(ROOT / "career_tools.py")])
    async with stdio_client(params) as (reader, writer):
        async with ClientSession(reader, writer) as session:
            await session.initialize()
            offered = {tool.name: tool for tool in (await session.list_tools()).tools}
            project = offered["career_search"].inputSchema["properties"]["project"]
            assert "" not in project.get("enum", []), "Gemini rejects empty enum entries"
            assert set(offered) == {"career_status", "career_search", "career_resume",
                                    "career_propose", "career_inbox", "career_set_state"}
            assert offered["career_search"].annotations.readOnlyHint
            assert not offered["career_propose"].annotations.readOnlyHint
            assert (await session.call_tool("career_resume", {"direction": "../../private"})).isError
            assert (await session.call_tool("career_search", {"query": "?", "k": 500})).isError


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        test_handoff(Path(temp))
        test_cli_isolation()
        test_usage()
        asyncio.run(test_stdio())
    print("OK: MCP stdio, input validation, handoff lifecycle and isolated CLI retrieval")
