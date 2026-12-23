"""log_split 的测试：覆盖空行、非日期行、小写级别、子串误匹配与句柄释放。"""

import os
import tempfile

from log_split import report, split_by_day

SAMPLE = """2026-12-20 10:00:01 INFO start
2026-12-20 10:00:02 ERROR boom
2026-12-21 09:00:00 WARN slow
2026-12-21 09:00:01 ERROR boom again
"""

DIRTY = """2026-12-20 10:00:01 INFO start
2026-12-20 10:00:02 error lowercase boom
2026-12-20 10:00:03 NOTE this is NOTERROR text

2026-12-21 09:00:00 WARN slow
short line
"""


def _write(tmp, name, content):
    path = os.path.join(tmp, name)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    return path


def test_split_and_count():
    with tempfile.TemporaryDirectory() as tmp:
        src = _write(tmp, "app.log", SAMPLE)
        out = os.path.join(tmp, "out")
        stats, skipped = split_by_day(src, out)

        assert stats["ERROR"] == 2, f"ERROR 应为 2，实际 {stats}"
        assert stats["WARN"] == 1, f"WARN 应为 1，实际 {stats}"
        assert stats["INFO"] == 1, f"INFO 应为 1，实际 {stats}"
        assert skipped == 0, f"规整样本不应跳过任何行，实际 {skipped}"

        names = sorted(os.listdir(out))
        assert names == ["20261220.log", "20261221.log"], f"按天切分不符：{names}"


def test_dirty_lines_skipped_not_crashing():
    with tempfile.TemporaryDirectory() as tmp:
        src = _write(tmp, "dirty.log", DIRTY)
        out = os.path.join(tmp, "out")
        stats, skipped = split_by_day(src, out)  # 旧实现会在这里 OSError

        assert skipped == 2, f"空行与 short line 应被跳过，实际 {skipped}"
        names = sorted(os.listdir(out))
        assert names == ["20261220.log", "20261221.log"], f"不应产生怪异文件名：{names}"
        assert not any(n.startswith(".") or n.startswith("\n") for n in names), names


def test_lowercase_level_counted():
    with tempfile.TemporaryDirectory() as tmp:
        src = _write(tmp, "dirty.log", DIRTY)
        stats, _ = split_by_day(src, os.path.join(tmp, "out"))
        assert stats.get("ERROR") == 1, f"小写 error 应计入 ERROR，实际 {stats}"


def test_substring_not_miscounted():
    with tempfile.TemporaryDirectory() as tmp:
        src = _write(tmp, "dirty.log", DIRTY)
        stats, _ = split_by_day(src, os.path.join(tmp, "out"))
        # 该行含 "NOTERROR"，按旧实现的子串匹配会多算 1 次
        assert stats.get("ERROR") == 1, f"NOTERROR 不应计入 ERROR，实际 {stats}"


def test_handles_released():
    with tempfile.TemporaryDirectory() as tmp:
        src = _write(tmp, "app.log", SAMPLE)
        out = os.path.join(tmp, "out")
        split_by_day(src, out)
        # Windows 上句柄未关闭时删除会失败，这一条能抓句柄泄漏
        for name in os.listdir(out):
            os.remove(os.path.join(out, name))


def test_report_stable_order():
    assert report({"WARN": 1, "ERROR": 3, "INFO": 2}) == "ERROR: 3\nWARN: 1\nINFO: 2"
    assert report({"ZZZ": 1, "ERROR": 2}) == "ERROR: 2\nZZZ: 1"


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in tests:
        fn()
    print(f"测试通过（{len(tests)} 项）")
