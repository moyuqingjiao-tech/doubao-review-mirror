"""log_split 的测试：覆盖空行、非日期行、假日期、小写级别、正文误匹配、句柄释放。"""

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
2026-99-99 10:00:00 ERROR fake date

2026-12-21 09:00:00 WARN slow
short line
2026-12-21 09:00:02 INFO body mentions ERROR but level is INFO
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
        assert skipped == 0, f"规整样本不应跳过，实际 {skipped}"
        assert sorted(os.listdir(out)) == ["20261220.log", "20261221.log"]


def test_dirty_lines_skipped_not_crashing():
    with tempfile.TemporaryDirectory() as tmp:
        src = _write(tmp, "dirty.log", DIRTY)
        out = os.path.join(tmp, "out")
        stats, skipped = split_by_day(src, out)  # 旧实现会在空行处 OSError

        assert skipped == 3, f"空行 / short line / 假日期 应跳过 3 行，实际 {skipped}"
        names = sorted(os.listdir(out))
        assert names == ["20261220.log", "20261221.log"], f"不应产生怪异文件名：{names}"


def test_lowercase_level_counted():
    with tempfile.TemporaryDirectory() as tmp:
        src = _write(tmp, "dirty.log", DIRTY)
        stats, _ = split_by_day(src, os.path.join(tmp, "out"))
        assert stats.get("ERROR") == 1, f"小写 error 应计入 ERROR，实际 {stats}"


def test_body_keyword_not_miscounted():
    with tempfile.TemporaryDirectory() as tmp:
        src = _write(tmp, "dirty.log", DIRTY)
        stats, _ = split_by_day(src, os.path.join(tmp, "out"))
        # 该行级别是 INFO，正文里出现 ERROR 不应让它变成 ERROR
        assert stats.get("INFO") == 2, f"INFO 应为 2（start 行 + 正文含 ERROR 那行），实际 {stats}"
        assert stats.get("ERROR") == 1, f"ERROR 只应有 1 条，实际 {stats}"


def test_fake_date_rejected():
    with tempfile.TemporaryDirectory() as tmp:
        src = _write(tmp, "fake.log", "2026-99-99 10:00:00 ERROR x\n2026-02-30 10:00:00 ERROR y\n2026-12-20 10:00:00 ERROR z\n")
        out = os.path.join(tmp, "out")
        stats, skipped = split_by_day(src, out)
        assert skipped == 2, f"假日期应跳过 2 行，实际 {skipped}"
        assert sorted(os.listdir(out)) == ["20261220.log"], os.listdir(out)


def test_handles_released():
    with tempfile.TemporaryDirectory() as tmp:
        src = _write(tmp, "app.log", SAMPLE)
        out = os.path.join(tmp, "out")
        split_by_day(src, out)
        for name in os.listdir(out):
            os.remove(os.path.join(out, name))  # Windows 上句柄未关会失败


def test_report_stable_order():
    assert report({"WARN": 1, "ERROR": 3, "INFO": 2}) == "ERROR: 3\nWARN: 1\nINFO: 2"
    assert report({"ZZZ": 1, "ERROR": 2}) == "ERROR: 2\nZZZ: 1"


def test_rerun_leaves_no_stale_files():
    """第二次运行的输入没有 12-20，输出目录里旧的 20261220.log 必须消失。"""
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "out")
        split_by_day(_write(tmp, "day1.log", SAMPLE), out)
        assert "20261220.log" in os.listdir(out)

        split_by_day(
            _write(tmp, "day2.log", "2026-12-22 08:00:00 ERROR only new day\n"),
            out,
        )
        assert sorted(os.listdir(out)) == ["20261222.log"], os.listdir(out)
        assert not any(n.startswith(".logsplit-") for n in os.listdir(tmp)), "临时目录应清理干净"


def test_failure_keeps_previous_output():
    """源文件不存在时直接报错，原有输出目录不能被破坏，也不能留临时目录。"""
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "out")
        split_by_day(_write(tmp, "day1.log", SAMPLE), out)
        before = sorted(os.listdir(out))

        try:
            split_by_day(os.path.join(tmp, "missing.log"), out)
        except OSError:
            pass
        else:
            raise AssertionError("源文件不存在时应抛 OSError")

        assert sorted(os.listdir(out)) == before, f"原有输出被破坏：{os.listdir(out)}"
        assert not any(n.startswith(".logsplit-") for n in os.listdir(tmp)), "临时目录应清理干净"


def test_backup_name_collision_handled():
    """上次崩溃留下的同名备份目录不应挡住这次的替换。"""
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "out")
        split_by_day(_write(tmp, "day1.log", SAMPLE), out)
        os.makedirs(f"{out}.old-{os.getpid()}")  # 伪造同名遗留备份

        split_by_day(_write(tmp, "day2.log", "2026-12-23 07:00:00 INFO x\n"), out)
        assert sorted(os.listdir(out)) == ["20261223.log"], os.listdir(out)


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in tests:
        fn()
    print(f"测试通过（{len(tests)} 项）")
