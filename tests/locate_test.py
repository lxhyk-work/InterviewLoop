import hashlib
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.kb.library import _UNTRUSTED_PREFIX, _make_chunks
from app.kb.locate import locate

MD = "# Title\r\n## Review\r\nParagraph.\r\n\r\nNext.\r\n"


def _write(root: Path, md: str) -> tuple[Path, bytes]:
    p = root / "02-Train-Lab" / "01-demo.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    raw = b"\xef\xbb\xbf" + md.encode("utf-8")
    p.write_bytes(raw)
    return p, raw


def _ref(md: str, **over) -> dict:
    chunk = _make_chunks(md, "01-demo.md")[0]
    ref = {"project": "trainlab", "source": "01-demo.md", "section": "Review", "line": 3, "text": _UNTRUSTED_PREFIX + chunk["text"]}
    ref.update(over)
    return ref


def _expect_err(root: Path, ref: dict) -> None:
    try:
        locate(root, ref)
    except ValueError:
        return
    raise AssertionError(f"expected ValueError for {ref}")


def test_locate_crlf_bom_no_writes() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td).resolve()
        p, raw = _write(root, MD)
        res = locate(root, _ref(MD))
        assert isinstance(res["path"], Path) and res["path"] == p
        assert res["sha256"] == hashlib.sha256(raw).hexdigest()
        assert res["old"] == "Paragraph." and res["bom"] is True and res["newline"] == "\r\n"
        assert res["text"] == raw.decode("utf-8-sig") == MD
        assert res["start"] == MD.index("Paragraph.") and res["text"][res["start"]:res["end"]] == res["old"]
        assert p.read_bytes() == raw and list(p.parent.iterdir()) == [p]


def test_locate_rejections() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td).resolve()
        p, _ = _write(root, MD)
        ref = _ref(MD)
        for over in ({"source": "../01-demo.md"}, {"source": "sub/01-demo.md"}, {"source": str(p)}, {"project": "unknown"}, {"line": 2}, {"line": 99}):
            _expect_err(root, _ref(MD, **over))
        _write(root, MD.replace("Paragraph.", "Changed."))
        _expect_err(root, ref)
        dup = "# Title\r\n## Review\r\nParagraph.\r\n\r\n## Review\r\nOther.\r\n"
        _write(root, dup)
        _expect_err(root, _ref(dup))


def main() -> None:
    test_locate_crlf_bom_no_writes()
    test_locate_rejections()
    print('OK: paragraph, BOM, CRLF, path and ambiguity validation')

if __name__ == "__main__":
    main()
