"""H2 配对码命令行（虚拟数据验证阶段）。

用法：
  python tools/h_pairing.py issue  --auth-dir <虚拟环境 auth 目录>
  python tools/h_pairing.py revoke --auth-dir <...> --openid <openid>
  python tools/h_pairing.py status --auth-dir <...>

硬约束：配对码明文只输出一次（stdout），不写日志、不作为命令行参数、不落盘明文；
虚拟阶段只允许在带 H_VIRTUAL_DATA_DIR 标记的环境内操作。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import h_auth  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["issue", "revoke", "status"])
    ap.add_argument("--auth-dir", required=True)
    ap.add_argument("--openid", default="")
    args = ap.parse_args()

    auth_dir = Path(args.auth_dir)
    if not (auth_dir.parent / h_auth.VIRTUAL_MARKER).is_file():
        print("拒绝执行：未找到虚拟数据标记，仅允许在虚拟数据环境生成/撤销配对码。", file=sys.stderr)
        return 2

    svc = h_auth.AuthService(auth_dir)
    if args.action == "issue":
        print(svc.issue_pairing_code())
    elif args.action == "revoke":
        if not args.openid:
            print("需要 --openid", file=sys.stderr)
            return 2
        print(json.dumps(svc.revoke_openid(args.openid), ensure_ascii=False))
    else:
        snap = svc.snapshot()
        active_bindings = sum(1 for b in snap["bindings"] if not b["revoked"])
        active_sessions = sum(1 for s in snap["sessions"] if s["revoked_at"] is None)
        print(json.dumps({
            "pairing_codes": snap["pairing_codes"],
            "active_bindings": active_bindings,
            "active_sessions": active_sessions,
        }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
