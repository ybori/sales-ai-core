"""AI ツール（claude / codex のコマンド版）の代わり。テストでだけ使う。

環境変数 FAKE_AI_LOGGED_IN=1 でログイン済み、FAKE_AI_LOG に呼ばれた引数を書く。
"""

import json
import os
import sys

args = sys.argv[1:]
log = os.environ.get("FAKE_AI_LOG")
if log:
    with open(log, "a", encoding="utf-8") as f:
        f.write(json.dumps({"args": args, "cwd": os.getcwd()}, ensure_ascii=False) + "\n")
logged_in = os.environ.get("FAKE_AI_LOGGED_IN") == "1"

if args[:1] == ["--version"]:
    print("9.9.9 (fake)")
elif args[:2] == ["auth", "status"]:
    print(json.dumps({"loggedIn": logged_in}))
elif args[:2] == ["login", "status"]:
    print("Logged in using ChatGPT" if logged_in else "Not logged in")
    sys.exit(0 if logged_in else 1)
elif args[:2] == ["auth", "login"] or args[:1] == ["login"]:
    print("ブラウザを開いています: https://example.com/oauth?state=x")
    print("Paste code here:", flush=True)
    code = sys.stdin.readline().strip()
    print(f"code received: {len(code)} chars")
elif "-p" in args or args[:1] == ["exec"]:
    print("OK")
else:
    print("unknown", args)
    sys.exit(2)
