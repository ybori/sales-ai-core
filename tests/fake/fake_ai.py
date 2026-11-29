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
elif "stream-json" in args or (args[:1] == ["exec"] and "--json" in args):
    # 作業の依頼：依頼文（標準入力）を記録し、作業の出力をまねる
    prompt = sys.stdin.read()
    if log:
        with open(log, "a", encoding="utf-8") as f:
            f.write(json.dumps({"prompt": prompt}, ensure_ascii=False) + "\n")
    mode = os.environ.get("FAKE_AI_MODE", "ok")
    secret = (
        './salesai lead add --data \'{"company": "株式会社サンプル", "email": "info@example.jp"}\''
    )
    if "stream-json" in args:
        events = [
            {"type": "system", "subtype": "init"},
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "name": "Bash",
                            "input": {"command": "./salesai --json lead today"},
                        }
                    ]
                },
            },
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "name": "WebFetch",
                            "input": {"url": "https://example.jp/company"},
                        }
                    ]
                },
            },
            {
                "type": "assistant",
                "message": {
                    "content": [{"type": "tool_use", "name": "Bash", "input": {"command": secret}}]
                },
            },
        ]
        if mode == "limit":
            events.append(
                {
                    "type": "result",
                    "subtype": "error_during_execution",
                    "is_error": True,
                    "result": "Claude AI usage limit reached",
                }
            )
        else:
            events.append(
                {
                    "type": "result",
                    "subtype": "success",
                    "is_error": False,
                    "result": "株式会社サンプルを登録しました",
                }
            )
    else:
        events = [
            {"type": "thread.started"},
            {
                "type": "item.completed",
                "item": {
                    "type": "command_execution",
                    "command": "bash -lc './salesai --json lead today'",
                },
            },
            {"type": "item.completed", "item": {"type": "web_search", "query": "株式会社サンプル"}},
            {"type": "item.completed", "item": {"type": "command_execution", "command": secret}},
        ]
        if mode == "limit":
            events.append(
                {"type": "turn.failed", "error": {"message": "You've hit your usage limit"}}
            )
        else:
            events.append(
                {
                    "type": "item.completed",
                    "item": {"type": "agent_message", "text": "登録しました"},
                }
            )
            events.append({"type": "turn.completed"})
    for e in events:
        print(json.dumps(e, ensure_ascii=False), flush=True)
        if mode == "slow":
            import time

            time.sleep(30)
    sys.exit(1 if mode == "limit" else 0)
elif "-p" in args or args[:1] == ["exec"]:
    print("OK")
else:
    print("unknown", args)
    sys.exit(2)
