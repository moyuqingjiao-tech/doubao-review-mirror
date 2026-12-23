"""log_split 的测试：只用规整样本，所以缺陷不会暴露。"""

import os
import tempfile

from log_split import report, split_by_day

SAMPLE = """2026-12-20 10:00:01 INFO start
2026-12-20 10:00:02 ERROR boom
2026-12-21 09:00:00 WARN slow
2026-12-21 09:00:01 ERROR boom again
"""


def test_split_and_count():
    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, "app.log")
        with open(src, "w", encoding="utf-8") as f:
            f.write(SAMPLE)
        out = os.path.join(tmp, "out")
        stats = split_by_day(src, out)

        assert stats["ERROR"] == 2, f"ERROR 应为 2，实际 {stats}"
        assert stats["WARN"] == 1, f"WARN 应为 1，实际 {stats}"
        assert stats["INFO"] == 1, f"INFO 应为 1，实际 {stats}"

        names = sorted(os.listdir(out))
        assert names == ["20261220.log", "20261221.log"], f"按天切分不符：{names}"


def test_report_format():
    assert report({"ERROR": 3, "WARN": 1}) == "ERROR: 3\nWARN: 1"


if __name__ == "__main__":
    test_split_and_count()
    test_report_format()
    print("测试通过（2 项）")
