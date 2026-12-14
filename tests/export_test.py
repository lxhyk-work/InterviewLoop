"""导出测试：单场 Markdown 刷新、全部导出目录、索引与 ZIP。

运行： .venv\\Scripts\\python.exe tests\\export_test.py
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.core.session import Session, export_all_sessions, list_sessions, session_markdown  # noqa: E402


def build_sessions(root: Path):
    live = Session(root, mode="live")
    live.add_transcript("loopback", "请介绍一下你的项目。")
    live.add_transcript("mic", "我负责排序服务。")
    live.add_qa("请介绍一下你的项目。", "我负责排序服务，QPS 从 750 提到 1650。", ["缓存参数"])
    live.close()

    mock = Session(root, mode="mock")
    mock.add_mock(
        {
            "category": "项目深挖 · 追问1",
            "question": "缓存一致性怎么保证？",
            "answer": "先更新库再删缓存。",
            "depth": 1,
            "score": 82,
            "verdict": "结构清楚",
            "strengths": ["有数据"],
            "improvements": ["补充失败场景"],
            "better_answer": "我会先更新数据库……",
        }
    )
    mock.save_report("# 模拟面试总结\n\n总体不错。")
    mock.close()

    duel = Session(root, mode="duel")
    duel.add_duel("interviewer", "你负责哪部分？", 1, "ai")
    duel.add_duel("candidate", "我负责排序服务。", 1, "user")
    duel.save_report("# 双人模拟复盘\n\n回答与材料一致。")
    duel.close()
    return live, mock, duel


def main() -> None:
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        root = base / "sessions"
        exports = base / "exports"
        live, mock, duel = build_sessions(root)
        assert len(list_sessions(root)) == 3

        # 故意写坏缓存，确认导出会从 JSONL 重新生成
        (live.dir / "transcript.md").write_text("旧缓存", encoding="utf-8")
        fresh = session_markdown(root, live.id)
        assert "旧缓存" not in fresh and "实时问答" in fresh

        result = export_all_sessions(root, exports)
        assert result["count"] == 3, result
        out_dir = Path(result["dir"])
        assert out_dir.is_dir()
        md_files = sorted(out_dir.glob("*.md"))
        assert len(md_files) == 4, [p.name for p in md_files]
        assert (out_dir / "00-索引.md").exists()

        live_md = (out_dir / f"{live.id}-实时辅助.md").read_text(encoding="utf-8")
        assert "对话转写" in live_md and "实时问答" in live_md and "待补充" in live_md
        mock_md = (out_dir / f"{mock.id}-模拟练习.md").read_text(encoding="utf-8")
        assert "模拟练习" in mock_md and "追问 1" in mock_md and "复盘报告" in mock_md
        duel_md = (out_dir / f"{duel.id}-双人模拟.md").read_text(encoding="utf-8")
        assert "双人模拟" in duel_md and "我" in duel_md and "AI" in duel_md

        index = (out_dir / "00-索引.md").read_text(encoding="utf-8")
        assert "记录数量：3" in index and live.id in index

        assert "zip" not in result, "不再生成 ZIP"
        assert result["index_name"] == "00-索引.md"
        assert len(result["files"]) == 3
        print(f"  [OK] 导出 {result['count']} 场记录，每场独立 md + 索引（无 ZIP）")
        print("导出测试全部通过。")


if __name__ == "__main__":
    main()
