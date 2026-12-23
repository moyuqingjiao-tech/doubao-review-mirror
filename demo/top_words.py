"""Top-N 词频统计（团队审查流程演练样本）。"""

import argparse
import re
import sys

# 词项：字母/数字/汉字连续段，允许词内撇号（don't），排除下划线
WORD_RE = re.compile(r"[^\W_]+(?:'[^\W_]+)*", re.UNICODE)


def iter_words(text):
    """逐个产出规范化词项：小写、不含下划线、丢弃孤立撇号。

    契约边界：
    - 大小写归一化用 str.lower()，遵循 Unicode 默认映射（"ẞ" 与 "ß" 视为同一词）。
    - 单行长度决定内存峰值；top_words_stream 逐行处理，超长无换行输入仍会整行进内存。
    """
    for match in WORD_RE.finditer(text.lower()):
        yield match.group(0)


def _top(counts, n):
    if n <= 0:
        return []
    ordered = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    return ordered[:n]


def top_words(text, n=3):
    """一次性统计字符串，返回前 n 个。"""
    if n <= 0:
        return []
    counts = {}
    for word in iter_words(text):
        counts[word] = counts.get(word, 0) + 1
    return _top(counts, n)


def top_words_stream(stream, n=3):
    """流式统计，内存只随词表增长，不随输入体积增长。"""
    if n <= 0:
        return []
    counts = {}
    for line in stream:
        for word in iter_words(line):
            counts[word] = counts.get(word, 0) + 1
    return _top(counts, n)


def main(argv=None):
    parser = argparse.ArgumentParser(description="统计文本词频，输出前 N 个")
    parser.add_argument("-n", type=int, default=3, help="输出前 N 个（默认 3）")
    args = parser.parse_args(argv)
    for word, count in top_words_stream(sys.stdin, args.n):
        print(f"{word}: {count}")


if __name__ == "__main__":
    main()

