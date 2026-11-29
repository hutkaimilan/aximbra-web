"""Értesítések kifelé: Telegram és/vagy ntfy.sh push. Mindkettő opcionális; hiba esetén csak naplóz."""
from __future__ import annotations

import logging
import time

import httpx

log = logging.getLogger("notify")


class Notifier:
    def __init__(self, telegram_token: str = "", telegram_chat_id: str = "", ntfy_topic: str = ""):
        self.tg_token, self.tg_chat, self.ntfy = telegram_token, telegram_chat_id, ntfy_topic
        self._last: dict[str, float] = {}

    @property
    def enabled(self) -> bool:
        return bool((self.tg_token and self.tg_chat) or self.ntfy)

    async def send(self, text: str, key: str | None = None, min_gap_s: float = 0, urgent: bool = False) -> None:
        if not self.enabled:
            return
        if key and min_gap_s:
            if time.time() - self._last.get(key, 0) < min_gap_s:
                return
            self._last[key] = time.time()
        async with httpx.AsyncClient(timeout=10) as c:
            if self.tg_token and self.tg_chat:
                try:
                    r = await c.post(f"https://api.telegram.org/bot{self.tg_token}/sendMessage",
                                     json={"chat_id": self.tg_chat, "text": text[:4000], "disable_web_page_preview": True})
                    if r.status_code >= 400:
                        log.warning("Telegram hiba: %s", r.status_code)
                except httpx.HTTPError as e:
                    log.warning("Telegram nem elérhető: %s", type(e).__name__)
            if self.ntfy:
                try:
                    r = await c.post(f"https://ntfy.sh/{self.ntfy}", content=text[:3500].encode(),
                                     headers={"Title": "AI Trader", "Priority": "urgent" if urgent else "default"})
                    if r.status_code >= 400:
                        log.warning("ntfy hiba: %s", r.status_code)
                except httpx.HTTPError as e:
                    log.warning("ntfy nem elérhető: %s", type(e).__name__)
