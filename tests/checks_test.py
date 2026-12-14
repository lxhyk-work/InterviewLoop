import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.checks import flag_summary, unsupported_numbers


def test_comma_numbers():
    res = unsupported_numbers("样本3,109例", ["样本3,107例"])
    assert len(res) == 1 and res[0].replace(",", "") == "3109"
    assert unsupported_numbers("样本3107例", ["样本3,107例"]) == []
    assert unsupported_numbers("样本3,107例", ["样本3107例"]) == []


def test_chinese_punctuation():
    assert unsupported_numbers("样本3,107，测试500例", ["样本3107例", "测试500例"]) == []
    res = unsupported_numbers("第一句3,107，第二句3,109", ["样本3,107例"])
    assert len(res) == 1 and res[0].replace(",", "") == "3109"


def test_percent_and_threshold():
    assert unsupported_numbers("93.40％", ["93.4%"]) == []
    assert unsupported_numbers("≥0.83", ["≤0.83"]) == ["≥0.83"]
    assert unsupported_numbers("2. 解释阈值", []) == []
    ev = ["准确率94.1%，阈值>=0.83"]
    assert unsupported_numbers("准确率94.1%，阈值0.83", ev) == []
    assert len(unsupported_numbers("准确率5.5%，阈值0.8", ev)) == 2


def test_no_evidence():
    assert unsupported_numbers("样本3,107例，提升8.4%", []) == ["3,107", "8.4%"]


def test_multiple_unsupported():
    res = unsupported_numbers("样本3,109例，耗时48小时，准确率98.6%", ["样本3,107例"])
    norms = {x.replace(",", "").rstrip("%") for x in res}
    assert len(res) == 3 and norms == {"3109", "48", "98.6"}


def test_flag_summary():
    summary = {"experiment": "实验共3,107例，错误数3,109例", "question": "基于3,107例，为何98.6%？", "related": "基线3,109例"}
    orig = dict(summary)
    out = flag_summary(summary, ["实验共3,107例，准确率87.3%"])
    assert out is not summary and summary == orig
    assert "3,107" in out["experiment"] and "3,109" not in out["experiment"]
    assert "3,107" in out["question"] and "98.6" not in out["question"]
    assert "待核" in out["related"]


def main():
    for fn in (test_comma_numbers, test_chinese_punctuation, test_percent_and_threshold, test_no_evidence, test_multiple_unsupported, test_flag_summary):
        fn()


if __name__ == "__main__":
    main()
