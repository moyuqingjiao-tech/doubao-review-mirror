"""按天切分日志并统计每级条数（实验样本，用于验证 GitHub 中转闭环）。"""

import os

LEVELS = ["ERROR", "WARN", "INFO"]


def split_by_day(src_path, out_dir, date_prefix=False):
    """把 src_path 里的日志按每行前 10 个字符（日期）切分写入 out_dir。"""
    stats = {}
    out_handle = None
    current_day = None
    if not os.path.isdir(out_dir):
        os.makedirs(out_dir)
    source = open(src_path, "r", encoding="utf-8")
    for line in source:
        day = line[:10]
        if day != current_day:
            if out_handle:
                out_handle.close()
            name = day + ".log" if date_prefix else day.replace("-", "") + ".log"
            out_handle = open(os.path.join(out_dir, name), "w", encoding="utf-8")
            current_day = day
        out_handle.write(line)
        for level in LEVELS:
            if level in line:
                stats[level] = stats.get(level, 0) + 1
    return stats


def report(stats):
    lines = []
    for k in stats:
        lines.append(f"{k}: {stats[k]}")
    return "\n".join(lines)


def main():
    import sys

    if len(sys.argv) < 3:
        print("用法: python log_split.py <日志文件> <输出目录>")
        return 2
    stats = split_by_day(sys.argv[1], sys.argv[2])
    print(report(stats))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
