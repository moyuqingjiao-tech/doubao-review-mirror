import io
import unittest.mock as mock

from top_words import main, top_words, top_words_stream

TEXT = "apple banana apple cherry apple banana date"


def test_sorting():
    r = top_words(TEXT, 2)
    assert r[0] == ("apple", 3), f"apple 应排第一且为 3 次，实际 {r}"
    assert r[1] == ("banana", 2), f"banana 应排第二，实际 {r}"


def test_non_positive_n():
    assert top_words(TEXT, 0) == [], "n=0 应返回空"
    assert top_words(TEXT, -1) == [], "n<0 应返回空"


def test_case_normalization():
    assert top_words("Apple apple APPLE")[0] == ("apple", 3), "大小写应归一化"


def test_cjk():
    assert top_words("苹果 香蕉 苹果", 1) == [("苹果", 2)], "中文应可统计"


def test_stray_apostrophe():
    assert [w for w, _ in top_words("a ' b", 5)] == ["a", "b"], "孤立撇号不应成为词项"


def test_underscore_excluded():
    assert [w for w, _ in top_words("a ___ b", 5)] == ["a", "b"], "纯下划线不应成为词项"


def test_inner_apostrophe_kept():
    assert top_words("don't don't stop", 1) == [("don't", 2)], "词内撇号应保留"


def test_unicode_case_mapping():
    # 契约：按 Unicode 默认映射归一，"ẞ" 与 "ß" 视为同一词
    assert top_words("ẞ ß straße", 1) == [("ß", 2)], "ẞ 与 ß 应归一为同一词"


def test_stream_matches_string():
    s = top_words_stream(io.StringIO("a b\na b a\nc"), 2)
    assert s == top_words("a b a b a c", 2) == [("a", 3), ("b", 2)], f"流式结果不一致: {s}"


def test_stream_never_reads_all():
    class NoReadAll:
        def __init__(self, text):
            self._it = iter(text.splitlines(keepends=True))

        def __iter__(self):
            return self._it

        def read(self, *a):
            raise AssertionError("不应调用 read()，否则仍是整体载入")

    assert top_words_stream(NoReadAll("x y\nx\n"), 1) == [("x", 2)], "应逐行迭代而非 read()"


def test_cli_n_with_mock():
    buf = io.StringIO()
    with mock.patch("sys.stdin", io.StringIO(TEXT)):
        import contextlib
        with contextlib.redirect_stdout(buf):
            main(["-n", "1"])
    assert buf.getvalue().strip() == "apple: 3", f"-n 1 输出不符: {buf.getvalue()!r}"


def test_long_single_line_documented_bound():
    # 契约：单行超长时整行进内存，但结果仍需正确
    line = "word " * 50000
    assert top_words_stream(io.StringIO(line), 1) == [("word", 50000)]


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
    print(f"全部断言通过（{len(fns)} 个测试函数）")
