from __future__ import annotations

import concurrent.futures
import pathlib
import tempfile
import unittest

import sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from app.kb.memory_index import MemoryIndex


class MemoryIndexTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = pathlib.Path(self._tmp.name) / "nested" / "memory.sqlite3"
        self.idx = MemoryIndex(self.db_path)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_incremental_sync_and_deletion(self) -> None:
        data = {
            "s1": [{"kind": "tool", "ref": "pytest#1", "text": "运行测试完成：5/13 通过，MemoryIndex 校验失败"}],
            "s2": [{"kind": "code", "ref": "sync.py:12", "text": "def sync_sources(project_id): return True"}],
        }
        calls: list[str] = []

        def reader(sid: str):
            calls.append(sid)
            return data[sid]

        c1 = self.idx.sync("proj_a", {"s1": "v1", "s2": "v1"}, reader)
        self.assertEqual(c1, {"updated": 2, "unchanged": 0, "removed": 0, "failed": 0})
        self.assertEqual(sorted(calls), ["s1", "s2"])

        calls.clear()
        c2 = self.idx.sync("proj_a", {"s1": "v1", "s2": "v1"}, reader)
        self.assertEqual(c2, {"updated": 0, "unchanged": 2, "removed": 0, "failed": 0})
        self.assertEqual(calls, [])

        data["s2"] = [{"kind": "code", "ref": "sync.py:20", "text": "def rebuild_cache_v2(): pass"}]
        data["s3"] = [{"kind": "report", "ref": "周报#3", "text": "增量同步策略已上线，耗时降低 40%"}]
        c3 = self.idx.sync("proj_a", {"s2": "v2", "s3": "v1"}, reader)
        self.assertEqual(c3, {"updated": 2, "unchanged": 0, "removed": 1, "failed": 0})
        self.assertEqual(sorted(calls), ["s2", "s3"])

        self.assertEqual(self.idx.search("proj_a", "5/13"), [])
        self.assertEqual(self.idx.search("proj_a", "sync_sources"), [])
        res = self.idx.search("proj_a", "rebuild_cache_v2")
        self.assertTrue(res and res[0]["source_id"] == "s2")

        c4 = self.idx.sync("proj_a", {}, reader)
        self.assertEqual(c4, {"updated": 0, "unchanged": 0, "removed": 2, "failed": 0})
        self.assertEqual(self.idx.search("proj_a", "增量同步"), [])

    def test_failure_isolation_and_no_stale_data(self) -> None:
        self.idx.sync(
            "proj_a",
            {"bad": "v1", "ok": "v1"},
            lambda sid: [{"kind": "log", "ref": sid, "text": f"旧数据_{sid}_stale_token"}],
        )
        self.assertTrue(self.idx.search("proj_a", "stale_token"))

        def flaky_reader(sid: str):
            if sid == "bad":
                yield {"kind": "log", "ref": "bad:1", "text": "半截新数据 partial_leak_token"}
                raise RuntimeError("模拟读取中断")
            if sid == "boom":
                raise OSError("文件无法打开")
            yield {"kind": "tool", "ref": "ok:2", "text": "正常更新内容 fresh_ok_token"}

        counts = self.idx.sync("proj_a", {"bad": "v2", "boom": "v1", "ok": "v2"}, flaky_reader)
        self.assertEqual(counts, {"updated": 1, "unchanged": 0, "removed": 0, "failed": 2})

        self.assertEqual(self.idx.search("proj_a", "旧数据_bad_stale_token"), [])
        self.assertEqual(self.idx.search("proj_a", "partial_leak_token"), [])
        ok_res = self.idx.search("proj_a", "fresh_ok_token")
        self.assertEqual(len(ok_res), 1)
        self.assertEqual(ok_res[0]["source_id"], "ok")

        # 失败源未被记为 v2，恢复后应重新索引成功
        retry = self.idx.sync(
            "proj_a",
            {"bad": "v2", "ok": "v2"},
            lambda sid: [{"kind": "log", "ref": "bad:fixed", "text": "修复后恢复 recovered_v2_token"}],
        )
        self.assertEqual(retry, {"updated": 1, "unchanged": 1, "removed": 0, "failed": 0})
        self.assertTrue(self.idx.search("proj_a", "recovered_v2_token"))

    def test_chinese_bigrams_identifiers_ratios_numbers_and_safe_queries(self) -> None:
        records = {
            "s_ratio": [{"kind": "tool", "ref": "pytest", "text": "集成测试进度：通过5/13项，错误码502"}],
            "s_noise": [{"kind": "log", "ref": "app.log", "text": "第7行耗时18ms，状态正常"}],
            "s_tech": [
                {
                    "kind": "code",
                    "ref": "src/memory_index.py:88",
                    "text": "class MemoryIndex 处理数据库连接池超时与 SQLITE_BUSY 重试 dev-memory-1212",
                }
            ],
        }
        self.idx.sync("p1", {k: "v1" for k in records}, lambda sid: records[sid])

        r_ratio = self.idx.search("p1", "5/13")
        self.assertEqual([r["source_id"] for r in r_ratio], ["s_ratio"])

        r_cn = self.idx.search("p1", "连接池超时")
        self.assertTrue(r_cn and r_cn[0]["source_id"] == "s_tech")

        for q in ("MemoryIndex", "memory_index.py", "SQLITE_BUSY", "dev-memory-1212"):
            res = self.idx.search("p1", q)
            self.assertTrue(res and res[0]["source_id"] == "s_tech", f"查询失败: {q}")

        r_num = self.idx.search("p1", "502")
        self.assertTrue(r_num and r_num[0]["source_id"] == "s_ratio")

        # FTS5 特殊符号和运算符注入安全测试
        for weird in ('"OR" NOT NEAR/5 (foo:bar*) ^MemoryIndex; DROP TABLE chunks;', "!!! --- ***", ""):
            out = self.idx.search("p1", weird)
            self.assertIsInstance(out, list)
        self.assertEqual(self.idx.search("p1", "MemoryIndex", k=0), [])

    def test_long_text_chunking_and_snippet_limit(self) -> None:
        prefix = "常规运行日志记录初始化步骤与心跳状态。\n" * 80
        needle = "关键终端异常：批量验证 5/13 失败，触发 TimeoutError in worker_pool_9。\n"
        suffix = "后续清理临时缓存与释放连接资源。\n" * 80
        long_text = prefix + needle + suffix
        self.assertGreater(len(long_text), 2500)

        self.idx.sync(
            "p_long",
            {"biglog": "v1"},
            lambda _: [{"kind": "tool", "ref": "build.log", "text": long_text}],
        )
        res = self.idx.search("p_long", "5/13 worker_pool_9")
        self.assertTrue(res)
        top = res[0]
        self.assertEqual(set(top.keys()), {"kind", "ref", "text", "score", "source_id"})
        self.assertLessEqual(len(top["text"]), 420)
        self.assertIn("5/13", top["text"])
        self.assertIn("worker_pool_9", top["text"])

    def test_dedup_diversity_and_terminal_preference(self) -> None:
        same_msg = "执行 pytest 失败：AssertionError 断言不匹配 5/13 用例未通过"
        sources = {
            "chat_dup": [
                {"kind": "assistant", "ref": "msg#1", "text": same_msg},
                {"kind": "user", "ref": "msg#0", "text": same_msg},
            ],
            "term_ev": [
                {"kind": "tool", "ref": "cmd#9", "text": same_msg},
            ],
            "noisy_src": [
                {"kind": "assistant", "ref": f"a#{i}", "text": f"讨论第{i}次 pytest 失败 AssertionError 排查思路"}
                for i in range(6)
            ],
            "code_ev": [
                {"kind": "code", "ref": "validator.py:44", "text": "raise AssertionError('pytest 5/13 校验不通过')"},
            ],
            "log_ev": [
                {"kind": "log", "ref": "runner.log:90", "text": "ERROR pytest runner 5/13 AssertionError 退出码 1"},
            ],
        }
        self.idx.sync("p_div", {k: "v1" for k in sources}, lambda sid: sources[sid])
        res = self.idx.search("p_div", "pytest AssertionError 5/13", k=4)
        self.assertGreaterEqual(len(res), 3)
        # 终端结果优先，且相同内容去重
        self.assertEqual(res[0]["kind"], "tool")
        self.assertEqual(res[0]["source_id"], "term_ev")
        texts = [r["text"] for r in res]
        self.assertEqual(len(texts), len(set(texts)))
        # 多样性：至少覆盖 3 个不同来源
        self.assertGreaterEqual(len({r["source_id"] for r in res}), 3)
        # 分数单调非递增
        scores = [r["score"] for r in res]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_cross_project_isolation_and_deletion(self) -> None:
        self.idx.sync(
            "proj_x",
            {"shared.log": "v1"},
            lambda _: [{"kind": "tool", "ref": "x:1", "text": "项目X专属令牌 alpha_secret_99"}],
        )
        self.idx.sync(
            "proj_y",
            {"shared.log": "v1"},
            lambda _: [{"kind": "tool", "ref": "y:1", "text": "项目Y专属令牌 beta_secret_88"}],
        )
        self.assertEqual(len(self.idx.search("proj_x", "alpha_secret_99")), 1)
        self.assertEqual(self.idx.search("proj_x", "beta_secret_88"), [])
        self.assertEqual(len(self.idx.search("proj_y", "beta_secret_88")), 1)
        self.assertEqual(self.idx.search("proj_y", "alpha_secret_99"), [])

        # 删除 proj_x 中的同名 source 不应影响 proj_y
        removed = self.idx.sync("proj_x", {}, lambda _: [])
        self.assertEqual(removed["removed"], 1)
        self.assertEqual(self.idx.search("proj_x", "alpha_secret_99"), [])
        y_res = self.idx.search("proj_y", "beta_secret_88")
        self.assertEqual(len(y_res), 1)
        self.assertEqual(y_res[0]["source_id"], "shared.log")

    def test_concurrent_access(self) -> None:
        def worker(idx_num: int) -> list[dict]:
            proj = f"concurrent_{idx_num % 3}"
            sid = f"src_{idx_num}"
            inst = MemoryIndex(self.db_path)
            inst.sync(
                proj,
                {sid: "v1"},
                lambda s: [
                    {"kind": "tool", "ref": f"cmd:{s}", "text": f"并发任务 {s} 完成 3/4 token_c_{idx_num}"}
                ],
            )
            return inst.search(proj, f"token_c_{idx_num}", k=3)

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            futs = [pool.submit(worker, i) for i in range(12)]
            results = [f.result() for f in futs]

        for i, res in enumerate(results):
            # 同一 proj 内后续并发 sync 可能会移除前一个 src，因此单独验证独立项目并发写入不丢失
            self.assertIsInstance(res, list)

        def isolated_worker(i: int) -> list[dict]:
            proj = f"iso_proj_{i}"
            inst = MemoryIndex(self.db_path)
            counts = inst.sync(
                proj,
                {f"doc_{i}": "v1"},
                lambda s: [{"kind": "log", "ref": s, "text": f"隔离并发写入 marker_{i} 5/13"}],
            )
            self.assertEqual(counts["updated"], 1)
            return inst.search(proj, f"marker_{i} 5/13", k=2)

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            iso_results = list(pool.map(isolated_worker, range(10)))

        for i, res in enumerate(iso_results):
            self.assertEqual(len(res), 1)
            self.assertEqual(res[0]["source_id"], f"doc_{i}")


if __name__ == "__main__":
    unittest.main()
