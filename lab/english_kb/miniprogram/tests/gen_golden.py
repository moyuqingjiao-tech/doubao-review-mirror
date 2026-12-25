# -*- coding: utf-8 -*-
"""H3-1 黄金期望生成器。

用**冻结实现**的实际输出生成 miniprogram/tests/golden_expected.json：
    lab/english_kb/reading_explain.py  tokenize / split_sentences（权威，校验方）
禁止手写期望值；禁止客户端与客户端自己的预期互相比较（GPT H3-DESIGN-V1 裁定）。

用法（在任意目录）：
    python lab/english_kb/miniprogram/tests/gen_golden.py
"""
import hashlib
import json
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]  # lab/english_kb
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import reading_explain  # noqa: E402  冻结实现，只读

FROZEN_FILES = ["reading_explain.py", "kb.py", "reading.py"]


def sha256_of(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    cases_doc = json.loads((HERE / "golden_cases.json").read_text(encoding="utf-8"))
    cases = cases_doc["cases"]

    out_cases = []
    for case in cases:
        text = case["text"]
        tokens = reading_explain.tokenize(text)
        sentences = reading_explain.split_sentences(text)
        out_cases.append(
            {
                "id": case["id"],
                "text": text,
                "tokens": tokens,
                "sentences": sentences,
            }
        )

    doc = {
        "generated_by": "miniprogram/tests/gen_golden.py",
        "authority": "lab/english_kb/reading_explain.py tokenize / split_sentences",
        "frozen_sha256": {name: sha256_of(ROOT / name) for name in FROZEN_FILES},
        "case_count": len(out_cases),
        "cases": out_cases,
    }

    target = HERE / "golden_expected.json"
    data = json.dumps(doc, ensure_ascii=True, indent=2) + "\n"
    target.write_bytes(data.replace("\r\n", "\n").encode("utf-8"))
    print("golden_expected.json written: cases=%d bytes=%d" % (len(out_cases), len(data)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
