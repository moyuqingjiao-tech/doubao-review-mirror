"""按天切分日志并统计每级条数（实验样本，验证 GitHub 中转闭环）。

日志格式假定为：YYYY-MM-DD HH:MM:SS LEVEL message
"""

import os
import re
import shutil
import tempfile
from contextlib import ExitStack
from datetime import datetime

LEVELS = ["ERROR", "WARN", "INFO"]
DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\s")


def _valid_day(text):
    """正则只能保证字符形状，这里再用日历校验，挡掉 2026-99-99 这类假日期。"""
    try:
        datetime.strptime(text, "%Y-%m-%d")
        return True
    except ValueError:
        return False


def _level_of(line):
    """按字段位置取级别，避免正文里出现的 ERROR 字样被误计。

    约定第三列是级别；不符合约定格式的行返回 None（不计入任何级别）。
    """
    parts = line.split()
    if len(parts) >= 3:
        candidate = parts[2].upper()
        if candidate in LEVELS:
            return candidate
    return None


def _replace_dir(tmp_dir, out_dir):
    """用 tmp_dir 整体替换 out_dir：旧目录先改名挪开，换好后再删。

    中途失败时旧目录还在（只是改了名），不会出现“删了旧的、新的没换上”的空窗。
    """
    backup = None
    if os.path.exists(out_dir):
        # 备份名不能和已有目录撞车（上次崩溃可能留下同名备份），撞了就往后顺延
        backup = f"{out_dir}.old-{os.getpid()}"
        n = 0
        while os.path.exists(backup):
            n += 1
            backup = f"{out_dir}.old-{os.getpid()}-{n}"
        os.rename(out_dir, backup)
    try:
        os.rename(tmp_dir, out_dir)
    except OSError:
        if backup:
            os.rename(backup, out_dir)
        raise
    if backup:
        shutil.rmtree(backup, ignore_errors=True)


def split_by_day(src_path, out_dir, date_prefix=False):
    """按行首日期切分写入 out_dir，返回 (各级统计, 被跳过的行数)。

    先写到同级的临时目录，全部成功后再整体替换 out_dir：
    重复运行不会残留上一次的日期文件，中途失败也不会破坏原有内容。
    """
    stats = {}
    skipped = 0
    handles = {}
    out_dir = os.path.abspath(out_dir)
    parent = os.path.dirname(out_dir)
    if not parent or parent == out_dir:
        raise ValueError(f"输出目录不能是根目录: {out_dir}")
    os.makedirs(parent, exist_ok=True)

    tmp_dir = tempfile.mkdtemp(prefix=".logsplit-", dir=parent)
    try:
        with ExitStack() as stack:
            with open(src_path, "r", encoding="utf-8") as source:
                for line in source:
                    match = DATE_RE.match(line)
                    if not match or not _valid_day(match.group(1)):
                        skipped += 1
                        continue
                    day = match.group(1)
                    if day not in handles:
                        name = f"{day}.log" if date_prefix else f"{day.replace('-', '')}.log"
                        handles[day] = stack.enter_context(
                            open(os.path.join(tmp_dir, name), "w", encoding="utf-8")
                        )
                    handles[day].write(line)

                    level = _level_of(line)
                    if level:
                        stats[level] = stats.get(level, 0) + 1

        _replace_dir(tmp_dir, out_dir)
        tmp_dir = None  # 已改名成正式目录，不再清理
    finally:
        if tmp_dir:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    return stats, skipped


def report(stats):
    """按 LEVELS 固定顺序输出，未列出的级别按字典序排在后面，保证输出稳定。"""
    order = {level: i for i, level in enumerate(LEVELS)}
    keys = sorted(stats, key=lambda k: (order.get(k, len(LEVELS)), k))
    return "\n".join(f"{k}: {stats[k]}" for k in keys)


def main():
    import sys

    if len(sys.argv) < 3:
        print("用法: python log_split.py <日志文件> <输出目录>")
        return 2
    stats, skipped = split_by_day(sys.argv[1], sys.argv[2])
    print(report(stats))
    if skipped:
        print(f"（跳过 {skipped} 行格式不符的内容）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
