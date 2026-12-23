"""按天切分日志并统计每级条数（实验样本，验证 GitHub 中转闭环）。"""

import os
import re
from contextlib import ExitStack

LEVELS = ["ERROR", "WARN", "INFO"]
DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})")
LEVEL_RE = re.compile(r"\b(ERROR|WARN|INFO)\b")


def split_by_day(src_path, out_dir, date_prefix=False):
    """按行首日期切分写入 out_dir，返回 (各级统计, 被跳过的行数)。

    行首必须是 YYYY-MM-DD，否则整行跳过并计入 skipped，不会拿空串去拼文件名。
    """
    stats = {}
    skipped = 0
    handles = {}
    os.makedirs(out_dir, exist_ok=True)

    with ExitStack() as stack:
        with open(src_path, "r", encoding="utf-8") as source:
            for line in source:
                match = DATE_RE.match(line)
                if not match:
                    skipped += 1
                    continue
                day = match.group(1)
                if day not in handles:
                    name = f"{day}.log" if date_prefix else f"{day.replace('-', '')}.log"
                    handles[day] = stack.enter_context(
                        open(os.path.join(out_dir, name), "w", encoding="utf-8")
                    )
                handles[day].write(line)

                found = LEVEL_RE.search(line.upper())
                if found:
                    level = found.group(1)
                    stats[level] = stats.get(level, 0) + 1

    return stats, skipped


def report(stats):
    """按 LEVELS 固定顺序输出，未列出的级别排在后面按字典序，保证输出稳定。"""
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
        print(f"（跳过 {skipped} 行无日期前缀的内容）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
