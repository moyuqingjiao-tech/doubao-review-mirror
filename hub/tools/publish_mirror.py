"""把本地一个目录发布到公开审查镜像仓库，并打印可直接发给 AI 的文件链接。

用法：
    python tools/publish_mirror.py <本地目录> [--target 仓库内子目录] [--msg 提交说明] [--keep 保留同目录旧文件]

示例：
    python tools/publish_mirror.py D:\\项目\\src --target proj/src
    python tools/publish_mirror.py D:\\豆包协作\\仓库\\doubao-team-hub\\demo --target demo

设计要点：
- 镜像仓库必须公开，网页版 AI 才能匿名读到；私有库它读不到。
- 只发布要审的代码，别把密钥、.env、数据文件带上去。
- 发布后打印 blob 链接，直接粘给 AI 即可，不消耗附件额度。
"""

import argparse
import os
import shutil
import subprocess
import sys
import time

OWNER = "moyuqingjiao-tech"
REPO = "doubao-review-mirror"
CACHE = os.path.join(os.environ.get("TEMP", "/tmp"), "doubao-review-mirror")
BRANCH = "main"

SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv", "dist", "build", ".idea", ".vscode"}
SKIP_SUFFIX = {".pyc", ".pyo", ".log", ".tmp", ".exe", ".dll", ".zip", ".7z", ".rar"}
SKIP_FILES = {".env", ".env.local", "id_rsa", "id_ed25519", "credentials.json", "secrets.json"}


def run(args, cwd=None, check=True, retries=1, delay=3):
    last = None
    for attempt in range(retries):
        p = subprocess.run(args, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if p.returncode == 0:
            return p
        last = p
        if attempt + 1 < retries:
            time.sleep(delay)
    if check:
        raise RuntimeError(f"{' '.join(args)} 失败:\n{last.stdout}\n{last.stderr}")
    return last


def prepare_cache():
    if os.path.isdir(os.path.join(CACHE, ".git")):
        run(["git", "-C", CACHE, "fetch", "origin", BRANCH], retries=3, delay=3)
        run(["git", "-C", CACHE, "reset", "--hard", f"origin/{BRANCH}"])
    else:
        if os.path.isdir(CACHE):
            shutil.rmtree(CACHE, ignore_errors=True)
        run(["git", "clone", f"https://github.com/{OWNER}/{REPO}.git", CACHE], retries=3, delay=3)
    return CACHE


def copy_tree(src, dst):
    copied = []
    for root, dirs, files in os.walk(src):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            if name in SKIP_FILES:
                continue
            if os.path.splitext(name)[1].lower() in SKIP_SUFFIX:
                continue
            full = os.path.join(root, name)
            rel = os.path.relpath(full, src)
            target = os.path.join(dst, rel)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.copy2(full, target)
            copied.append(rel.replace("\\", "/"))
    return sorted(copied)


def main(argv=None):
    ap = argparse.ArgumentParser(description="发布代码到公开审查镜像仓库并输出链接")
    ap.add_argument("source", help="本地目录")
    ap.add_argument("--target", default="", help="仓库内子目录（默认用源目录名）")
    ap.add_argument("--msg", default="", help="提交说明")
    args = ap.parse_args(argv)

    src = os.path.abspath(args.source)
    if not os.path.isdir(src):
        print(f"源目录不存在：{src}")
        return 2

    target = (args.target or os.path.basename(src)).strip("/").replace("\\", "/")
    cache = prepare_cache()
    dst = os.path.join(cache, *target.split("/"))

    # 先清空目标目录，避免半新半旧的混合状态
    if os.path.isdir(dst):
        shutil.rmtree(dst, ignore_errors=True)
    os.makedirs(dst, exist_ok=True)

    try:
        files = copy_tree(src, dst)
    except Exception as exc:
        run(["git", "-C", cache, "reset", "--hard", f"origin/{BRANCH}"], check=False)
        raise RuntimeError(f"复制阶段失败，已回滚缓存到远端状态：{exc}")

    if not files:
        print("没有可发布的文件（全部被过滤规则排除）")
        return 1

    msg = args.msg or f"publish {target}"
    run(["git", "-C", cache, "add", "--all"])
    p = run(["git", "-C", cache, "-c", "user.name=sss", "-c", "user.email=3936892625@qq.com",
             "commit", "-m", msg], check=False)

    if p.returncode != 0:
        print("无变更可提交，直接给出链接。")
    else:
        try:
            run(["git", "-C", cache, "push", "origin", BRANCH], retries=4, delay=4)
        except RuntimeError as exc:
            # 推送失败：撤掉本地提交，保持缓存与远端一致，不留半成品
            run(["git", "-C", cache, "reset", "--hard", f"origin/{BRANCH}"], check=False)
            raise RuntimeError(f"推送失败，已回滚本地提交（远端未受影响）：\n{exc}")

    head = run(["git", "-C", cache, "rev-parse", "HEAD"]).stdout.strip()[:7]
    print(f"已发布 {len(files)} 个文件到 {OWNER}/{REPO}，提交 {head}\n")
    base = f"https://github.com/{OWNER}/{REPO}/blob/{BRANCH}/{target}"
    for rel in files:
        print(f"  {base}/{rel}")
    print(f"\n目录页：https://github.com/{OWNER}/{REPO}/tree/{BRANCH}/{target}")
    print("提示：给 AI 链接时要求它引用被改行的原文，行号不可信，落地前用 tools/find_line.py 反查。")
    return 0


if __name__ == "__main__":
    sys.exit(main())

