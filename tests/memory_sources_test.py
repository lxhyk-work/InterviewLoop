from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.kb import memory_sources as ms


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _make_codex_db(home: Path, rows: list[tuple[str, str, str]]) -> Path:
    db_path = home / "state_5.sqlite"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("CREATE TABLE threads (id TEXT PRIMARY KEY, rollout_path TEXT, cwd TEXT)")
        conn.executemany("INSERT INTO threads (id, rollout_path, cwd) VALUES (?, ?, ?)", rows)
        conn.commit()
    finally:
        conn.close()
    return db_path


class FileSourcesTest(unittest.TestCase):
    def test_allowlist_exclusions_and_versions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            root.mkdir()
            allowed = [
                _write(root / "REPORT.md", "# Summary\nMetric improved.\n"),
                _write(root / "scripts" / "train_v1.py", "def run():\n    return 1\n"),
                _write(root / "scripts" / "train_run.sh", "#!/bin/sh\necho ok\n"),
                _write(root / "logs" / "train.log", "epoch=1 loss=0.5\n"),
                _write(root / "logs" / "metrics.jsonl", '{"step": 1, "loss": 0.5}\n'),
                _write(root / "logs" / "train_metrics.jsonl", '{"step": 2, "loss": 0.4}\n'),
                _write(root / "src" / "tokenizer.py", "def tokenize(x):\n    return x.split()\n"),
                _write(root / "docs" / "notes.md", "Design notes.\n"),
            ]
            # Excluded directories, extensions, non-metrics JSONL, config/secret names, oversized file
            _write(root / ".git" / "notes.md", "skip hidden dir\n")
            _write(root / ".venv" / "pkg.py", "x = 1\n")
            _write(root / ".hidden.md", "skip hidden file\n")
            _write(root / "node_modules" / "dep.py", "x = 1\n")
            _write(root / "__pycache__" / "cache.py", "x = 1\n")
            _write(root / "checkpoints" / "train.log", "ckpt log\n")
            _write(root / "checkpoint-500" / "REPORT.md", "ckpt report\n")
            _write(root / "wandb" / "run.log", "wandb log\n")
            _write(root / "data" / "dataset.jsonl", '{"text": "raw"}\n')
            _write(root / "weights.pt", "binary")
            _write(root / "params.yaml", "lr: 0.001\n")
            _write(root / "config.py", "PLACEHOLDER = 1\n")
            _write(root / "app_config.sh", "echo cfg\n")
            _write(root / "secrets.md", "synthetic excluded doc\n")
            _write(root / "credentials.log", "synthetic excluded log\n")
            _write(root / "api_key.py", "VALUE = 'none'\n")
            big = root / "logs" / "too_big.log"
            big.write_bytes(b"a" * (ms.MAX_FILE_BYTES + 1))

            res1 = ms.file_sources(root)
            res2 = ms.file_sources(root)
            expected_keys = {p.relative_to(root).as_posix() for p in allowed}
            self.assertEqual(set(res1.keys()), expected_keys)
            self.assertEqual(list(res1.keys()), list(res2.keys()))
            for rel, (ver, path) in res1.items():
                self.assertNotIn("\\", rel)
                st = os.lstat(path)
                self.assertEqual(ver, f"{st.st_mtime_ns}:{st.st_size}")

            # Version changes when file size changes
            report = root / "REPORT.md"
            old_ver = res1["REPORT.md"][0]
            report.write_text("# Summary\nMetric improved further.\n", encoding="utf-8")
            new_ver = ms.file_sources(root)["REPORT.md"][0]
            self.assertNotEqual(old_ver, new_ver)

    def test_priority_and_max_files_cap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            root.mkdir()
            for i in range(320):
                _write(root / "src" / f"mod_{i:03d}.py", f"VAL = {i}\n")
            _write(root / "REPORT.md", "# Final Report\n")
            _write(root / "scripts" / "train_main.py", "print('train')\n")
            _write(root / "scripts" / "train.sh", "echo train\n")
            _write(root / "logs" / "train.log", "loss=0.2\n")
            _write(root / "logs" / "metrics.jsonl", '{"loss": 0.2}\n')

            sources = ms.file_sources(root)
            keys = list(sources.keys())
            self.assertEqual(len(keys), ms.MAX_FILES)
            self.assertEqual(keys[0], "REPORT.md")
            for must_keep in (
                "scripts/train_main.py",
                "scripts/train.sh",
                "logs/train.log",
                "logs/metrics.jsonl",
            ):
                self.assertIn(must_keep, sources)
                self.assertLess(keys.index(must_keep), 10)

    def test_skips_links_and_junctions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "proj"
            outside = base / "outside"
            root.mkdir()
            outside.mkdir()
            real_ok = _write(root / "REPORT.md", "# OK\n")
            ext_file = _write(outside / "leak.md", "# External\n")

            # Test symlink rejection when OS allows creating symlinks
            link_file = root / "link.md"
            link_dir = root / "linked_dir"
            try:
                os.symlink(ext_file, link_file)
                os.symlink(outside, link_dir, target_is_directory=True)
            except (OSError, NotImplementedError):
                pass
            else:
                sources = ms.file_sources(root)
                self.assertIn("REPORT.md", sources)
                self.assertNotIn("link.md", sources)
                self.assertNotIn("linked_dir/leak.md", sources)
                self.assertEqual(list(ms.read_file(root, link_file)), [])
                self.assertEqual(list(ms.read_file(root, link_dir / "leak.md")), [])

            # Test Windows junction detection via synthetic reparse-point stat attributes
            fake_st = SimpleNamespace(
                st_mode=stat.S_IFDIR,
                st_file_attributes=0x0400,
                st_reparse_tag=0xA0000003,
            )
            with mock.patch.object(ms, "_REPARSE_ATTR", 0x0400):
                self.assertTrue(ms._is_link_or_junction(real_ok, fake_st))  # type: ignore[arg-type]

            # Path traversal and outside-root read_file rejection
            self.assertEqual(list(ms.read_file(root, ext_file)), [])
            self.assertEqual(list(ms.read_file(root, Path("../outside/leak.md"))), [])

    def test_read_file_blocks_kinds_refs_and_huge_lines(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            root.mkdir()
            report = _write(root / "REPORT.md", "# Intro\nLine A.\n\n# Results\nLoss = 0.12\n")
            code = _write(
                root / "src" / "train.py",
                "\n".join([f"x_{i} = {i}" for i in range(10)] + ["def train_step():", "    return 42"]),
            )
            sh = _write(root / "run.sh", "#!/bin/sh\necho done\n")
            log = _write(
                root / "logs" / "train.log",
                "line one\n" + ("Z" * (ms.MAX_LINE_CHARS + 50)) + "\nline three\n",
            )
            metrics = _write(root / "logs" / "metrics.jsonl", '{"epoch": 1, "acc": 0.9}\n')
            empty = _write(root / "empty.md", "   \n\n")
            binary = root / "bin.log"
            binary.write_bytes(b"abc\x00def\n")

            rep_blocks = list(ms.read_file(root, report))
            self.assertEqual(len(rep_blocks), 2)
            self.assertEqual(rep_blocks[0], {"kind": "report", "ref": "REPORT.md:1-2", "text": "# Intro\nLine A."})
            self.assertEqual(rep_blocks[1], {"kind": "report", "ref": "REPORT.md:4-5", "text": "# Results\nLoss = 0.12"})

            code_blocks = list(ms.read_file(root, code))
            self.assertEqual(len(code_blocks), 2)
            self.assertTrue(all(b["kind"] == "code" for b in code_blocks))
            self.assertEqual(code_blocks[1]["ref"], "src/train.py:11-12")
            self.assertEqual(code_blocks[1]["text"], "def train_step():\n    return 42")

            sh_blocks = list(ms.read_file(root, sh))
            self.assertEqual(sh_blocks, [{"kind": "code", "ref": "run.sh:1-2", "text": "#!/bin/sh\necho done"}])

            log_blocks = list(ms.read_file(root, log))
            self.assertEqual(
                log_blocks,
                [
                    {"kind": "log", "ref": "logs/train.log:1", "text": "line one"},
                    {"kind": "log", "ref": "logs/train.log:3", "text": "line three"},
                ],
            )
            met_blocks = list(ms.read_file(root, metrics))
            self.assertEqual(
                met_blocks,
                [{"kind": "log", "ref": "logs/metrics.jsonl:1", "text": '{"epoch": 1, "acc": 0.9}'}],
            )
            self.assertEqual(list(ms.read_file(root, empty)), [])
            self.assertEqual(list(ms.read_file(root, binary)), [])


class CodexSourcesTest(unittest.TestCase):
    def test_codex_sources_missing_db_and_exact_filtering(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home = base / ".codex"
            root = base / "proj"
            sub = root / "sub"
            sibling = base / "proj_other"
            for d in (home / "sessions" / "2026", home / "archived_sessions", home / "other", sub, sibling):
                d.mkdir(parents=True)

            # Missing DB returns empty without creating DB
            self.assertEqual(ms.codex_sources(home, root), {})
            self.assertFalse((home / "state_5.sqlite").exists())

            r_ok1 = _write(home / "sessions" / "2026" / "rollout-a.jsonl", "{}\n")
            r_ok2 = _write(home / "archived_sessions" / "rollout-b.jsonl", "{}\n")
            r_untracked = _write(home / "sessions" / "2026" / "untracked.jsonl", "{}\n")
            r_other_dir = _write(home / "other" / "rollout-c.jsonl", "{}\n")
            r_outside = _write(base / "outside.jsonl", "{}\n")
            _ = r_untracked  # exists on disk but not in DB; must NOT be traversed

            _make_codex_db(
                home,
                [
                    ("t1", str(r_ok1), str(root)),
                    ("t2", str(r_ok2), str(sub)),
                    ("t3", str(r_ok1), str(sibling)),
                    ("t4", str(r_ok1), str(base)),
                    ("t5", str(r_ok1), "."),
                    ("t6", str(r_other_dir), str(root)),
                    ("t7", str(r_outside), str(root)),
                    ("t8", str(home / "sessions" / ".." / "other" / "rollout-c.jsonl"), str(root)),
                ],
            )

            sources = ms.codex_sources(home, root)
            self.assertEqual(
                set(sources.keys()),
                {"sessions/2026/rollout-a.jsonl", "archived_sessions/rollout-b.jsonl"},
            )
            for rel, (ver, path) in sources.items():
                st = os.lstat(path)
                self.assertEqual(ver, f"{st.st_mtime_ns}:{st.st_size}")
                self.assertEqual(path.relative_to(home.resolve()).as_posix(), rel)

    def test_read_codex_meta_gate_and_record_filtering(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home = base / ".codex"
            root = base / "proj"
            sibling = base / "proj_other"
            (home / "sessions").mkdir(parents=True)
            (home / "other").mkdir(parents=True)
            root.mkdir()
            sibling.mkdir()

            huge_text = "H" * (ms.MAX_CODEX_LINE_BYTES + 1024)
            lines = [
                json.dumps({"type": "session_meta", "payload": {"id": "019b1234-5678-9999", "cwd": str(root)}}),
                json.dumps({"type": "response_item", "payload": {"type": "message", "role": "system", "content": [{"type": "input_text", "text": "sys"}]}}),
                json.dumps({"type": "response_item", "payload": {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": "dev"}]}}),
                json.dumps({"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "<environment_context>\nfoo\n</environment_context>"}]}}),
                json.dumps({"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "# AGENTS.md instructions for repo\nrules"}]}}),
                json.dumps({"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "<INSTRUCTIONS>skip</INSTRUCTIONS>"}, {"type": "input_text", "text": "Why did eval loss rise?"}]}}),
                json.dumps({"type": "response_item", "payload": {"type": "reasoning", "summary": [{"type": "summary_text", "text": "hidden thought"}]}}),
                json.dumps({"type": "response_item", "payload": {"type": "message", "role": "assistant", "phase": "commentary", "content": [{"type": "output_text", "text": "Checking logs..."}]}}),
                json.dumps({"type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Untagged reply"}]}}),
                json.dumps({"type": "response_item", "payload": {"type": "function_call", "name": "shell", "arguments": '{"cmd": "ls"}'}}),
                json.dumps({"type": "response_item", "payload": {"type": "function_call_output", "output": [{"type": "input_image", "url": "data:none"}]}}),
                json.dumps({"type": "response_item", "payload": {"type": "function_call_output", "output": "step=50 loss=0.31"}}),
                json.dumps({"type": "response_item", "payload": {"type": "function_call_output", "output": huge_text}}),
                json.dumps({"type": "event_msg", "payload": {"type": "user_message", "message": "duplicate event"}}),
                json.dumps({"type": "turn_context", "payload": {"cwd": str(root)}}),
                json.dumps({"type": "response_item", "payload": {"type": "message", "role": "assistant", "phase": "final_answer", "content": [{"type": "output_text", "text": "Lowered lr and loss stabilized."}]}}),
            ]
            rollout = _write(home / "sessions" / "r1.jsonl", "\n".join(lines) + "\n")
            recs = list(ms.read_codex(home, root, rollout))
            self.assertEqual(
                recs,
                [
                    {"kind": "user", "ref": "codex:019b1234:6", "text": "Why did eval loss rise?"},
                    {"kind": "tool", "ref": "codex:019b1234:12", "text": "step=50 loss=0.31"},
                    {"kind": "assistant", "ref": "codex:019b1234:16", "text": "Lowered lr and loss stabilized."},
                ],
            )

            # Mismatched session_meta cwd exposes nothing
            wrong_meta = _write(
                home / "sessions" / "r_wrong.jsonl",
                "\n".join([
                    json.dumps({"type": "session_meta", "payload": {"id": "aaaa1111", "cwd": str(sibling)}}),
                    json.dumps({"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Secret project question"}]}}),
                    json.dumps({"type": "response_item", "payload": {"type": "message", "role": "assistant", "phase": "final_answer", "content": [{"type": "output_text", "text": "Answer"}]}}),
                ]) + "\n",
            )
            self.assertEqual(list(ms.read_codex(home, root, wrong_meta)), [])

            # Missing session_meta exposes nothing
            no_meta = _write(
                home / "sessions" / "r_nometa.jsonl",
                json.dumps({"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Orphan"}]}}) + "\n",
            )
            self.assertEqual(list(ms.read_codex(home, root, no_meta)), [])

            # File outside sessions/archived_sessions exposes nothing even with matching cwd
            outside_rollout = _write(home / "other" / "r_out.jsonl", "\n".join(lines) + "\n")
            self.assertEqual(list(ms.read_codex(home, root, outside_rollout)), [])


if __name__ == "__main__":
    unittest.main()
