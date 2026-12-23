"""Telegram interface (v0.5): chat + approval buttons, Amr-only allowlist.

Token and chat id come from env only:
  AGENT_TELEGRAM_TOKEN    (from @BotFather)
  AGENT_TELEGRAM_CHAT_ID  (Amr's numeric chat id; everyone else is ignored)
Setup steps: docs/telegram-setup-ar.md. Long polling; no webhook/port open.
"""
from __future__ import annotations

import json
import os
import urllib.request

from .redact import redact


class TelegramError(RuntimeError):
    pass


class TelegramBot:
    def __init__(self, agent, token: str | None = None,
                 chat_id: str | None = None, transport=None):
        self.agent = agent
        self.token = token if token is not None else os.environ.get("AGENT_TELEGRAM_TOKEN", "")
        self.chat_id = str(chat_id if chat_id is not None
                           else os.environ.get("AGENT_TELEGRAM_CHAT_ID", ""))
        self.transport = transport  # callable(method, payload) -> dict, for tests
        self.offset = 0

    @property
    def configured(self) -> bool:
        return bool(self.token and self.chat_id)

    def status(self) -> dict:
        return {"configured": self.configured,
                "token_present": bool(self.token),
                "allowlist_chat_set": bool(self.chat_id),
                "note": "التوكن ورقم الشات من متغيرات البيئة فقط؛ شوف docs/telegram-setup-ar.md"}

    def _call(self, method: str, payload: dict) -> dict:
        if self.transport is not None:
            return self.transport(method, payload)
        if not self.token:
            raise TelegramError("AGENT_TELEGRAM_TOKEN غير مضبوط في البيئة.")
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{self.token}/{method}",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=35) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            raise TelegramError(redact(f"Telegram {method}: {exc}")) from exc

    def send(self, text: str, approval_id: int | None = None) -> dict:
        payload: dict = {"chat_id": self.chat_id, "text": redact(text)[:4000]}
        if approval_id is not None:
            payload["reply_markup"] = {"inline_keyboard": [[
                {"text": "✅ وافق", "callback_data": f"approve:{approval_id}"},
                {"text": "❌ ارفض", "callback_data": f"reject:{approval_id}"}]]}
        return self._call("sendMessage", payload)

    def handle_update(self, update: dict) -> str | None:
        """Process one update. Returns reply text sent, or None if ignored."""
        callback = update.get("callback_query")
        if callback:
            sender_chat = str(callback.get("message", {}).get("chat", {}).get("id", ""))
            if sender_chat != self.chat_id:
                return None  # allowlist: only Amr
            data = str(callback.get("data", ""))
            self._call("answerCallbackQuery", {"callback_query_id": callback.get("id", "")})
            if ":" in data:
                action, _, raw_id = data.partition(":")
                try:
                    result = self.agent.decide_approval(int(raw_id), action == "approve")
                    reply = result.get("reply", "")
                except Exception as exc:
                    reply = f"خطأ: {redact(exc)}"
                self.send(reply)
                return reply
            return None
        message = update.get("message") or {}
        sender_chat = str(message.get("chat", {}).get("id", ""))
        if sender_chat != self.chat_id:
            return None
        text = str(message.get("text", "")).strip()
        if not text:
            return None
        if text in ("/start", "/help"):
            reply = ("أهلاً يا رئيس، أنا وكيلك. اكتب طلبك عادي، "
                     "و/approvals للموافقات المعلقة، و/briefing لملخص اليوم.")
            self.send(reply)
            return reply
        if text == "/briefing":
            reply = self.agent.scheduler.daily_briefing()
            self.send(reply)
            return reply
        if text == "/approvals":
            pending = self.agent.actions.pending_approvals()
            if not pending:
                self.send("لا موافقات معلقة.")
                return "لا موافقات معلقة."
            for item in pending[:10]:
                self.send(f"موافقة {item['id']}: {item['tool']} {item['args']}",
                          approval_id=int(item["id"]))
            return f"{len(pending)} موافقة معلقة"
        out = self.agent.chat(text)
        reply = out.get("reply", "")
        self.send(reply, approval_id=out.get("pending_approval"))
        return reply

    def poll_once(self, timeout: int = 25) -> int:
        data = self._call("getUpdates", {"offset": self.offset, "timeout": timeout})
        updates = data.get("result", []) if isinstance(data, dict) else []
        for update in updates:
            self.offset = max(self.offset, int(update.get("update_id", 0)) + 1)
            try:
                self.handle_update(update)
            except Exception:
                continue  # one bad update never kills the bot
        return len(updates)

    def run_forever(self) -> None:
        if not self.configured:
            raise TelegramError(
                "Telegram غير مهيأ: اضبط AGENT_TELEGRAM_TOKEN وAGENT_TELEGRAM_CHAT_ID "
                "في البيئة (الخطوات في docs/telegram-setup-ar.md).")
        while True:
            try:
                self.poll_once()
            except TelegramError:
                import time
                time.sleep(5)
