"""用原文片段反查真实行号。

网页版 AI 给的行号不可信（实测偏移 +1 / +2 不固定），
所以审查意见落地前，先用它引用的原文片段到这里查真实行号。

用法：
    python tools/find_line.py "改法里引用的原文片段" demo/top_words.py
    python tools/find_line.py "片段" demo/top_words.py --all
"""

import sys


def find(path, needle, show_all=False):
    with open(path, encoding="utf-8") as f:
        lines = f.read().splitlines()

    hits = [(i, line) for i, line in enumerate(lines, 1) if needle in line]
    if not hits:
        print(f"未找到：{needle!r}（{path}，共 {len(lines)} 行）")
        return 1

    print(f"{path} 共 {len(lines)} 行，命中 {len(hits)} 处：")
    for i, line in hits[: None if show_all else 1]:
        print(f"  第 {i} 行: {line.strip()}")
    if len(hits) > 1 and not show_all:
        print(f"  （另有 {len(hits) - 1} 处命中，加 --all 查看）")
    return 0


def main(argv):
    args = [a for a in argv[1:] if a != "--all"]
    show_all = "--all" in argv
    if len(args) < 2:
        print(__doc__)
        return 2
    return find(args[1], args[0], show_all)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
