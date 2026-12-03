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
    # FAKE_AI_LIMIT_TOOL=codex なら、Codex（exec）だけが利用枠の上限で止まる
    this_tool = "claude" if "stream-json" in args else "codex"
    if os.environ.get("FAKE_AI_LIMIT_TOOL") == this_tool:
        mode = "limit"

    def reply(text: str) -> None:
        if "stream-json" in args:
            out = [
                {"type": "system", "subtype": "init", "session_id": "fake-help-1"},
                {"type": "result", "subtype": "success", "is_error": False, "result": text},
            ]
        else:
            out = [
                {"type": "thread.started", "thread_id": "fake-help-1"},
                {"type": "item.completed", "item": {"type": "agent_message", "text": text}},
            ]
        for e in out:
            print(json.dumps(e, ensure_ascii=False), flush=True)
        sys.exit(0)

    if "「実行する」と決めました" in prompt:
        reply("文面の型を3つ保存しました（営業ロジック v2）。")
    if "右下にある「AI」の窓" in prompt:
        # 右下の AI：読むだけで答える。保存を頼まれたら、確かめる
        if "保存して" in prompt.rsplit("利用者の言葉：", 1)[-1]:
            reply(
                "次の作業をします。よろしければ「この内容で実行する」を押してください。\n"
                '<<<実行\n{"do": "さきほどの3案を、文面の型として保存する"}\n実行>>>'
            )
        reply("案は3つです。\n1. 短く挨拶する案\n2. 実績から入る案\n3. 質問で始める案")
    if "一緒に決める係" in prompt:
        # 営業の設定を会話で決める：段階に合わせた案を返す。人が直した欄を受け取ったら、そう答える
        if "今の段階：自社のこと" in prompt:
            proposal = {
                "business": {
                    "value": "中小企業向けの研修をしています。",
                    "from": "ai",
                    "why": "ひとことを文章にしました",
                },
                "services": {"value": ["新人研修（1日 3万円〜）"], "from": "you"},
                "results": {"value": "", "from": "ask", "why": "実績は言われたものだけ"},
                "choices": ["実績はない", "年間120社"],
            }
        elif "今の段階：狙う相手" in prompt:
            proposal = {
                "categories": "school: 新卒を採る会社",
                "regions": "東京都、神奈川県",
                "want": "新卒の採用ページがある",
                "exclude": "同業の研修会社",
            }
        elif "今の段階：探し方" in prompt:
            proposal = {
                "instagram": "優先",
                "references": "https://www.instagram.com/sample_training/",
                "sources": "人事向けポータルの掲載一覧",
                "signals": "新卒の求人を出している",
                "cutoffs": "上場企業",
            }
        elif "もっと短く" in prompt.rsplit("利用者の言葉：", 1)[-1]:
            proposal = {
                "template": {
                    "value": "{{company}} ご担当者様\n\n短いご案内です。",
                    "from": "ai",
                    "why": "本文を半分にしました",
                },
            }
        else:
            proposal = {
                "template": "{{company}} ご担当者様\n\n研修のご案内です。",
                "signature": "研修事業部",
            }
        reply = "案を右に入れました。"
        if "画面から次の欄を直しました" in prompt:
            reply = "直した内容を受け取りました。" + reply
        text = reply + "\n<<<提案\n" + json.dumps(proposal, ensure_ascii=False) + "\n提案>>>"
        if "stream-json" in args:
            out = [
                {"type": "system", "subtype": "init", "session_id": "fake-session-1"},
                {"type": "result", "subtype": "success", "is_error": False, "result": text},
            ]
        else:
            out = [
                {"type": "thread.started", "thread_id": "fake-thread-1"},
                {"type": "item.completed", "item": {"type": "agent_message", "text": text}},
            ]
        for e in out:
            print(json.dumps(e, ensure_ascii=False), flush=True)
        sys.exit(0)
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
    if args[:1] == ["exec"]:
        # Codex 0.172 以降：端末につながっていないと、入力の終わりまで読んでから動く
        print("Reading additional input from stdin...", flush=True)
        sys.stdin.read()
    print("OK")
else:
    print("unknown", args)
    sys.exit(2)
