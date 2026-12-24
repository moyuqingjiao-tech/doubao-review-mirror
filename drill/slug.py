"""把标题转成 URL slug（演练样本，故意留 bug）。"""


def slugify(text):
    out = []
    for ch in text.lower():
        if ch.isalnum():
            out.append(ch)
        else:
            out.append("-")
    return "".join(out)
