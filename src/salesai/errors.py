"""全コマンド共通のエラー型。

メッセージはテスター（とAI）が次に何をすればよいか分かる文にする（6章チェックリスト）。
"""

from __future__ import annotations


class SalesAIError(Exception):
    """利用者に見せるエラー。code は機械向け、message と hint は人向け。"""

    exit_code = 1

    def __init__(self, code: str, message: str, hint: str = "", details: object = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.details = details

    def to_dict(self) -> dict[str, object]:
        out: dict[str, object] = {"code": self.code, "message": self.message}
        if self.hint:
            out["hint"] = self.hint
        if self.details is not None:
            out["details"] = self.details
        return out


class ValidationError(SalesAIError):
    """入力が不正。保存せず、直し方を返す。"""

    exit_code = 2


class NotFoundError(SalesAIError):
    exit_code = 3


class StateError(SalesAIError):
    """状態の遷移やルールにより、その操作ができない。"""

    exit_code = 4
