"""Presse-papiers universel : lecture/écriture système avec anti-écho."""

from __future__ import annotations

import asyncio
import logging

from . import system

log = logging.getLogger("orbit.clipboard")


class ClipboardWatcher:
    """Surveille le presse-papiers local et prévient en cas de changement.

    Le presse-papiers d'un OS n'émet pas d'événement portable : on interroge
    donc l'outil natif (`pbpaste`, PowerShell, `wl-paste`, `xclip`) à intervalle
    court, en gardant en mémoire la dernière valeur connue pour éviter les
    boucles de synchronisation.
    """

    def __init__(self, on_change, interval_ms: int = 800):
        self.on_change = on_change
        self.interval = max(200, int(interval_ms)) / 1000.0
        self._last_value: str | None = None
        self._last_applied: str | None = None
        self._task: asyncio.Task | None = None
        self._running = False
        self.available = system.clipboard_backend() is not None
        self.paused = False

    async def start(self) -> None:
        if not self.available:
            log.warning("presse-papiers système indisponible : mode manuel uniquement")
            return
        self._running = True
        self._last_value = await self._read()
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None

    async def _read(self) -> str | None:
        return await asyncio.to_thread(system.clipboard_get_text)

    async def _loop(self) -> None:
        while self._running:
            await asyncio.sleep(self.interval)
            if self.paused:
                continue
            try:
                value = await self._read()
            except Exception:  # pragma: no cover - défensif
                continue
            if value is None or value == self._last_value:
                continue
            self._last_value = value
            if value == self._last_applied:
                continue
            if not value.strip():
                continue
            try:
                await self.on_change(value)
            except Exception as exc:  # pragma: no cover
                log.debug("échec propagation presse-papiers: %s", exc)

    async def apply(self, text: str) -> bool:
        """Écrit une valeur reçue sans la renvoyer aux autres appareils."""
        self._last_value = text
        self._last_applied = text
        return await asyncio.to_thread(system.clipboard_set_text, text)

    def note(self, text: str) -> None:
        """Mémorise une valeur envoyée localement (évite le doublon)."""
        self._last_value = text
