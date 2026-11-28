"""テスト用のダミーのメールサーバー（イシュー #9）。

- DummySmtp: 127.0.0.1 に立てる最小限の SMTP。受け取ったメールを messages で検査できる。
- DummyImap: 最小限の IMAP4rev1（LOGIN / SELECT / EXAMINE / UID SEARCH / UID FETCH / LOGOUT）。
  deliver() で受信箱にメールを入れておける。
"""

from __future__ import annotations

import base64
import email
import email.policy
import re
import socket
import socketserver
import threading
from dataclasses import dataclass, field
from email.message import EmailMessage


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@dataclass
class Received:
    mail_from: str
    rcpt_tos: list[str]
    raw: bytes

    @property
    def message(self) -> EmailMessage:
        msg = email.message_from_bytes(self.raw, policy=email.policy.default)
        assert isinstance(msg, EmailMessage)
        return msg


class _SmtpHandler(socketserver.StreamRequestHandler):
    """最小限の SMTP（EHLO / AUTH PLAIN・LOGIN / MAIL / RCPT / DATA / RSET / NOOP / QUIT）。"""

    server: _SmtpTCPServer

    def _send(self, line: str) -> None:
        self.wfile.write(line.encode("utf-8") + b"\r\n")

    def _line(self) -> str | None:
        raw = self.rfile.readline()
        return None if not raw else raw.decode("utf-8", errors="replace").rstrip("\r\n")

    def _check(self, user: str, password: str) -> bool:
        ok = (user, password) == self.server.owner._creds
        if ok:
            self.server.owner.logins.append(user)
        return ok

    def handle(self) -> None:
        self._send("220 DummySmtp ready")
        mail_from = ""
        rcpts: list[str] = []
        while True:
            line = self._line()
            if line is None:
                return
            cmd, _, arg = line.partition(" ")
            cmd = cmd.upper()
            if cmd in ("EHLO", "HELO"):
                if cmd == "EHLO":
                    self._send("250-dummy")
                    if self.server.owner._creds[0] is not None:
                        self._send("250-AUTH PLAIN LOGIN")
                    self._send("250 8BITMIME")
                else:
                    self._send("250 dummy")
            elif cmd == "AUTH":
                self._auth(arg)
            elif cmd == "MAIL":
                mail_from = arg.split(":", 1)[1].strip().strip("<>").split(">")[0]
                rcpts = []
                self._send("250 OK")
            elif cmd == "RCPT":
                rcpts.append(arg.split(":", 1)[1].strip().strip("<>").split(">")[0])
                self._send("250 OK")
            elif cmd == "DATA":
                self._send("354 End data with <CR><LF>.<CR><LF>")
                chunks: list[bytes] = []
                while True:
                    raw = self.rfile.readline()
                    if not raw or raw in (b".\r\n", b".\n"):
                        break
                    if raw.startswith(b".."):
                        raw = raw[1:]
                    chunks.append(raw)
                self.server.owner.messages.append(Received(mail_from, rcpts, b"".join(chunks)))
                self._send("250 OK")
            elif cmd in ("RSET", "NOOP"):
                self._send("250 OK")
            elif cmd == "QUIT":
                self._send("221 Bye")
                return
            else:
                self._send("502 Command not implemented")

    def _auth(self, arg: str) -> None:
        mech, _, initial = arg.partition(" ")
        mech = mech.upper()
        if mech == "PLAIN":
            if not initial:
                self._send("334 ")
                initial = self._line() or ""
            try:
                _, user, password = base64.b64decode(initial).decode().split("\0")
            except ValueError:
                self._send("501 Syntax error")
                return
        elif mech == "LOGIN":
            self._send("334 VXNlcm5hbWU6")
            user = base64.b64decode(self._line() or "").decode()
            self._send("334 UGFzc3dvcmQ6")
            password = base64.b64decode(self._line() or "").decode()
        else:
            self._send("504 Unrecognized authentication type")
            return
        if self._check(user, password):
            self._send("235 Authentication successful")
        else:
            self._send("535 Authentication credentials invalid")


class _SmtpTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, port: int, owner: DummySmtp) -> None:
        self.owner = owner
        super().__init__(("127.0.0.1", port), _SmtpHandler)


class DummySmtp:
    def __init__(self, username: str | None = None, password: str | None = None) -> None:
        self.messages: list[Received] = []
        self.logins: list[str] = []
        self._creds: tuple[str | None, str | None] = (username, password)
        self._server = _SmtpTCPServer(0, self)
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> DummySmtp:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()


@dataclass
class _Mailbox:
    messages: list[tuple[int, bytes]] = field(default_factory=list)
    next_uid: int = 1
    lock: threading.Lock = field(default_factory=threading.Lock)


class _ImapHandler(socketserver.StreamRequestHandler):
    server: _ImapTCPServer

    def _send(self, line: str) -> None:
        self.wfile.write(line.encode("utf-8") + b"\r\n")

    def handle(self) -> None:
        self._send("* OK DummyImap ready")
        authed = False
        while True:
            line = self.rfile.readline()
            if not line:
                return
            text = line.decode("utf-8").rstrip("\r\n")
            tag, _, rest = text.partition(" ")
            cmd, _, args = rest.partition(" ")
            cmd = cmd.upper()
            if cmd == "CAPABILITY":
                self._send("* CAPABILITY IMAP4rev1 AUTH=PLAIN")
                self._send(f"{tag} OK CAPABILITY completed")
            elif cmd == "LOGIN":
                user, pw = [a.strip('"') for a in args.split(" ", 1)]
                if (user, pw) == self.server.creds:
                    authed = True
                    self._send(f"{tag} OK LOGIN completed")
                else:
                    self._send(f"{tag} NO LOGIN failed")
            elif cmd in ("SELECT", "EXAMINE") and authed:
                n = len(self.server.box.messages)
                self._send(f"* {n} EXISTS")
                self._send("* 0 RECENT")
                self._send("* OK [UIDVALIDITY 1] UIDs valid")
                mode = "READ-ONLY" if cmd == "EXAMINE" else "READ-WRITE"
                self._send(f"{tag} OK [{mode}] {cmd} completed")
            elif cmd == "UID" and authed:
                self._uid(tag, args)
            elif cmd == "NOOP":
                self._send(f"{tag} OK NOOP completed")
            elif cmd == "LOGOUT":
                self._send("* BYE logging out")
                self._send(f"{tag} OK LOGOUT completed")
                return
            else:
                self._send(f"{tag} BAD unsupported")

    def _uid(self, tag: str, args: str) -> None:
        sub, _, rest = args.partition(" ")
        sub = sub.upper()
        box = self.server.box
        if sub == "SEARCH":
            m = re.search(r"UID (\d+):\*", rest)
            low = int(m.group(1)) if m else 1
            uids = [u for u, _ in box.messages if u >= low]
            if not uids and box.messages:
                uids = [box.messages[-1][0]]  # IMAP の n:* は最後の1通を必ず含む
            self._send("* SEARCH " + " ".join(str(u) for u in uids))
            self._send(f"{tag} OK SEARCH completed")
        elif sub == "FETCH":
            uid_s, _, _ = rest.partition(" ")
            for seq, (uid, raw) in enumerate(box.messages, start=1):
                if str(uid) == uid_s:
                    self.wfile.write(
                        f"* {seq} FETCH (UID {uid} BODY[] {{{len(raw)}}}\r\n".encode()
                        + raw
                        + b")\r\n"
                    )
            self._send(f"{tag} OK FETCH completed")
        else:
            self._send(f"{tag} BAD unsupported UID command")


class _ImapTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, port: int, creds: tuple[str, str], box: _Mailbox) -> None:
        self.creds = creds
        self.box = box
        super().__init__(("127.0.0.1", port), _ImapHandler)


class DummyImap:
    def __init__(self, username: str, password: str) -> None:
        self.port = free_port()
        self.box = _Mailbox()
        self._server = _ImapTCPServer(self.port, (username, password), self.box)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def deliver(self, raw: bytes | EmailMessage) -> int:
        data = raw.as_bytes() if isinstance(raw, EmailMessage) else raw
        with self.box.lock:
            uid = self.box.next_uid
            self.box.next_uid += 1
            self.box.messages.append((uid, data))
        return uid

    def __enter__(self) -> DummyImap:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()
