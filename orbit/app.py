"""Orbit Desktop — l'application native (Tk), sans navigateur.

Une seule fenêtre, trois gestes : le presse-papiers, les fichiers, les appareils.
Le reste (notifications, liens, clavier, invité) tient dans une feuille discrète.

Le moteur (nœud réseau + serveur local) tourne dans un fil dédié, le même que
l'interface web : l'app native n'est qu'une autre vue sur le même nœud.
"""

from __future__ import annotations

import asyncio
import base64
import math
import os
import queue
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog
from tkinter import font as tkfont

from . import control, qr, screen, system
from .config import VERSION, Store
from .httpserver import HttpApp
from .node import Node, human_size
from .updater import UpdateError, Updater
from . import updater

IS_MAC = sys.platform == "darwin"


def _bg_of(widget, fallback: str) -> str:
    try:
        return str(widget.cget("bg"))
    except Exception:
        return fallback


# ---------------------------------------------------------------------------
# Thème
# ---------------------------------------------------------------------------


class Theme:
    """Couleurs et polices : une seule teinte d'accent, des filets, du silence."""

    bg = "#0B0B0E"
    sidebar = "#0E0E12"
    surface = "#131318"
    surface_hi = "#17171E"
    hairline = "#1F1F27"
    text = "#F4F4F7"
    muted = "#8A8A96"
    faint = "#5B5B66"
    accent = "#6E8BFF"
    accent_hi = "#8098FF"
    accent_lo = "#5B78EC"
    green = "#3DDC84"
    orange = "#FFB454"
    red = "#FF6B6B"

    def __init__(self, root: tk.Misc):
        families = set(tkfont.families(root))
        if IS_MAC:
            candidates = [".AppleSystemUIFont", "Helvetica Neue", "Arial"]
        else:
            candidates = ["Segoe UI", "Inter", "Noto Sans", "DejaVu Sans", "Arial"]
        self.ui = next((f for f in candidates if f in families or f.startswith(".")), "TkDefaultFont")
        mono_candidates = ["SF Mono", "Menlo", "Consolas", "DejaVu Sans Mono", "Courier New"]
        self.mono = next((f for f in mono_candidates if f in families), "Courier")

        def font(size: int, weight: str = "normal") -> tkfont.Font:
            return tkfont.Font(root=root, family=self.ui, size=size, weight=weight)

        self.title = font(21, "bold")
        self.section = font(12, "bold")
        self.body = font(12)
        self.body_bold = font(12, "bold")
        self.small = font(10)
        self.tiny = font(9)
        self.button = font(11, "bold")
        self.code = tkfont.Font(root=root, family=self.mono, size=27, weight="bold")
        self.mono_small = tkfont.Font(root=root, family=self.mono, size=9)


# ---------------------------------------------------------------------------
# Petits widgets dessinés (coins arrondis, états de survol)
# ---------------------------------------------------------------------------


def round_rect(canvas: tk.Canvas, x1: float, y1: float, x2: float, y2: float, r: float, **kwargs):
    r = max(0.0, min(r, (x2 - x1) / 2, (y2 - y1) / 2))
    points: list[float] = []
    corners = (
        (x1 + r, y1 + r, 180),
        (x2 - r, y1 + r, 270),
        (x2 - r, y2 - r, 0),
        (x1 + r, y2 - r, 90),
    )
    for cx, cy, start in corners:
        for step in range(7):
            angle = math.radians(start + step * 90 / 6)
            points += [cx + r * math.cos(angle), cy + r * math.sin(angle)]
    return canvas.create_polygon(points, smooth=False, **kwargs)


class Button(tk.Canvas):
    """Bouton plat, coins arrondis, survol doux — pas de relief système."""

    VARIANTS = {
        "primary": (Theme.accent, Theme.accent_hi, "#FFFFFF"),
        "ghost": (Theme.surface_hi, "#22222B", Theme.text),
        "quiet": ("", Theme.surface_hi, Theme.muted),
    }

    def __init__(
        self,
        master,
        theme: Theme,
        text: str,
        command=None,
        variant: str = "ghost",
        font: tkfont.Font | None = None,
        padx: int = 16,
        height: int = 34,
        radius: int = 9,
        width: int | None = None,
        bg: str | None = None,
    ):
        self.theme = theme
        self.bg = bg or _bg_of(master, theme.bg)
        self.text_value = text
        self.command = command
        self.variant = variant
        self.font = font or theme.button
        self.padx = padx
        self.height = height
        self.radius = radius
        measured = self.font.measure(text) + padx * 2
        super().__init__(
            master,
            width=width or measured,
            height=height,
            bg=self.bg,
            highlightthickness=0,
            bd=0,
            cursor="pointinghand" if IS_MAC else "hand2",
        )
        self._hover = False
        self._enabled = True
        self._text_width = self.font.measure(text) + padx * 2
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<Button-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<Configure>", lambda _e: self._draw())
        self._draw()

    # -- rendu ---------------------------------------------------------
    def _draw(self) -> None:
        self.delete("all")
        base, hover, fg = self.VARIANTS[self.variant]
        fill = hover if (self._hover and self._enabled) else base
        if not self._enabled:
            fill = self.theme.surface
            fg = self.theme.faint
        if self.variant == "quiet" and not self._hover:
            fill = self.bg
        width = max(self.winfo_width(), self._text_width, 1)
        round_rect(self, 0, 0, width, self.height, self.radius, fill=fill, outline="")
        self.create_text(width / 2, self.height / 2 + 1, text=self.text_value, fill=fg, font=self.font)

    def set_text(self, text: str) -> None:
        self.text_value = text
        self._text_width = self.font.measure(text) + self.padx * 2
        self.configure(width=max(self._text_width, 1))
        self._draw()

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = enabled
        self._draw()

    def set_variant(self, variant: str) -> None:
        self.variant = variant
        self._draw()

    # -- interactions --------------------------------------------------
    def _on_enter(self, _event=None):
        self._hover = True
        self._draw()

    def _on_leave(self, _event=None):
        self._hover = False
        self._draw()

    def _on_press(self, _event=None):
        if self._enabled and self.variant == "primary":
            width = max(self.winfo_width(), self._text_width, 1)
            self.delete("all")
            round_rect(self, 0, 0, width, self.height, self.radius, fill=self.theme.accent_lo, outline="")
            self.create_text(width / 2, self.height / 2 + 1, text=self.text_value, fill="#fff", font=self.font)

    def _on_release(self, _event=None):
        self._draw()
        if self._enabled and self.command:
            self.command()


class Switch(tk.Canvas):
    """Interrupteur minimal, dessiné."""

    def __init__(self, master, theme: Theme, value: bool = True, command=None, bg: str | None = None):
        self.theme = theme
        self.value = value
        self.command = command
        super().__init__(master, width=40, height=22, bg=bg or _bg_of(master, theme.bg), highlightthickness=0, bd=0,
                         cursor="pointinghand" if IS_MAC else "hand2")
        self.bind("<Button-1>", self._toggle)
        self._draw()

    def _draw(self) -> None:
        self.delete("all")
        track = self.theme.accent if self.value else "#2A2A33"
        round_rect(self, 1, 1, 39, 21, 10, fill=track, outline="")
        cx = 30 if self.value else 10
        self.create_oval(cx - 7, 4, cx + 7, 18, fill="#FFFFFF", outline="")

    def _toggle(self, _event=None):
        self.value = not self.value
        self._draw()
        if self.command:
            self.command(self.value)

    def set(self, value: bool) -> None:
        if value != self.value:
            self.value = value
            self._draw()


class TextBox(tk.Canvas):
    """Zone de texte posée dans une carte arrondie."""

    def __init__(self, master, theme: Theme, height: int = 132, placeholder: str = ""):
        super().__init__(master, bg=theme.bg, highlightthickness=0, bd=0, height=height)
        self.theme = theme
        self.placeholder = placeholder
        self.text = tk.Text(
            self,
            wrap="word",
            bd=0,
            highlightthickness=0,
            bg=theme.surface,
            fg=theme.text,
            insertbackground=theme.accent,
            selectbackground="#2C3550",
            selectforeground=theme.text,
            font=theme.body,
            padx=0,
            pady=0,
            spacing1=2,
            spacing3=4,
            height=4,
        )
        self._window = self.create_window(15, 13, anchor="nw", window=self.text)
        self.bind("<Configure>", self._resize)
        self.text.bind("<FocusIn>", self._focus_in)
        self.text.bind("<FocusOut>", self._focus_out)
        self._show_placeholder()

    # -- placeholder ---------------------------------------------------
    def _show_placeholder(self) -> None:
        if not self.text.get("1.0", "end-1c"):
            self.text.insert("1.0", self.placeholder)
            self.text.configure(fg=self.theme.faint)
            self._placeholder_on = True

    def _focus_in(self, _event=None):
        if getattr(self, "_placeholder_on", False):
            self.text.delete("1.0", "end")
            self.text.configure(fg=self.theme.text)
            self._placeholder_on = False

    def _focus_out(self, _event=None):
        if not self.text.get("1.0", "end-1c").strip():
            self.text.delete("1.0", "end")
            self._show_placeholder()

    def value(self) -> str:
        if getattr(self, "_placeholder_on", False):
            return ""
        return self.text.get("1.0", "end-1c")

    def set_value(self, value: str) -> None:
        self.text.delete("1.0", "end")
        self._placeholder_on = False
        if value:
            self.text.configure(fg=self.theme.text)
            self.text.insert("1.0", value)
        else:
            self._show_placeholder()

    def focus(self) -> None:
        self.text.focus_set()

    # -- dessin --------------------------------------------------------
    def _resize(self, event):
        self.delete("bg")
        round_rect(self, 0, 0, event.width, event.height, 12, fill=self.theme.surface, outline=self.theme.hairline,
                   tags="bg")
        self.tag_lower("bg")
        self.itemconfigure(self._window, width=max(20, event.width - 30), height=max(20, event.height - 24))


class ProgressBar(tk.Canvas):
    def __init__(self, master, theme: Theme, width: int = 220, height: int = 4):
        super().__init__(master, width=width, height=height, bg=_bg_of(master, theme.bg), highlightthickness=0, bd=0)
        self.theme = theme
        self.width_value = width
        self.height_value = height
        self.ratio = 0.0
        self.color = theme.accent
        self.bind("<Configure>", self._on_configure)
        self._draw()

    def _on_configure(self, event) -> None:
        self.width_value = max(1, event.width)
        self.height_value = max(3, event.height)
        self._draw()

    def set(self, ratio: float, color: str | None = None) -> None:
        self.ratio = max(0.0, min(1.0, ratio))
        if color:
            self.color = color
        self._draw()

    def _draw(self) -> None:
        self.delete("all")
        y1, y2 = (self.height_value - 4) / 2, (self.height_value + 4) / 2
        round_rect(self, 0, y1, self.width_value, y2, 2, fill="#22222B", outline="")
        if self.ratio > 0:
            round_rect(self, 0, y1, max(4, self.width_value * self.ratio), y2, 2, fill=self.color, outline="")


# ---------------------------------------------------------------------------
# Moteur en arrière-plan
# ---------------------------------------------------------------------------


class Backend:
    """Nœud Orbit + serveur local, dans un fil dédié avec sa boucle asyncio."""

    def __init__(self, store: Store):
        self.store = store
        self.loop = asyncio.new_event_loop()
        self.node: Node | None = None
        self.http: HttpApp | None = None
        self._snapshot: dict = {}
        self._lock = threading.Lock()
        self.events: "queue.Queue[dict]" = queue.Queue()
        self._thread = threading.Thread(target=self._run, name="orbit-backend", daemon=True)
        self._stop: asyncio.Event | None = None
        self.updater: Updater | None = None
        self.update: dict = {"checked": False, "available": False, "progress": None}
        self.ready = threading.Event()

    def start(self) -> None:
        self._thread.start()
        self.ready.wait(timeout=15)

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        try:
            self.loop.run_until_complete(self._main())
        except Exception:  # pragma: no cover - défensif
            import traceback

            traceback.print_exc()
            self.ready.set()

    async def _main(self) -> None:
        self.node = Node(self.store)
        self.http = HttpApp(self.store, self.node, updates=self._update_hooks())
        try:
            await self.node.start()
            await self.http.start()
        except OSError:
            # Un autre Orbit occupe déjà les ports : on décale jusqu'à en trouver des libres.
            base_port, base_ui, base_disc = self.store.port, self.store.ui_port, self.store.discovery_port
            for offset in range(1, 40):
                self.store.override(
                    port=base_port + offset,
                    ui_port=base_ui + offset,
                    discovery_port=base_disc + offset,
                )
                self.node = Node(self.store)
                self.http = HttpApp(self.store, self.node, updates=self._update_hooks())
                try:
                    await self.node.start()
                    await self.http.start()
                    break
                except OSError:
                    continue
            else:
                raise
        self._stop = asyncio.Event()
        self.updater = Updater(self.store)
        self._events = self.node.subscribe()
        asyncio.create_task(self._pump_events())
        asyncio.create_task(self._pump_snapshots())
        asyncio.create_task(self._update_loop())
        self.ready.set()
        await self._stop.wait()
        await self.http.stop()
        await self.node.stop()
        self.loop.stop()

    async def _pump_events(self) -> None:
        while True:
            event = await self._events.get()
            self.events.put(event)

    async def _pump_snapshots(self) -> None:
        while True:
            snapshot = self.node.state()
            with self._lock:
                self._snapshot = snapshot
            await asyncio.sleep(0.9)

    def _update_hooks(self) -> dict:
        return {
            "state": self.update_state,
            "check": self.check_updates,
            "install": self.install_update,
        }

    async def _update_loop(self) -> None:
        """Vérifie les mises à jour au démarrage, puis toutes les six heures."""
        await asyncio.sleep(5)
        while True:
            try:
                if self.store.settings.get("check_updates", True) and self.updater.configured():
                    await self.check_updates()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # pragma: no cover - défensif
                self.update = {"checked": True, "available": False, "error": str(exc)}
            await asyncio.sleep(6 * 3600)

    async def check_updates(self) -> dict:
        result = await asyncio.to_thread(self.updater.check)
        self.update = {
            "checked": True,
            "available": result.available,
            "version": result.version,
            "current": result.current,
            "notes": result.notes,
            "error": "" if result.ok else result.error,
            "at": time.time(),
        }
        return dict(self.update)

    def _progress(self, ratio: float, done: int) -> None:
        last = self.update.get("progress") or 0.0
        if ratio - last < 0.01 and ratio < 1.0:
            return
        self.update = {**self.update, "progress": ratio, "downloaded": done, "installing": True}

    async def install_update(self) -> dict:
        if not self.updater:
            raise UpdateError("système de mise à jour indisponible")
        self.update = {**self.update, "installing": True, "progress": 0.0}
        result = await asyncio.to_thread(self.updater.check)
        if not result.ok or not result.available or not result.asset:
            raise UpdateError(result.error or "aucune mise à jour disponible")
        archive = await asyncio.to_thread(self.updater.download, result.asset, self._progress)
        staged = await asyncio.to_thread(self.updater.stage, archive, result.version)
        outcome = await asyncio.to_thread(
            self.updater.install, staged, True, os.getpid()
        )
        self.update = {**self.update, "installing": False, "ready": True, "version": result.version}
        return outcome

    def update_state(self) -> dict:
        return dict(self.update)

    # -- partage d'écran et contrôle -----------------------------------
    async def request_screen(self, peer_id: str, with_control: bool = False,
                             with_audio: bool = False, max_width: int | None = None) -> dict:
        return await self.node.request_screen(peer_id, with_control, with_audio, max_width)

    async def answer_screen(self, accept: bool, with_control: bool = False,
                            with_audio: bool = False) -> dict:
        return await self.node.answer_screen(accept, with_control, with_audio)

    async def stop_screen(self) -> dict:
        return await self.node.stop_screen()

    async def send_control(self, action: str, payload: dict | None = None) -> dict:
        return await self.node.send_control(action, payload)

    # -- android sans fil ----------------------------------------------
    async def android_discover(self) -> dict:
        return await self.node.android_discover()

    async def android_pair(self, address: str, code: str) -> dict:
        return await self.node.android_pair(address, code)

    async def android_connect(self, address: str) -> dict:
        return await self.node.android_connect(address)

    async def android_disconnect(self, peer_id: str) -> dict:
        return await self.node.android_disconnect(peer_id)

    async def android_forget(self, peer_id: str) -> dict:
        return await self.node.android_forget(peer_id)

    # -- Orbit Cast (application Android, sans ADB) --------------------
    async def cast_scan(self) -> dict:
        return await self.node.cast_scan()

    async def cast_connect(self, host: str, code: str) -> dict:
        return await self.node.cast_connect(host, code)

    def screen_state(self) -> dict:
        return self.node.screen_view() if self.node else {"active": False}

    def latest_frame(self) -> bytes | None:
        return self.node.latest_frame() if self.node else None

    # -- API pour l'interface -----------------------------------------
    def snapshot(self) -> dict:
        with self._lock:
            return self._snapshot

    def submit(self, coroutine):
        return asyncio.run_coroutine_threadsafe(coroutine, self.loop)

    def stop(self) -> None:
        if self._stop:
            self.loop.call_soon_threadsafe(self._stop.set)


# ---------------------------------------------------------------------------
# Fenêtre principale
# ---------------------------------------------------------------------------


class OrbitApp:
    def __init__(self, store: Store, geometry: str | None = None, dump_geometry: str | None = None,
                 demo_dialogs: str | None = None, demo_screen: str | None = None,
                 view: str | None = None):
        self.store = store
        self._dump_path = dump_geometry
        self._demo_dialogs = demo_dialogs
        self._demo_screen = demo_screen
        self._initial_view = view
        self._demo_active = False
        self.backend = Backend(store)
        self.pending: "queue.Queue" = queue.Queue()
        self.root = tk.Tk()
        self.theme = Theme(self.root)
        self.root.title("Orbit")
        self.root.configure(bg=self.theme.bg)
        self.root.geometry(geometry or store.settings.get("window_geometry") or "1020x680")
        self.root.minsize(880, 600)
        try:
            self.root.tk.call("tk", "appname", "Orbit")
        except tk.TclError:
            pass

        self.backend.start()
        self.selected_peer: str | None = None
        self.pairing_peer: str | None = None
        self._update_text = ""
        self._dialogs: dict[str, tk.Toplevel] = {}
        self._last_key = None
        self._build()
        self.root.protocol("WM_DELETE_WINDOW", self._close)
        self.root.after(120, self._tick)

    # ------------------------------------------------------------------
    # Construction
    # ------------------------------------------------------------------
    def _build(self) -> None:
        theme = self.theme
        self.sidebar = tk.Frame(self.root, bg=theme.sidebar, width=286)
        self.sidebar.pack(side="left", fill="y")
        self.sidebar.pack_propagate(False)
        tk.Frame(self.root, bg=theme.hairline, width=1).pack(side="left", fill="y")
        self.main = tk.Frame(self.root, bg=theme.bg)
        self.main.pack(side="left", fill="both", expand=True)

        self._build_sidebar()
        self._build_main()
        self._refresh_device_list(self.backend.snapshot())

    # -- barre latérale -----------------------------------------------
    def _build_sidebar(self) -> None:
        theme = self.theme
        top = tk.Frame(self.sidebar, bg=theme.sidebar)
        top.pack(fill="x", padx=22, pady=(24, 18))

        mark = tk.Canvas(top, width=30, height=30, bg=theme.sidebar, highlightthickness=0, bd=0)
        mark.pack(side="left")
        _draw_mark(mark, theme)

        names = tk.Frame(top, bg=theme.sidebar)
        names.pack(side="left", padx=(10, 0))
        tk.Label(names, text="Orbit", bg=theme.sidebar, fg=theme.text, font=theme.section).pack(anchor="w")
        tk.Label(names, text="Continuité locale", bg=theme.sidebar, fg=theme.faint, font=theme.tiny).pack(anchor="w")

        nav = tk.Frame(self.sidebar, bg=theme.sidebar)
        nav.pack(fill="x", padx=14, pady=(0, 14))
        self.nav_labels: dict[str, tk.Label] = {}
        for key, label in (("clip", "Presse-papiers & fichiers"), ("screen", "Écran & contrôle")):
            item = tk.Label(
                nav,
                text=label,
                bg=theme.sidebar,
                fg=theme.muted,
                font=theme.small,
                anchor="w",
                padx=8,
                pady=5,
                cursor="pointinghand" if IS_MAC else "hand2",
            )
            item.pack(fill="x")
            item.bind("<Button-1>", lambda _e, k=key: self._switch_view(k))
            self.nav_labels[key] = item

        tk.Label(self.sidebar, text="APPAREILS", bg=theme.sidebar, fg=theme.faint, font=theme.tiny).pack(
            anchor="w", padx=22, pady=(0, 8)
        )

        self.devices_host = tk.Frame(self.sidebar, bg=theme.sidebar)
        self.devices_host.pack(fill="both", expand=True, padx=10)

        bottom = tk.Frame(self.sidebar, bg=theme.sidebar)
        bottom.pack(fill="x", padx=14, pady=(8, 16))
        self.share_banner = tk.Label(bottom, text="", bg=theme.sidebar, fg=theme.red,
                                     font=theme.small, cursor="pointinghand" if IS_MAC else "hand2")
        self.share_banner.pack(anchor="w", padx=8, pady=(0, 4))
        self.share_banner.bind("<Button-1>", lambda _e: self._switch_view("screen"))
        self.update_label = tk.Label(bottom, text="", bg=theme.sidebar, fg=theme.accent,
                                     font=theme.small, cursor="pointinghand" if IS_MAC else "hand2")
        self.update_label.pack(anchor="w", padx=8, pady=(0, 6))
        self.update_label.bind("<Button-1>", lambda _e: self._open_update())
        self.address_label = tk.Label(bottom, text="", bg=theme.sidebar, fg=theme.faint, font=theme.tiny)
        self.address_label.pack(anchor="w", padx=8, pady=(0, 8))
        Button(bottom, theme, "Ajouter un appareil", command=self._open_add, variant="ghost",
               font=theme.small, height=32).pack(fill="x")
        row = tk.Frame(bottom, bg=theme.sidebar)
        row.pack(fill="x", pady=(10, 0))
        Button(row, theme, "Réglages", command=self._open_settings, variant="quiet", font=theme.small,
               height=26).pack(side="left")
        tk.Label(row, text=f"v{VERSION}", bg=theme.sidebar, fg=theme.faint, font=theme.tiny).pack(side="right")

    # -- panneau principal --------------------------------------------
    def _build_main(self) -> None:
        theme = self.theme
        self.views: dict[str, tk.Frame] = {}
        self.clip_view = tk.Frame(self.main, bg=theme.bg)
        self.views["clip"] = self.clip_view
        body = tk.Frame(self.clip_view, bg=theme.bg)
        body.pack(fill="both", expand=True, padx=32, pady=(26, 0))

        header = tk.Frame(body, bg=theme.bg)
        header.pack(fill="x")
        left = tk.Frame(header, bg=theme.bg)
        left.pack(side="left", anchor="w")
        tk.Label(left, text="Presse-papiers", bg=theme.bg, fg=theme.text, font=theme.title).pack(anchor="w")
        tk.Label(
            left,
            text="Ce que tu copies ici apparaît sur tous tes appareils.",
            bg=theme.bg,
            fg=theme.muted,
            font=theme.small,
        ).pack(anchor="w", pady=(2, 0))

        right = tk.Frame(header, bg=theme.bg)
        right.pack(side="right", anchor="n")
        self.sync_switch = Switch(right, theme, value=True, command=self._on_sync_toggle)
        self.sync_switch.pack(side="right")
        self.sync_label = tk.Label(right, text="Synchronisation", bg=theme.bg, fg=theme.muted, font=theme.small)
        self.sync_label.pack(side="right", padx=(0, 10), pady=2)

        self.clipboard_box = TextBox(body, theme, height=150, placeholder="Colle un texte, un lien, un code…")
        self.clipboard_box.pack(fill="both", expand=True, pady=(18, 12))

        actions = tk.Frame(body, bg=theme.bg)
        actions.pack(fill="x")
        Button(actions, theme, "Envoyer sur tous les appareils", command=self._send_clipboard,
               variant="primary", height=36, padx=18).pack(side="left")
        Button(actions, theme, "Récupérer le presse-papiers", command=self._grab_clipboard,
               variant="ghost", height=36).pack(side="left", padx=(8, 0))
        self.clip_hint = tk.Label(actions, text="", bg=theme.bg, fg=theme.faint, font=theme.tiny)
        self.clip_hint.pack(side="right", pady=8)

        tk.Frame(body, bg=theme.hairline, height=1).pack(fill="x", pady=(26, 22))

        files = tk.Frame(body, bg=theme.bg)
        files.pack(fill="x")
        files_head = tk.Frame(files, bg=theme.bg)
        files_head.pack(fill="x")
        tk.Label(files_head, text="Envoyer un fichier", bg=theme.bg, fg=theme.text, font=theme.section).pack(side="left")
        self.file_hint = tk.Label(files_head, text="", bg=theme.bg, fg=theme.faint, font=theme.tiny)
        self.file_hint.pack(side="left", padx=(10, 0), pady=3)

        self.files_row = tk.Frame(files, bg=theme.bg)
        self.files_row.pack(fill="x", pady=(10, 0))
        self.choose_button = Button(self.files_row, theme, "Choisir un fichier…", command=self._pick_file,
                                    variant="ghost", height=34)
        self.choose_button.pack(side="left")
        self.target_button = Button(self.files_row, theme, "Aucun appareil", command=self._open_target_menu,
                                    variant="quiet", height=34, padx=10)
        self.target_button.pack(side="left", padx=(8, 0))
        self.files_hint = tk.Label(files, text="Connecte un appareil pour lui envoyer un fichier.",
                                   bg=theme.bg, fg=theme.faint, font=theme.small, anchor="w")

        self.transfers_host = tk.Frame(body, bg=theme.bg)
        self.transfers_host.pack(fill="x", pady=(14, 0))

        self.recent_host = tk.Frame(body, bg=theme.bg)
        self.recent_host.pack(fill="x", pady=(22, 6))

        footer = tk.Frame(self.clip_view, bg=theme.bg)
        footer.pack(fill="x", padx=32, pady=(10, 18))
        tk.Frame(footer, bg=theme.hairline, height=1).pack(fill="x", pady=(0, 10))
        links = tk.Frame(footer, bg=theme.bg)
        links.pack(fill="x")
        for label, command in (
            ("Notifications", self._open_tools),
            ("Ouvrir un lien", self._open_tools),
            ("Clavier", self._open_tools),
            ("Invité", self._open_guest),
        ):
            Button(links, theme, label, command=command, variant="quiet", font=theme.small, height=22,
                   padx=8).pack(side="left", padx=(0, 2))

        self._build_screen_view()

        self.toast_host = tk.Frame(self.main, bg=theme.bg, height=1)
        self.toast_host.pack(fill="x", side="bottom")
        self._switch_view("clip")

    # ------------------------------------------------------------------
    # Boucle d'interface
    # ------------------------------------------------------------------
    def _tick(self) -> None:
        try:
            self._tick_body()
        except Exception:  # pragma: no cover - ne jamais casser la boucle
            import traceback

            traceback.print_exc()
        finally:
            # pendant un partage, on draine les événements plus souvent : la
            # trame dessinée suit alors le rythme de la capture (~15 i/s).
            active = bool((getattr(self, "screen_state", {}) or {}).get("active"))
            self.root.after(70 if active else 280, self._tick)

    def _tick_body(self) -> None:
        try:
            while True:
                callback = self.pending.get_nowait()
                try:
                    callback()
                except Exception:  # pragma: no cover - défensif
                    pass
        except queue.Empty:
            pass

        while True:
            try:
                event = self.backend.events.get_nowait()
            except queue.Empty:
                break
            self._on_backend_event(event)

        try:
            self._refresh_screen()
        except Exception:  # pragma: no cover - ne jamais casser la boucle
            pass

        self._refresh_update_label()
        snapshot = self.backend.snapshot()
        if snapshot:
            key = (
                tuple((p["id"], p["status"], p.get("battery") and p["battery"].get("percent")) for p in snapshot.get("peers", [])),
                tuple((t["id"], t["status"], t["transferred"]) for t in snapshot.get("transfers", [])[:6]),
                tuple((a["ts"], a["text"]) for a in snapshot.get("activities", [])[:4]),
                snapshot.get("device", {}).get("name"),
            )
            if key != self._last_key:
                self._last_key = key
                self._render(snapshot)

    def _refresh_update_label(self) -> None:
        state = self.backend.update_state()
        progress = state.get("progress")
        if state.get("installing") and progress is not None:
            text = f"Installation… {int((progress or 0) * 100)} %"
        elif state.get("available") and state.get("version"):
            text = f"Mise à jour {state['version']} disponible  ↗"
        elif state.get("ready"):
            text = "Redémarrage…"
        elif state.get("checked") and state.get("error"):
            text = ""
        else:
            text = ""
        if text != self._update_text:
            self._update_text = text
            self.update_label.configure(text=text)


    # -- vue « Écran & contrôle » --------------------------------------
    def _switch_view(self, key: str) -> None:
        self.active_view = key
        for name, frame in self.views.items():
            if name == key:
                frame.pack(fill="both", expand=True, before=self.toast_host)
            else:
                frame.pack_forget()
        for name, label in getattr(self, "nav_labels", {}).items():
            label.configure(fg=self.theme.text if name == key else self.theme.muted)

    def _build_screen_view(self) -> None:
        theme = self.theme
        view = tk.Frame(self.main, bg=theme.bg)
        self.views["screen"] = view

        head = tk.Frame(view, bg=theme.bg)
        head.pack(fill="x", padx=32, pady=(26, 0))
        left = tk.Frame(head, bg=theme.bg)
        left.pack(side="left", anchor="w")
        tk.Label(left, text="Écran", bg=theme.bg, fg=theme.text, font=theme.title).pack(anchor="w")
        tk.Label(
            left,
            text="Regarde l'écran d'un appareil, et pilote-le si l'autre côté l'autorise.",
            bg=theme.bg,
            fg=theme.muted,
            font=theme.small,
        ).pack(anchor="w", pady=(2, 0))
        self.screen_status = tk.Label(head, text="", bg=theme.bg, fg=theme.faint, font=theme.tiny,
                                      anchor="e", justify="right")
        self.screen_status.pack(side="right", anchor="e")

        bar = tk.Frame(view, bg=theme.bg)
        bar.pack(fill="x", padx=32, pady=(16, 0))
        self.screen_peer_button = Button(bar, theme, "Aucun appareil", command=self._open_target_menu,
                                         variant="quiet", height=32, padx=10)
        self.screen_peer_button.pack(side="left")
        self.screen_request_button = Button(bar, theme, "Demander l'écran", command=self._screen_request,
                                            variant="primary", height=32, padx=14)
        self.screen_request_button.pack(side="left", padx=(8, 0))
        Button(bar, theme, "Arrêter", command=self._screen_stop, variant="ghost", height=32).pack(
            side="left", padx=(8, 0)
        )
        Button(bar, theme, "Ajouter un Android", command=self._open_android, variant="quiet",
               height=32, padx=10).pack(side="left", padx=(8, 0))
        Button(bar, theme, "Orbit Cast", command=self._open_cast, variant="quiet",
               height=32, padx=10).pack(side="left", padx=(8, 0))
        right = tk.Frame(bar, bg=theme.bg)
        right.pack(side="right")
        self.screen_control_switch = Switch(right, theme, value=False, command=self._on_control_toggle)
        self.screen_control_switch.pack(side="right")
        self.screen_control_label = tk.Label(right, text="Contrôle", bg=theme.bg, fg=theme.muted,
                                             font=theme.small)
        self.screen_control_label.pack(side="right", padx=(0, 10), pady=2)
        self.screen_audio_switch = Switch(right, theme, value=False)
        self.screen_audio_switch.pack(side="right", padx=(0, 18))
        self.screen_audio_label = tk.Label(right, text="Son", bg=theme.bg, fg=theme.muted,
                                           font=theme.small)
        self.screen_audio_label.pack(side="right", padx=(0, 10), pady=2)

        self.screen_caps = tk.Label(view, text="", bg=theme.bg, fg=theme.faint, font=theme.tiny,
                                    anchor="w", justify="left", wraplength=760)
        self.screen_caps.pack(fill="x", padx=32, pady=(8, 0))
        view.bind("<Configure>", lambda e: self.screen_caps.configure(
            wraplength=max(320, getattr(e, "width", 900) - 80)))

        stage = tk.Frame(view, bg="#0E0F13")
        stage.pack(fill="both", expand=True, padx=32, pady=(14, 0))
        self.screen_canvas = tk.Canvas(stage, bg="#0E0F13", highlightthickness=0, bd=0,
                                       takefocus=1)
        self.screen_canvas.pack(fill="both", expand=True)
        self.screen_canvas.bind("<ButtonPress-1>", lambda e: self._screen_button(e, "left", down=True))
        self.screen_canvas.bind("<B1-Motion>", self._screen_drag)
        self.screen_canvas.bind("<ButtonRelease-1>", lambda e: self._screen_button(e, "left", down=False))
        self.screen_canvas.bind("<ButtonPress-2>", lambda e: self._screen_button(e, "right", down=True))
        self.screen_canvas.bind("<ButtonRelease-2>", lambda e: self._screen_button(e, "right", down=False))
        self.screen_canvas.bind("<ButtonPress-3>", lambda e: self._screen_button(e, "right", down=True))
        self.screen_canvas.bind("<ButtonRelease-3>", lambda e: self._screen_button(e, "right", down=False))
        self.screen_canvas.bind("<Motion>", self._screen_motion)
        self.screen_canvas.bind("<MouseWheel>", self._screen_wheel)
        self.screen_canvas.bind("<Button-4>", lambda _e: self._screen_scroll(1))
        self.screen_canvas.bind("<Button-5>", lambda _e: self._screen_scroll(-1))
        self.screen_canvas.bind("<KeyPress>", self._screen_key)
        self.screen_canvas.bind("<Enter>", lambda _e: self.screen_canvas.focus_set())

        bottom = tk.Frame(view, bg=theme.bg)
        bottom.pack(fill="x", padx=32, pady=(10, 18))
        keys = tk.Frame(bottom, bg=theme.bg)
        keys.pack(fill="x")
        for label, keys_list in (
            ("⏎", ["return"]), ("Tab", ["tab"]), ("Échap", ["escape"]), ("⌫", ["backspace"]),
            ("⌘C", ["cmd", "c"]), ("⌘V", ["cmd", "v"]), ("⌘Tab", ["cmd", "tab"]),
            ("Ctrl+C", ["ctrl", "c"]),
        ):
            Button(keys, theme, label, command=lambda k=keys_list: self._screen_send_key(k),
                   variant="quiet", font=theme.tiny, height=22, padx=7).pack(side="left", padx=(0, 3))
        self.screen_text = tk.Entry(keys, bg=theme.surface, fg=theme.text, insertbackground=theme.text,
                                    bd=0, highlightthickness=1, highlightbackground=theme.hairline,
                                    font=theme.small)
        self.screen_text.pack(side="left", fill="x", expand=True, padx=(8, 0), ipady=4)
        self.screen_text.bind("<Return>", lambda _e: self._screen_send_text())
        self.screen_text.insert(0, "")
        self.screen_hint = tk.Label(bottom, text="", bg=theme.bg, fg=theme.faint, font=theme.tiny,
                                    anchor="w")
        self.screen_hint.pack(fill="x", pady=(6, 0))
        self.screen_canvas.bind("<Configure>", lambda _e: self._draw_frame())
        self.screen_bottom = bottom

        # Barre du téléphone : les touches qu'un Android n'a pas au clavier.
        # Elle n'apparaît que pendant une session Android (ADB ou Orbit Cast).
        self.phone_bar = tk.Frame(view, bg=theme.bg)
        self.phone_buttons = []
        for label, name in (("◀ Retour", "back"), ("● Accueil", "home"),
                            ("■ Récentes", "recents"), ("🔔 Notifs", "notifications")):
            item = Button(self.phone_bar, theme, label, command=lambda n=name: self._phone_key(n),
                          variant="quiet", font=theme.small, height=28, padx=9)
            item.pack(side="left", padx=(0, 4))
            self.phone_buttons.append(item)
        self.phone_text = tk.Entry(
            self.phone_bar, bg=theme.surface, fg=theme.text, insertbackground=theme.text,
            bd=0, highlightthickness=1, highlightbackground=theme.hairline, font=theme.small)
        self.phone_text.pack(side="left", fill="x", expand=True, padx=(8, 6), ipady=3)
        self.phone_text.bind("<Return>", self._phone_send_text)
        self.phone_send = Button(self.phone_bar, theme, "Écrire sur le téléphone",
                                 command=self._phone_send_text, variant="primary",
                                 font=theme.small, height=28, padx=10)
        self.phone_send.pack(side="left")
        self.phone_bar.pack_forget()

        # état local de la vue
        self.screen_frame_seq = -1
        self._drawn_seq = -1
        self._drawn_size = (0, 0)
        self._placeholder_shown = False
        self._photo = None
        self._frame_geom: tuple[float, float, float, float] | None = None
        self._last_move = 0.0
        self._dragging = False
        self._text_buffer = ""
        self._text_job = None

    # -- actions de la vue écran ---------------------------------------
    def _screen_target(self) -> str | None:
        connected = [p for p in self.backend.snapshot().get("peers", []) if p["status"] == "connected"]
        if self.selected_peer and any(p["id"] == self.selected_peer for p in connected):
            return self.selected_peer
        return connected[0]["id"] if connected else None

    def _screen_request_for(self, peer_id: str, control: bool = False) -> None:
        self.selected_peer = peer_id
        self._switch_view("screen")
        if control:
            self.screen_control_switch.set(True)
        self._screen_request()

    def _screen_request(self) -> None:
        peer_id = self._screen_target()
        if not peer_id:
            self.toast("Connecte un appareil d'abord")
            return
        control_wanted = bool(self.screen_control_switch.value)
        audio_wanted = bool(self.screen_audio_switch.value)
        target_peer = next(
            (p for p in self.backend.snapshot().get("peers", []) if p["id"] == peer_id), {}
        )
        is_android = target_peer.get("transport") == "adb"
        self.screen_hint.configure(
            text=("Android : capture et contrôle par ADB, aucun accord à donner sur le téléphone."
                  if is_android else "Demande envoyée, en attente de l'autre appareil…")
        )

        def done(_result) -> None:
            self.screen_hint.configure(text="En attente de la réponse…")

        try:
            canvas_width = max(480, int(self.screen_canvas.winfo_width()))
        except tk.TclError:  # pragma: no cover - fenêtre fermée
            canvas_width = 900
        self._run(self.backend.request_screen(peer_id, control_wanted, audio_wanted, canvas_width), done,
                  lambda error: self.screen_hint.configure(text=f"Refusé : {error}"))

    def _screen_stop(self) -> None:
        self._run(self.backend.stop_screen(), lambda _r: self.screen_hint.configure(text="Partage terminé"))

    def _on_control_toggle(self, value=None) -> None:
        state = self.backend.screen_state()
        if self.screen_control_switch.value and not state.get("control"):
            self.screen_hint.configure(
                text="Le contrôle sera demandé au prochain partage (l'autre appareil doit l'accorder)."
            )

    def _screen_send_key(self, keys_list: list[str]) -> None:
        if not self.backend.screen_state().get("control"):
            self.screen_hint.configure(text="Contrôle non autorisé pour ce partage.")
            return
        self._run(self.backend.send_control("key", {"keys": keys_list}),
                  lambda _r: self.screen_hint.configure(text="Touche envoyée : " + "+".join(keys_list)),
                  lambda error: self.screen_hint.configure(text=error))

    def _phone_key(self, name: str) -> None:
        """Une touche du téléphone : retour, accueil, récentes, notifications."""
        if not self.backend.screen_state().get("control"):
            self.screen_hint.configure(text="Contrôle non autorisé pour ce partage.")
            return
        if name in {"back", "home"}:
            action, payload = name, {}
        else:
            action, payload = "key", {"keys": [name]}
        self._run(self.backend.send_control(action, payload),
                  lambda _r: self.screen_hint.configure(text=f"Touche « {name} » envoyée"),
                  lambda error: self.screen_hint.configure(text=error))

    def _phone_send_text(self, _event=None) -> None:
        """Écrit dans le champ actif du téléphone (ACTION_SET_TEXT)."""
        value = self.phone_text.get()
        if not value:
            return
        if not self.backend.screen_state().get("control"):
            self.screen_hint.configure(text="Contrôle non autorisé pour ce partage.")
            return
        self.phone_text.delete(0, "end")
        self._run(self.backend.send_control("text", {"text": value}),
                  lambda _r: self.screen_hint.configure(
                      text=f"Texte écrit sur le téléphone ({len(value)} caractères)"),
                  lambda error: self.screen_hint.configure(text=error))

    def _screen_send_text(self) -> None:
        text = self.screen_text.get()
        if not text:
            return
        self.screen_text.delete(0, "end")
        if not self.backend.screen_state().get("control"):
            self.screen_hint.configure(text="Contrôle non autorisé pour ce partage.")
            return
        self._run(self.backend.send_control("text", {"text": text}),
                  lambda _r: self.screen_hint.configure(text=f"Texte envoyé ({len(text)} caractères)"),
                  lambda error: self.screen_hint.configure(text=error))

    def _screen_norm(self, event) -> tuple[float, float] | None:
        geom = self._frame_geom
        if not geom:
            return None
        ox, oy, dw, dh = geom
        if dw <= 0 or dh <= 0:
            return None
        nx = (event.x - ox) / dw
        ny = (event.y - oy) / dh
        return (min(1.0, max(0.0, nx)), min(1.0, max(0.0, ny)))

    def _screen_allowed(self) -> bool:
        return bool(self.backend.screen_state().get("control"))

    def _screen_send(self, action: str, payload: dict) -> None:
        if not self._screen_allowed():
            return
        try:
            self.backend.submit(self.backend.send_control(action, payload))
        except Exception:  # pragma: no cover - ne jamais bloquer l'interface
            pass

    def _screen_motion(self, event) -> None:
        now = time.time()
        if now - self._last_move < 0.05:
            return
        norm = self._screen_norm(event)
        if not norm:
            return
        self._last_move = now
        self._screen_send("move", {"x": norm[0], "y": norm[1]})

    def _screen_drag(self, event) -> None:
        norm = self._screen_norm(event)
        if not norm:
            return
        self._screen_send("move", {"x": norm[0], "y": norm[1]})

    def _screen_button(self, event, button: str, down: bool) -> None:
        norm = self._screen_norm(event)
        if not norm:
            return
        self.screen_canvas.focus_set()
        self._screen_send("down" if down else "up", {"x": norm[0], "y": norm[1], "button": button})

    def _screen_wheel(self, event) -> None:
        step = -1 if event.delta > 0 else 1
        self._screen_scroll(step)

    def _screen_scroll(self, amount: int) -> None:
        self._screen_send("scroll", {"amount": int(amount)})

    def _screen_key(self, event) -> str | None:
        if not self._screen_allowed():
            return None
        names = {
            "Return": ["return"], "KP_Enter": ["return"], "Tab": ["tab"], "Escape": ["escape"],
            "BackSpace": ["backspace"], "Delete": ["delete"], "Up": ["up"], "Down": ["down"],
            "Left": ["left"], "Right": ["right"], "Home": ["home"], "End": ["end"],
        }
        if event.keysym in names:
            self._screen_send("key", {"keys": names[event.keysym]})
            return "break"
        char = event.char
        if char and char.isprintable():
            self._text_buffer += char
            if self._text_job is not None:
                self.root.after_cancel(self._text_job)
            self._text_job = self.root.after(180, self._flush_text)
            return "break"
        return None

    def _flush_text(self) -> None:
        self._text_job = None
        text, self._text_buffer = self._text_buffer, ""
        if text:
            self._screen_send("text", {"text": text})

    # -- trame et état -------------------------------------------------
    def _show_demo_frame(self) -> None:
        """Charge une trame réelle depuis un fichier (captures et vérification)."""
        if not self._demo_screen:
            return
        try:
            data = Path(self._demo_screen).read_bytes()
            self._photo = tk.PhotoImage(data=base64.b64encode(data).decode("ascii"))
        except (OSError, tk.TclError):
            return
        self._demo_active = True
        self._switch_view("screen")
        self._draw_frame()

    def _refresh_screen(self) -> None:
        if self._demo_active:
            self.screen_status.configure(text="Partage en direct · contrôle actif")
            self.screen_hint.configure(text="Démo : trame réellement capturée puis affichée.")
            self._draw_frame()
            return
        state = self.backend.screen_state()
        self.screen_state = state
        role = state.get("role") or ""
        active = bool(state.get("active"))
        pending = state.get("pending")
        has_frame = bool(state.get("has_frame"))

        if active and role == "viewer":
            status = f"{state.get('peer_name', '')} · {state.get('width', 0)}×{state.get('height', 0)}"
            if state.get("fps"):
                status += f" · {state['fps']:.1f} i/s"
            if state.get("control"):
                status += " · contrôle"
            if state.get("audio"):
                status += " · son"
        elif state.get("android_serial"):
            status = ("Android · " + str(state.get("peer_name") or state.get("android_serial"))
                      + (f" · {state.get('width', 0)}×{state.get('height', 0)}" if state.get("width") else "")
                      + (" · contrôle actif" if state.get("control") else ""))
        elif role == "host":
            status = ("Partage en cours avec " + str(state.get("peer_name") or "")
                      + (" · contrôle autorisé" if state.get("control") else "")
                      + (" · son" if state.get("audio") else ""))
        elif pending:
            status = "Demande de " + str(pending.get("peer_name") or "un appareil")
        elif state.get("error"):
            status = str(state["error"])
        else:
            status = ""
        if len(status) > 56:
            status = status[:55].rstrip() + "…"
        self.screen_status.configure(text=status)
        share_ok, share_reason = screen.available()
        control_ok, control_reason = control.available()
        caps = ("Capture : " + share_reason) if share_ok else ("Capture indisponible : " + share_reason)
        caps += "   ·   " + ("Contrôle : " + control_reason if control_ok else "Contrôle indisponible : " + control_reason)
        if state.get("android_ready"):
            caps += f"   ·   Android : {state.get('android_devices', 0)} appareil(s) en ADB"
            if state.get("android_stream_ready"):
                caps += " · vidéo fluide (H.264)"
            else:
                caps += " · capture PNG"
        if state.get("audio_ready"):
            caps += "   ·   Son : " + str(
                (self.backend.screen_state().get("audio_reason") or "capture et lecture prêtes")
            )
            sync_state = state.get("sync") or {}
            if state.get("audio") and sync_state.get("delay_ms"):
                caps += f", calé à {int(sync_state['delay_ms'])} ms"
        else:
            caps += "   ·   Son indisponible : " + str(state.get("audio_reason") or "—")
        if self.screen_caps.cget("text") != caps:
            self.screen_caps.configure(text=caps)
        banner = ""
        if active and role == "host":
            banner = "● Écran partagé · " + str(state.get("peer_name") or "")
        elif state.get("pending"):
            banner = "● Demande de partage"
        elif active and role == "viewer":
            banner = "● Tu regardes " + str(state.get("peer_name") or "")
        if self.share_banner.cget("text") != banner:
            self.share_banner.configure(text=banner)
        if active:
            self.screen_control_switch.set(bool(state.get("control")))

        phone_bar = getattr(self, "phone_bar", None)
        if phone_bar is not None:
            if state.get("android_serial"):
                if not phone_bar.winfo_ismapped():
                    phone_bar.pack(fill="x", padx=32, pady=(6, 0), before=self.screen_bottom)
                for item in self.phone_buttons:
                    item.set_enabled(bool(state.get("control")))
                self.phone_send.set_enabled(bool(state.get("control")))
            elif phone_bar.winfo_ismapped():
                phone_bar.pack_forget()

        if active and role == "viewer" and has_frame:
            received = int(state.get("received") or 0)
            if received != self.screen_frame_seq:
                data = self.backend.latest_frame()
                if data:
                    try:
                        self._photo = tk.PhotoImage(data=base64.b64encode(data).decode("ascii"))
                        self.screen_frame_seq = received
                    except tk.TclError:
                        self._photo = None
            size = (self.screen_canvas.winfo_width(), self.screen_canvas.winfo_height())
            if self.screen_frame_seq != self._drawn_seq or size != self._drawn_size:
                self._drawn_seq = self.screen_frame_seq
                self._drawn_size = size
                self._draw_frame()
        elif not has_frame:
            self._draw_placeholder()

    def _draw_placeholder(self) -> None:
        if self._placeholder_shown:
            return
        self._placeholder_shown = True
        self._shown = None
        canvas = self.screen_canvas
        canvas.delete("all")
        width = max(1, canvas.winfo_width())
        height = max(1, canvas.winfo_height())
        canvas.create_text(
            width / 2,
            height / 2 - 6,
            text="Aucun écran partagé",
            fill="#5C616B",
            font=self.theme.section,
        )
        canvas.create_text(
            width / 2,
            height / 2 + 18,
            text="Choisis un appareil connecté, puis « Demander l'écran ».",
            fill="#3F434B",
            font=self.theme.tiny,
        )
        self._frame_geom = None

    def _draw_frame(self) -> None:
        photo = self._photo
        if photo is None:
            return
        canvas = self.screen_canvas
        canvas.delete("all")
        width = max(1, canvas.winfo_width())
        height = max(1, canvas.winfo_height())
        factor = max(1, int(math.ceil(max(photo.width() / width, photo.height() / height))))
        image = photo.subsample(factor, factor) if factor > 1 else photo
        self._shown = image
        x = (width - image.width()) / 2
        y = (height - image.height()) / 2
        canvas.create_image(x, y, image=image, anchor="nw")
        self._frame_geom = (x, y, float(image.width()), float(image.height()))
        self._placeholder_shown = False

    def _show_screen_request(self, event: dict) -> None:
        peer = event.get("peer") or {}
        state = self.backend.snapshot().get("screen", {})
        allow_control = bool(state.get("allow_control"))
        dialog = self._dialog("screen-request", "Demande de partage", 430, 300 if allow_control else 262)
        for child in dialog.winfo_children():
            child.destroy()
        theme = self.theme
        tk.Label(dialog, text=f"{peer.get('name', 'Un appareil')} veut voir ton écran", bg=theme.surface,
                 fg=theme.text, font=theme.section, wraplength=360, justify="left").pack(
            anchor="w", padx=24, pady=(22, 4)
        )
        tk.Label(dialog, text="Tu peux arrêter le partage à tout moment depuis la vue « Écran ».",
                 bg=theme.surface, fg=theme.muted, font=theme.small, wraplength=360, justify="left").pack(
            anchor="w", padx=24
        )
        audio_switch = None
        state_now = self.backend.screen_state()
        if state_now.get("allow_audio") and state_now.get("audio_ready"):
            audio_row = tk.Frame(dialog, bg=theme.surface)
            audio_row.pack(fill="x", padx=24, pady=(10, 0))
            tk.Label(audio_row, text="Inclure le son", bg=theme.surface, fg=theme.text,
                     font=theme.small).pack(side="left")
            audio_switch = Switch(audio_row, theme, value=False, bg=theme.surface)
            audio_switch.pack(side="right")
        control_switch = None
        if allow_control:
            row = tk.Frame(dialog, bg=theme.surface)
            row.pack(fill="x", padx=24, pady=(16, 0))
            tk.Label(row, text="Autoriser le contrôle (souris et clavier)", bg=theme.surface,
                     fg=theme.text, font=theme.small).pack(side="left")
            control_switch = Switch(row, theme, value=False, bg=theme.surface)
            control_switch.pack(side="right")
        else:
            tk.Label(dialog, text="Contrôle à distance désactivé dans les réglages.", bg=theme.surface,
                     fg=theme.faint, font=theme.tiny).pack(anchor="w", padx=24, pady=(10, 0))

        def answer(accept: bool) -> None:
            wanted = bool(control_switch.value) if control_switch is not None else False
            sound = bool(audio_switch.value) if audio_switch is not None else False
            self._close_dialog("screen-request")
            self._run(
                self.backend.answer_screen(accept, wanted, sound),
                lambda _r: self.screen_hint.configure(
                    text="Partage en cours" if accept else "Demande refusée"
                ),
                lambda error: self.screen_hint.configure(text=error),
            )
            if accept:
                self._switch_view("screen")

        row = tk.Frame(dialog, bg=theme.surface)
        row.pack(fill="x", padx=24, pady=(22, 0))
        Button(row, theme, "Refuser", command=lambda: answer(False), height=34).pack(
            side="left", expand=True, fill="x"
        )
        Button(row, theme, "Partager", command=lambda: answer(True), variant="primary", height=34).pack(
            side="left", expand=True, fill="x", padx=(8, 0)
        )

    def _open_update(self) -> None:
        state = self.backend.update_state()
        if not state.get("available"):
            return
        theme = self.theme
        dialog = self._dialog("update", "Mise à jour", 480, 380)
        for child in dialog.winfo_children():
            child.destroy()
        tk.Label(dialog, text=f"Orbit {state.get('version')} est disponible", bg=theme.surface,
                 fg=theme.text, font=theme.section).pack(anchor="w", padx=24, pady=(22, 2))
        tk.Label(dialog, text=f"Version installée : {state.get('current', '')}", bg=theme.surface,
                 fg=theme.faint, font=theme.tiny).pack(anchor="w", padx=24)

        notes = (state.get("notes") or "").strip() or "Cette version apporte des corrections et des améliorations."
        box = tk.Text(dialog, height=7, wrap="word", bd=0, highlightthickness=0, bg=theme.surface,
                      fg=theme.muted, font=theme.small, padx=0, pady=6)
        box.insert("1.0", notes)
        box.configure(state="disabled")
        box.pack(fill="both", expand=True, padx=24, pady=(12, 0))

        status = tk.Label(dialog, text="", bg=theme.surface, fg=theme.faint, font=theme.tiny)
        status.pack(anchor="w", padx=24, pady=(6, 0))

        def start() -> None:
            install_button.set_enabled(False)
            status.configure(text="Téléchargement et vérification de la signature…")

            def done(_result) -> None:
                status.configure(text="Orbit va se fermer pour installer la mise à jour.")
                self.root.after(900, self._close)

            def failed(error: str) -> None:
                install_button.set_enabled(True)
                status.configure(text=f"Échec : {error}", fg=theme.red)

            self._run(self.backend.install_update(), lambda r: done(r), failed)

        row = tk.Frame(dialog, bg=theme.surface)
        row.pack(fill="x", padx=24, pady=(14, 0))
        Button(row, theme, "Plus tard", command=lambda: self._close_dialog("update"), height=34).pack(
            side="left", expand=True, fill="x"
        )
        install_button = Button(row, theme, "Installer et redémarrer", command=start, variant="primary",
                                height=34)
        install_button.pack(side="left", expand=True, fill="x", padx=(8, 0))

    def _render(self, snapshot: dict) -> None:
        self._snapshot = snapshot
        device = snapshot.get("device", {})
        settings = snapshot.get("settings", {})
        self.sync_switch.set(bool(settings.get("clipboard_sync", True)))
        self.root.title(f"Orbit — {device.get('name', '')}".strip(" —"))
        self._refresh_device_list(snapshot)
        self._refresh_target(snapshot)
        self._refresh_transfers(snapshot)
        if device.get("receive_dir"):
            self.file_hint.configure(text=f"reçu dans {Path(device['receive_dir']).name}")
        if device.get("address"):
            self.address_label.configure(text=f"{device['address']} · port {self.store.port}")
        self._refresh_recent(snapshot)

    # -- appareils -----------------------------------------------------
    def _refresh_device_list(self, snapshot: dict) -> None:
        theme = self.theme
        for child in self.devices_host.winfo_children():
            child.destroy()
        peers = snapshot.get("peers", []) if snapshot else []
        if not peers:
            box = tk.Frame(self.devices_host, bg=theme.sidebar)
            box.pack(fill="x", padx=12, pady=(4, 10))
            tk.Label(
                box,
                text="Aucun appareil pour l'instant.\nOuvre Orbit sur une autre machine\ndu même Wi-Fi.",
                bg=theme.sidebar,
                fg=theme.faint,
                font=theme.small,
                justify="left",
            ).pack(anchor="w")
        for peer in peers[:8]:
            self._device_row(peer)

    def _device_row(self, peer: dict) -> None:
        theme = self.theme
        connected = peer["status"] == "connected"
        row = tk.Frame(self.devices_host, bg=theme.sidebar, cursor="pointinghand" if IS_MAC else "hand2")
        row.pack(fill="x", pady=1)

        dot = tk.Canvas(row, width=10, height=10, bg=theme.sidebar, highlightthickness=0, bd=0)
        dot.pack(side="left", padx=(12, 8))
        color = {"connected": theme.green, "pairing": theme.orange, "connecting": theme.orange}.get(peer["status"], "#3A3A44")
        dot.create_oval(2, 2, 8, 8, fill=color, outline="")

        info = tk.Frame(row, bg=theme.sidebar)
        info.pack(side="left", fill="x", expand=True, pady=7)
        name = tk.Label(info, text=peer["name"], bg=theme.sidebar, fg=theme.text, font=theme.body,
                        anchor="w", justify="left")
        name.pack(anchor="w")
        subtitle = {
            "connected": "connecté",
            "pairing": "appairage…",
            "connecting": "connexion…",
            "available": "détecté",
            "unpaired": "non appairé",
        }.get(peer["status"], "hors ligne")
        details = f"{subtitle} · {_platform_label(peer['platform'])}"
        battery = (peer.get("battery") or {}).get("percent")
        if isinstance(battery, int) and connected:
            details += f" · {battery} %"
        tk.Label(info, text=details, bg=theme.sidebar, fg=theme.faint,
                 font=theme.tiny, anchor="w").pack(anchor="w")

        def hover(_event=None, on=True):
            for widget in (row, info, name):
                widget.configure(bg=theme.surface_hi if on else theme.sidebar)
            for widget in (row, info, name, dot):
                widget.configure(cursor="pointinghand" if IS_MAC else "hand2")

        row.bind("<Enter>", lambda e: hover(on=True))
        row.bind("<Leave>", lambda e: hover(on=False))
        for widget in (row, info, name):
            widget.bind("<Enter>", lambda e: hover(on=True))
            widget.bind("<Leave>", lambda e: hover(on=False))
            widget.bind("<Button-1>", lambda e, p=peer: self._select_peer(p["id"]))
            widget.bind("<Button-2>", lambda e, p=peer: self._peer_menu(e, p))
            widget.bind("<Button-3>", lambda e, p=peer: self._peer_menu(e, p))

    def _select_peer(self, peer_id: str) -> None:
        self.selected_peer = peer_id
        snapshot = self.backend.snapshot()
        self._refresh_target(snapshot)
        peer = next((p for p in snapshot.get("peers", []) if p["id"] == peer_id), None)
        if peer:
            self.toast(f"Cible : {peer['name']}")

    def _peer_menu(self, event, peer: dict) -> None:
        menu = tk.Menu(self.root, tearoff=0)
        if peer.get("platform") == "android" or peer.get("transport") == "adb":
            online = peer.get("status") == "connected"
            if online:
                menu.add_command(label=f"Voir l'écran de {peer['name']}",
                                 command=lambda: self._screen_request_for(peer["id"]))
                menu.add_command(label="Contrôler (tactile, clavier)",
                                 command=lambda: self._screen_request_for(peer["id"], control=True))
            else:
                menu.add_command(label="Connecter sans fil",
                                 command=lambda: self._android_connect(peer.get("serial") or peer["id"]))
            menu.add_separator()
            if online:
                menu.add_command(label="Fermer le partage", command=self._screen_stop)
            if peer.get("wireless"):
                menu.add_command(label="Déconnecter sans fil",
                                 command=lambda: self._android_disconnect(peer["id"]))
            menu.add_command(label="Oublier ce téléphone",
                             command=lambda: self._android_forget(peer["id"]))
            menu.add_command(label="Ajouter un Android sans fil…", command=self._open_android)
            menu.add_command(label="Ouvrir Orbit Cast…", command=self._open_cast)
            menu.tk_popup(event.x_root if event else 0, event.y_root if event else 0)
            return
        menu.add_command(label=f"Envoyer un fichier à {peer['name']}", command=lambda: self._pick_file(peer["id"]))
        menu.add_command(label=f"Voir l'écran de {peer['name']}", command=lambda: self._screen_request_for(peer["id"]))
        menu.add_command(label="Envoyer une notification", command=lambda: self._notify_peer(peer["id"]))
        menu.add_separator()
        if peer.get("trusted"):
            menu.add_command(label="Oublier cet appareil", command=lambda: self._forget_peer(peer["id"]))
        menu.tk_popup(event.x_root, event.y_root)

    # -- cibles ---------------------------------------------------------
    def _current_target(self) -> str | None:
        snapshot = getattr(self, "_snapshot", {}) or self.backend.snapshot()
        connected = [p for p in snapshot.get("peers", []) if p["status"] == "connected"]
        if not connected:
            return None
        if self.selected_peer and any(p["id"] == self.selected_peer for p in connected):
            return self.selected_peer
        self.selected_peer = connected[0]["id"]
        return self.selected_peer

    def _refresh_target(self, snapshot: dict) -> None:
        connected = [p for p in (snapshot or {}).get("peers", []) if p["status"] == "connected"]
        if not connected:
            self.files_row.pack_forget()
            self.files_hint.pack(fill="x", pady=(10, 0))
            self.screen_peer_button.set_text("Aucun appareil")
            return
        self.files_hint.pack_forget()
        self.files_row.pack(fill="x", pady=(10, 0))
        self.choose_button.set_enabled(True)
        target = self._current_target()
        peer = next((p for p in connected if p["id"] == target), connected[0])
        self.target_button.set_text(f"à {peer['name']}  ▾")
        self.target_button.set_enabled(True)
        self.screen_peer_button.set_text(f"{peer['name']}  ▾")
        self.screen_peer_button.set_enabled(True)

    def _open_target_menu(self) -> None:
        snapshot = self.backend.snapshot()
        connected = [p for p in snapshot.get("peers", []) if p["status"] == "connected"]
        if not connected:
            return
        menu = tk.Menu(self.root, tearoff=0)
        for peer in connected:
            if peer.get("transport") == "adb":
                continue  # un Android se pilote, mais ne reçoit pas de fichiers par ici
            menu.add_command(label=peer["name"], command=lambda p=peer: self._select_peer(p["id"]))
        menu.tk_popup(self.target_button.winfo_rootx(), self.target_button.winfo_rooty() + 36)

    # -- journal discret -------------------------------------------------
    def _refresh_recent(self, snapshot: dict) -> None:
        theme = self.theme
        items = [a for a in (snapshot or {}).get("activities", []) if a.get("kind") != "system"][:4]
        for child in self.recent_host.winfo_children():
            child.destroy()
        if not items:
            return
        tk.Label(self.recent_host, text="Récemment", bg=theme.bg, fg=theme.faint, font=theme.tiny).pack(
            anchor="w", pady=(0, 4)
        )
        colors = {
            "clipboard": theme.accent,
            "file": theme.green,
            "notification": theme.orange,
            "connect": theme.green,
            "disconnect": "#3A3A44",
            "pairing": theme.accent,
            "handoff": theme.accent,
            "input": theme.accent,
        }
        for item in items:
            row = tk.Frame(self.recent_host, bg=theme.bg)
            row.pack(fill="x", pady=1)
            tk.Label(row, text="•", bg=theme.bg, fg=colors.get(item["kind"], theme.faint),
                     font=theme.small).pack(side="left")
            text = item.get("text", "")
            if len(text) > 76:
                text = text[:75] + "…"
            tk.Label(row, text=text, bg=theme.bg, fg=theme.muted, font=theme.tiny,
                     anchor="w").pack(side="left", padx=(6, 6))
            tk.Label(row, text=time.strftime("%H:%M", time.localtime(item["ts"])), bg=theme.bg,
                     fg=theme.faint, font=theme.tiny).pack(side="right")

    # -- transferts -----------------------------------------------------
    def _refresh_transfers(self, snapshot: dict) -> None:
        theme = self.theme
        for child in self.transfers_host.winfo_children():
            child.destroy()
        transfers = [t for t in (snapshot or {}).get("transfers", []) if t["status"] != "error"][:3]
        for transfer in transfers:
            holder = tk.Frame(self.transfers_host, bg=theme.bg)
            holder.pack(fill="x", pady=(8, 0))
            row = tk.Frame(holder, bg=theme.bg)
            row.pack(fill="x")
            arrow = "↑" if transfer["direction"] == "out" else "↓"
            color = theme.green if transfer["status"] == "done" else theme.accent
            tk.Label(row, text=arrow, bg=theme.bg, fg=color, font=theme.small).pack(side="left")
            tk.Label(row, text=transfer["name"], bg=theme.bg, fg=theme.text, font=theme.small).pack(
                side="left", padx=(6, 0)
            )
            tk.Label(
                row,
                text=f"{human_size(transfer['transferred'])} / {human_size(transfer['size'])}"
                if transfer["status"] != "done"
                else human_size(transfer["size"]),
                bg=theme.bg,
                fg=theme.faint,
                font=theme.tiny,
            ).pack(side="left", padx=(8, 0))
            if transfer["status"] != "done":
                bar = ProgressBar(holder, theme, width=1, height=3)
                bar.pack(fill="x", pady=(5, 0))
                ratio = (transfer["transferred"] / transfer["size"]) if transfer["size"] else 0
                bar.configure(width=max(1, holder.winfo_width()))
                bar.width_value = max(1, holder.winfo_width())
                bar.set(ratio, theme.accent)

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
    def _run(self, coroutine, done=None, failed=None) -> None:
        future = self.backend.submit(coroutine)

        def callback(fut):
            try:
                result = fut.result()
            except Exception as exc:  # pragma: no cover - défensif
                message = str(exc)
                if failed:
                    self.pending.put(lambda: failed(message))
                elif done:
                    self.pending.put(lambda: done({"ok": False, "error": message}))
                return
            if done:
                self.pending.put(lambda: done(result))

        future.add_done_callback(callback)

    def _send_clipboard(self) -> None:
        text = self.clipboard_box.value().strip()
        if not text:
            self.toast("Écris ou colle d'abord un texte")
            return
        self._run(self.backend.node.push_clipboard(text), self._after_clipboard)

    def _after_clipboard(self, result: dict) -> None:
        if result.get("ok"):
            sent = result.get("sent", 0)
            self.clip_hint.configure(text=f"envoyé à {sent} appareil{'s' if sent > 1 else ''}")
            self.toast("Envoyé")
        else:
            self.toast(result.get("error") or "Envoi impossible")

    def _grab_clipboard(self) -> None:
        async def read_clipboard():
            return await asyncio.to_thread(system.clipboard_get_text)

        def done(text):
            if text:
                self.clipboard_box.set_value(text)
                self.clip_hint.configure(text=f"{len(text)} caractères lus")
            else:
                self.toast("Presse-papiers vide")

        self._run(read_clipboard(), done)

    def _on_sync_toggle(self, value: bool) -> None:
        self._run(self.backend.node.update_settings({"clipboard_sync": value}),
                  lambda _r: self.toast("Synchronisation activée" if value else "Synchronisation en pause"))

    def _pick_file(self, peer_id: str | None = None) -> None:
        target = peer_id or self._current_target()
        if not target:
            self.toast("Connecte d'abord un appareil")
            return
        path = filedialog.askopenfilename(title="Envoyer un fichier")
        if not path:
            return
        self.toast(f"Envoi de {Path(path).name}…")
        self._run(self.backend.node.send_file(target, path=path),
                  lambda result: self.toast(
                      f"« {Path(path).name} » envoyé" if result.get("ok") else (result.get("error") or "Échec")
                  ))

    def _forget_peer(self, peer_id: str) -> None:
        self._run(self.backend.node.forget_peer(peer_id), lambda _r: self.toast("Appareil oublié"))

    def _notify_peer(self, peer_id: str) -> None:
        dialog = self._dialog("notify", "Notification", 380, 210)
        for child in dialog.winfo_children():
            child.destroy()
        tk.Label(dialog, text="Message", bg=self.theme.surface, fg=self.theme.muted, font=self.theme.small).pack(
            anchor="w", padx=22, pady=(18, 6)
        )
        entry = self._entry(dialog)
        entry.pack(fill="x", padx=22)
        entry.focus_set()

        def send():
            text = entry.get().strip() or "Orbit"
            self._run(self.backend.node.send_notification("Orbit", text, peer_id),
                      lambda r: self.toast("Notification envoyée" if r.get("ok") else str(r.get("error"))))
            self._close_dialog("notify")

        Button(dialog, self.theme, "Envoyer sur l'appareil", command=send, variant="primary", height=34).pack(
            fill="x", padx=22, pady=(16, 0)
        )

    # ------------------------------------------------------------------
    # Événements du moteur
    # ------------------------------------------------------------------
    def _on_backend_event(self, event: dict) -> None:
        kind = event.get("type")
        if kind == "pairing":
            self._show_pairing(event)
        elif kind == "pairing-end":
            self._close_dialog("pairing")
        elif kind == "file-received":
            transfer = event.get("transfer", {})
            self.toast(f"« {transfer.get('name')} » reçu")
        elif kind == "clipboard":
            direction = "Reçu" if event.get("direction") == "in" else "Envoyé"
            self.clip_hint.configure(text=f"{direction} · {event.get('length', 0)} caractères")
        elif kind == "notification":
            self.toast(f"{event.get('title')} — {event.get('body')}".strip(" —"))
        elif kind == "screen-request":
            self._show_screen_request(event)
        elif kind == "screen-frame":
            try:
                self._refresh_screen()
            except Exception:  # pragma: no cover
                pass
        elif kind == "screen":
            self._refresh_screen()

    def _show_pairing(self, event: dict) -> None:
        peer = event.get("peer") or {}
        self.pairing_peer = peer.get("id")
        dialog = self._dialog("pairing", peer.get("name", "Nouvel appareil"), 400, 296)
        for child in dialog.winfo_children():
            child.destroy()
        theme = self.theme
        tk.Label(dialog, text=peer.get("name", "Nouvel appareil"), bg=theme.surface, fg=theme.text,
                 font=theme.section).pack(pady=(20, 2))
        tk.Label(
            dialog,
            text="Vérifie que ce code est identique sur l'autre écran.",
            bg=theme.surface,
            fg=theme.muted,
            font=theme.small,
        ).pack()
        digits = str(event.get("sas") or "").zfill(6)
        canvas = tk.Canvas(dialog, height=84, bg=theme.surface, highlightthickness=0, bd=0)
        canvas.pack(fill="x", pady=(10, 0))
        canvas.create_text(200, 42, text=f"{digits[:3]} {digits[3:]}", fill=theme.accent_hi, font=theme.code)
        tk.Label(
            dialog,
            text=f"{_platform_label(peer.get('platform'))} · {peer.get('host') or 'réseau local'}",
            bg=theme.surface,
            fg=theme.faint,
            font=theme.tiny,
        ).pack(pady=(0, 4))

        row = tk.Frame(dialog, bg=theme.surface)
        row.pack(fill="x", padx=22, pady=(12, 0))
        Button(row, theme, "Refuser", command=lambda: self._answer_pairing(False), height=34).pack(
            side="left", expand=True, fill="x"
        )
        Button(row, theme, "Accepter", command=lambda: self._answer_pairing(True), variant="primary",
               height=34).pack(side="left", expand=True, fill="x", padx=(8, 0))

    def _answer_pairing(self, accept: bool) -> None:
        if not self.pairing_peer:
            return
        self._run(self.backend.node.confirm_pairing(self.pairing_peer, accept),
                  lambda r: self.toast("Appareil appairé" if accept and r.get("ok") else ""))
        self._close_dialog("pairing")

    # ------------------------------------------------------------------
    # Feuilles secondaires
    # ------------------------------------------------------------------
    def _open_add(self) -> None:
        dialog = self._dialog("add", "Ajouter un appareil", 420, 300)
        for child in dialog.winfo_children():
            child.destroy()
        theme = self.theme
        tk.Label(dialog, text="Adresse de l'autre appareil", bg=theme.surface, fg=theme.muted,
                 font=theme.small).pack(anchor="w", padx=24, pady=(22, 6))
        entry = self._entry(dialog)
        entry.pack(fill="x", padx=24)
        entry.insert(0, "192.168.1.20:47800")
        tk.Label(
            dialog,
            text="Sur la même Wi-Fi, les appareils se trouvent seuls.\nSaisis une adresse seulement si le réseau isole les clients.",
            bg=theme.surface,
            fg=theme.faint,
            font=theme.tiny,
            justify="left",
        ).pack(anchor="w", padx=24, pady=(8, 0))

        def connect():
            value = entry.get().strip()
            if not value:
                return
            host, _, port = value.partition(":")
            self._run(self.backend.node.connect(host, int(port or self.store.port)),
                      lambda r: self.toast("Connexion lancée" if r.get("ok") else str(r.get("error"))))
            self._close_dialog("add")

        Button(dialog, theme, "Connecter", command=connect, variant="primary", height=34).pack(
            fill="x", padx=24, pady=(16, 0)
        )

    def _open_cast(self) -> None:
        """Feuille « Orbit Cast » : l'application Android, sans options développeur."""
        dialog = self._dialog("cast", "Orbit Cast", 500, 480)
        for child in dialog.winfo_children():
            child.destroy()
        theme = self.theme
        settings = (self.backend.snapshot() or {}).get("settings") or {}
        hosts: list[str] = []

        tk.Label(
            dialog,
            text="Sur le téléphone : ouvre Orbit Cast, touche « Démarrer le partage », accepte la demande d'Android.",
            bg=theme.surface, fg=theme.text, font=theme.small, justify="left", wraplength=440,
        ).pack(anchor="w", padx=24, pady=(20, 0))
        tk.Label(
            dialog,
            text="Rien dans les options développeur : l'application remplace ADB. "
                 "Le contrôle tactile ne demande que l'interrupteur Accessibilité.",
            bg=theme.surface, fg=theme.faint, font=theme.tiny, justify="left", wraplength=440,
        ).pack(anchor="w", padx=24, pady=(4, 0))

        row = tk.Frame(dialog, bg=theme.surface)
        row.pack(fill="x", padx=24, pady=(14, 0))
        status = tk.Label(row, text="", bg=theme.surface, fg=theme.faint, font=theme.tiny)
        status.pack(side="left", padx=(10, 0))

        found = tk.Listbox(
            dialog, height=3, bg=theme.bg, fg=theme.text, bd=0, relief="flat",
            highlightthickness=1, highlightbackground=theme.hairline, highlightcolor=theme.accent,
            selectbackground=theme.surface_hi, selectforeground=theme.text, font=theme.small,
            activestyle="none",
        )
        found.pack(fill="x", padx=24, pady=(10, 0))
        found.insert("end", "Touche « Chercher » : aucun câble, aucun réglage caché.")

        tk.Label(dialog, text="Adresse du téléphone", bg=theme.surface, fg=theme.faint,
                 font=theme.tiny).pack(anchor="w", padx=24, pady=(12, 4))
        host = self._entry(dialog)
        host.pack(fill="x", padx=24)
        host.insert(0, str(settings.get("cast_host") or ""))

        tk.Label(dialog, text="Code à six chiffres affiché sur le téléphone", bg=theme.surface,
                 fg=theme.faint, font=theme.tiny).pack(anchor="w", padx=24, pady=(8, 4))
        code = self._entry(dialog)
        code.pack(fill="x", padx=24)
        code.insert(0, str(settings.get("cast_code") or ""))
        code.configure(justify="center")

        def choose(_event=None) -> None:
            selection = found.curselection()
            if selection and 0 <= selection[0] < len(hosts):
                host.delete(0, "end")
                host.insert(0, hosts[selection[0]])

        found.bind("<<ListboxSelect>>", choose)

        def searched(result: dict) -> None:
            del hosts[:]
            found.delete(0, "end")
            hosts.extend([str(item) for item in (result.get("found") or [])])
            for item in hosts:
                found.insert("end", item + "  ·  Orbit Cast")
            if not hosts:
                found.insert("end", "Aucun téléphone trouvé — vérifie le Wi-Fi, puis réessaie.")
            status.configure(text=f"{len(hosts)} téléphone(s)" if hosts else "")
            if hosts and not host.get().strip():
                found.selection_set(0)
                choose()

        def failed(message: str) -> None:
            status.configure(text="")
            self.toast(message)

        def search() -> None:
            status.configure(text="Recherche…")
            self._run(self.backend.cast_scan(), searched, failed=failed)

        def connected(result: dict) -> None:
            if not result.get("ok"):
                self.toast(result.get("error") or "Connexion refusée")
                return
            self._close_dialog("cast")
            self._switch_view("screen")
            self.toast("Écran du téléphone affiché"
                       + (" avec son" if result.get("audio") else ""))

        def connect() -> None:
            address = host.get().strip()
            secret = "".join(ch for ch in code.get() if ch.isdigit())
            if not address:
                self.toast("Adresse du téléphone manquante")
                return
            if len(secret) != 6:
                self.toast("Le code doit faire six chiffres")
                return

            def done(result: dict) -> None:
                if result.get("ok"):
                    self.backend.node.store.update_settings(
                        {"cast_host": address, "cast_code": secret})
                connected(result)

            self._run(self.backend.cast_connect(address, secret), done, failed=failed)

        buttons = tk.Frame(dialog, bg=theme.surface)
        buttons.pack(fill="x", padx=24, pady=(18, 0))
        Button(buttons, theme, "Chercher sur le Wi-Fi", command=search, variant="quiet",
               height=34, padx=12).pack(side="left")
        Button(buttons, theme, "Connecter l'écran", command=connect, variant="primary",
               height=34, padx=16).pack(side="right")

        tk.Label(
            dialog,
            text="L'application s'installe une fois (release/OrbitCast.apk). "
                 "Elle affiche le code : c'est lui qui protège la connexion.",
            bg=theme.surface, fg=theme.faint, font=theme.tiny, justify="left", wraplength=440,
        ).pack(anchor="w", padx=24, pady=(14, 0))

    def _open_android(self) -> None:
        """Feuille « Android sans fil » : découverte, code d'appairage, connexion."""
        dialog = self._dialog("android", "Android sans fil", 480, 470)
        for child in dialog.winfo_children():
            child.destroy()
        theme = self.theme
        services: list[dict] = []
        self._android_services = services

        tk.Label(
            dialog,
            text="Sur le téléphone : Options développeur ▸ Débogage sans fil ▸ « Associer avec un code ».",
            bg=theme.surface, fg=theme.muted, font=theme.small, justify="left", wraplength=420,
        ).pack(anchor="w", padx=24, pady=(20, 0))
        tk.Label(
            dialog,
            text="Aucun câble : Orbit trouve le téléphone sur le Wi-Fi (Android 11+).",
            bg=theme.surface, fg=theme.faint, font=theme.tiny, justify="left",
        ).pack(anchor="w", padx=24, pady=(3, 0))

        row = tk.Frame(dialog, bg=theme.surface)
        row.pack(fill="x", padx=24, pady=(12, 0))
        status = tk.Label(row, text="", bg=theme.surface, fg=theme.faint, font=theme.tiny)
        status.pack(side="left", padx=(8, 0))

        found = tk.Listbox(
            dialog, height=3, bg=theme.bg, fg=theme.text, bd=0, relief="flat",
            highlightthickness=1, highlightbackground=theme.hairline, highlightcolor=theme.accent,
            selectbackground=theme.surface_hi, selectforeground=theme.text, font=theme.small,
            activestyle="none",
        )
        found.pack(fill="x", padx=24, pady=(10, 0))

        tk.Label(dialog, text="Adresse (remplie quand tu choisis un téléphone)",
                 bg=theme.surface, fg=theme.faint, font=theme.tiny).pack(anchor="w", padx=24, pady=(10, 4))
        address = self._entry(dialog)
        address.pack(fill="x", padx=24)
        address.insert(0, "")

        tk.Label(dialog, text="Code à 6 chiffres affiché sur le téléphone",
                 bg=theme.surface, fg=theme.faint, font=theme.tiny).pack(anchor="w", padx=24, pady=(8, 4))
        code = self._entry(dialog)
        code.pack(fill="x", padx=24)
        code.insert(0, "")
        code.configure(justify="center")

        known_box = tk.Frame(dialog, bg=theme.surface)
        known_box.pack(fill="both", expand=True, padx=24, pady=(12, 0))

        def choose(_event=None) -> None:
            selection = found.curselection()
            if not selection:
                return
            index = selection[0]
            if 0 <= index < len(services):
                address.delete(0, "end")
                address.insert(0, services[index].get("address", ""))

        def refresh(result: dict | None = None) -> None:
            snapshot = self.backend.snapshot() or {}
            android = snapshot.get("android") or {}
            if result and result.get("android"):
                android = result["android"]
            del services[:]
            services.extend(android.get("pairing") or [])
            found.delete(0, "end")
            for service in services:
                name = str(service.get("name") or "")
                label = "Téléphone en attente d'appairage" if name.startswith("adb-") else (name or "Téléphone")
                found.insert("end", f"{label} · {service.get('address')}")
            if services and not address.get().strip():
                found.selection_set(0)
                choose()
            if not services:
                found.insert("end", "Aucun téléphone en appairage — touche « Chercher »")
            ready = android.get("ready", True)
            status.configure(
                text="" if ready else (android.get("reason") or "adb introuvable"),
            )
            for child in known_box.winfo_children():
                child.destroy()
            devices = android.get("devices") or []
            if not devices:
                tk.Label(known_box, text="Aucun téléphone appairé pour l'instant.",
                         bg=theme.surface, fg=theme.faint, font=theme.tiny).pack(anchor="w")
                return
            for device in devices:
                line = tk.Frame(known_box, bg=theme.surface)
                line.pack(fill="x", pady=(0, 6))
                online = device.get("status") == "connected"
                label = "connecté" if online else ("non autorisé" if device.get("status") == "unpaired" else "hors ligne")
                tk.Label(
                    line,
                    text=f"{device.get('name') or device.get('serial')} · {label}",
                    bg=theme.surface, fg=theme.text if online else theme.faint,
                    font=theme.small, anchor="w",
                ).pack(side="left", fill="x", expand=True)
                serial = device.get("serial") or ""
                wireless = bool(device.get("wireless"))
                if online and wireless:
                    Button(line, theme, "Déconnecter", variant="quiet", height=26,
                           font=theme.tiny,
                           command=lambda pid=device.get("id"): self._android_disconnect(pid)).pack(side="left")
                elif not online and wireless:
                    Button(line, theme, "Connecter", variant="quiet", height=26, font=theme.tiny,
                           command=lambda a=serial: self._android_connect(a, refresh)).pack(side="left")
                elif not online:
                    tk.Label(line, text="à autoriser sur le téléphone", bg=theme.surface,
                             fg=theme.faint, font=theme.tiny).pack(side="left", padx=(6, 0))
                if device.get("wireless"):
                    Button(line, theme, "Oublier", variant="ghost", height=26, font=theme.tiny,
                           command=lambda pid=device.get("id"): self._android_forget(pid)).pack(
                        side="left", padx=(4, 0))

        def search() -> None:
            status.configure(text="Recherche…")

            def done(result: dict) -> None:
                if result.get("ok") is False:
                    self.toast(str(result.get("error") or "Découverte impossible"))
                else:
                    count = len(result.get("pairing") or []) + len(result.get("connect") or [])
                    self.toast(f"{count} téléphone(s) repéré(s)" if count else
                               (result.get("mdns") or "Aucun téléphone : ouvre « Débogage sans fil »"))
                refresh(result)

            self._run(self.backend.android_discover(), done, failed=lambda m: (self.toast(m), refresh()))

        Button(row, theme, "Chercher", command=search, variant="primary", height=30, padx=12).pack(
            side="left")

        def pair() -> None:
            value = address.get().strip()
            secret = code.get().strip().replace(" ", "")
            if not value:
                self.toast("Choisis un téléphone dans la liste")
                return
            if not (secret.isdigit() and len(secret) == 6):
                self.toast("Le code fait 6 chiffres (affiché sur le téléphone)")
                return

            def done(result: dict) -> None:
                self.toast(f"Appairé : {result.get('name') or result.get('serial')}" if result.get("ok")
                           else str(result.get("error") or "appairage refusé"))
                code.delete(0, "end")
                refresh(result)

            self._run(self.backend.android_pair(value, secret), done,
                      failed=lambda m: (self.toast(m), refresh()))

        Button(dialog, theme, "Appairer", command=pair, variant="primary", height=34).pack(
            fill="x", padx=24, pady=(10, 0))

        refresh()

    def _android_connect(self, address: str, done=None) -> None:
        def finished(result: dict) -> None:
            ok = result.get("ok")
            self.toast("Téléphone connecté" if ok else str(result.get("error") or "connexion impossible"))
            if callable(done):
                done(result)

        self._run(self.backend.android_connect(address or ""), finished,
                  failed=lambda m: self.toast(m))

    def _android_disconnect(self, peer_id: str) -> None:
        def finished(result: dict) -> None:
            self.toast("Téléphone déconnecté" if result.get("ok")
                       else str(result.get("error") or "déconnexion impossible"))

        self._run(self.backend.android_disconnect(peer_id), finished,
                  failed=lambda m: self.toast(m))

    def _android_forget(self, peer_id: str) -> None:
        def finished(result: dict) -> None:
            self.toast("Téléphone oublié" if result.get("ok")
                       else str(result.get("error") or "impossible d'oublier ce téléphone"))

        self._run(self.backend.android_forget(peer_id), finished,
                  failed=lambda m: self.toast(m))

    def _open_tools(self) -> None:
        dialog = self._dialog("tools", "Envoyer autre chose", 440, 408)
        for child in dialog.winfo_children():
            child.destroy()
        theme = self.theme

        def section(title: str, hint: str, placeholder: str, action):
            tk.Label(dialog, text=title, bg=theme.surface, fg=theme.text, font=theme.body_bold).pack(
                anchor="w", padx=24, pady=(18, 0)
            )
            tk.Label(dialog, text=hint, bg=theme.surface, fg=theme.faint, font=theme.tiny).pack(
                anchor="w", padx=24, pady=(1, 6)
            )
            row = tk.Frame(dialog, bg=theme.surface)
            row.pack(fill="x", padx=24)
            entry = self._entry(row, bg=theme.bg)
            entry.pack(side="left", fill="x", expand=True)
            entry.configure(fg=theme.muted)
            entry.insert(0, placeholder)
            entry.bind("<FocusIn>", lambda _e: (
                entry.delete(0, "end"), entry.configure(fg=theme.text)
            ) if entry.get() == placeholder else None)
            Button(row, theme, "Envoyer", command=lambda: action(entry.get().strip()), variant="ghost",
                   height=32, padx=12).pack(side="left", padx=(8, 0))

        def notify(text: str):
            peer = self._current_target()
            if not peer:
                self.toast("Aucun appareil connecté")
                return
            self._run(self.backend.node.send_notification("Orbit", text, peer),
                      lambda r: self.toast("Notification envoyée" if r.get("ok") else str(r.get("error"))))

        def handoff(url: str):
            if not url.startswith(("http://", "https://")):
                self.toast("Lien invalide")
                return
            peer = self._current_target()
            self._run(self.backend.node.send_handoff(url, peer),
                      lambda r: self.toast("Lien ouvert là-bas" if r.get("ok") else str(r.get("error"))))

        def type_text(text: str):
            peer = self._current_target()
            if not peer:
                self.toast("Aucun appareil connecté")
                return
            self._run(self.backend.node.remote_type(peer, text),
                      lambda r: self.toast("Texte envoyé" if r.get("ok") else str(r.get("error"))))

        section("Notification", "Fait apparaître une alerte sur l'autre appareil.", "Réunion dans 5 minutes", notify)
        section("Ouvrir un lien", "L'autre appareil ouvre l'adresse dans son navigateur.", "https://", handoff)
        section("Clavier distant", "Écrit dans l'application au premier plan, là-bas.", "Texte à taper…", type_text)

    def _open_guest(self) -> None:
        dialog = self._dialog("guest", "Invité", 470, 392)
        for child in dialog.winfo_children():
            child.destroy()
        theme = self.theme
        self._guest_url = ""

        tk.Label(dialog, text="Un téléphone, sans rien installer", bg=theme.surface, fg=theme.text,
                 font=theme.section).pack(anchor="w", padx=24, pady=(20, 2))
        tk.Label(dialog, text="Il scanne le code et peut t'envoyer fichiers et textes.", bg=theme.surface,
                 fg=theme.muted, font=theme.small).pack(anchor="w", padx=24, pady=(0, 12))

        canvas = tk.Canvas(dialog, width=196, height=196, bg="#FFFFFF", highlightthickness=0, bd=0)
        canvas.pack(pady=(0, 12))
        url_label = tk.Label(dialog, text="", bg=theme.surface, fg=theme.faint, font=theme.mono_small,
                             wraplength=420, justify="left")
        url_label.pack(padx=24)

        def render(result: dict) -> None:
            url = result.get("url")
            if not url:
                self.toast(str(result.get("error") or "Lien indisponible"))
                return
            self._guest_url = url
            url_label.configure(text=url)
            _draw_qr(canvas, url)

        def generate() -> None:
            async def link():
                return self.backend.http.guest_url()

            self._run(link(), render)

        row = tk.Frame(dialog, bg=theme.surface)
        row.pack(fill="x", padx=24, pady=(14, 0))
        Button(row, theme, "Copier le lien", command=self._copy_guest_link, height=32).pack(
            side="left", expand=True, fill="x"
        )
        Button(
            row,
            theme,
            "Nouveau lien",
            command=lambda: (self._close_dialog("guest"), self._open_guest()),
            variant="ghost",
            height=32,
        ).pack(side="left", expand=True, fill="x", padx=(8, 0))
        generate()

    def _copy_guest_link(self) -> None:
        url = getattr(self, "_guest_url", "")
        if url:
            system.clipboard_set_text(url)
            self.toast("Lien copié")

    def _open_settings(self) -> None:
        dialog = self._dialog("settings", "Réglages", 440, 440)
        for child in dialog.winfo_children():
            child.destroy()
        theme = self.theme
        snapshot = self.backend.snapshot()
        settings = snapshot.get("settings", {})

        tk.Label(dialog, text="Nom de cet appareil", bg=theme.surface, fg=theme.muted, font=theme.small).pack(
            anchor="w", padx=24, pady=(22, 6)
        )
        name_entry = self._entry(dialog)
        name_entry.pack(fill="x", padx=24)
        name_entry.insert(0, snapshot.get("device", {}).get("name", ""))

        tk.Label(dialog, text="Dossier de réception", bg=theme.surface, fg=theme.muted, font=theme.small).pack(
            anchor="w", padx=24, pady=(14, 6)
        )
        dir_entry = self._entry(dialog)
        dir_entry.pack(fill="x", padx=24)
        dir_entry.insert(0, settings.get("receive_dir", ""))

        def choose_dir():
            chosen = filedialog.askdirectory(title="Dossier de réception")
            if chosen:
                dir_entry.delete(0, "end")
                dir_entry.insert(0, chosen)

        Button(dialog, theme, "Choisir un dossier…", command=choose_dir, variant="ghost", font=theme.small,
               height=28).pack(anchor="w", padx=24, pady=(7, 0))

        row = tk.Frame(dialog, bg=theme.surface)
        row.pack(fill="x", padx=24, pady=(20, 0))
        tk.Label(row, text="Afficher les notifications reçues", bg=theme.surface, fg=theme.text,
                 font=theme.small).pack(side="left", pady=2)
        notify_switch = Switch(row, theme, value=bool(settings.get("notifications", True)),
                               bg=theme.surface)
        notify_switch.pack(side="right")

        update_row = tk.Frame(dialog, bg=theme.surface)
        update_row.pack(fill="x", padx=24, pady=(10, 0))
        update_switch = Switch(update_row, theme, value=bool(settings.get("check_updates", True)),
                               bg=theme.surface)
        update_switch.pack(side="right")
        tk.Label(update_row, text="Vérifier les mises à jour", bg=theme.surface, fg=theme.text,
                 font=theme.small).pack(side="left", pady=2)
        instance = getattr(self.backend, "updater", None)
        source = getattr(instance, "manifest_url", "") if instance else ""
        update_hint = tk.Label(
            dialog,
            text=(f"Source : {source}" if source else "Aucune source publiée (voir docs/UPDATES.md)"),
            bg=theme.surface,
            fg=theme.faint,
            font=theme.tiny,
        )
        update_hint.pack(anchor="w", padx=24, pady=(4, 0))

        def check_now() -> None:
            update_hint.configure(text="Vérification…")
            self._run(self.backend.check_updates(),
                      lambda r: update_hint.configure(
                          text=f"Version {r.get('version')} disponible" if r.get("available")
                          else ("À jour" if not r.get("error") else f"Échec : {r.get('error')}")))

        Button(dialog, theme, "Vérifier maintenant", command=check_now, variant="quiet",
               font=theme.tiny, height=22).pack(anchor="w", padx=20, pady=(2, 0))

        def save():
            name = name_entry.get().strip()
            if name and name != snapshot.get("device", {}).get("name"):
                self._run(self.backend.node.rename(name))
            self._run(
                self.backend.node.update_settings(
                    {
                        "receive_dir": dir_entry.get().strip(),
                        "notifications": notify_switch.value,
                        "check_updates": update_switch.value,
                    }
                ),
                lambda _r: self.toast("Réglages enregistrés"),
            )
            self._close_dialog("settings")

        Button(dialog, theme, "Enregistrer", command=save, variant="primary", height=34).pack(
            fill="x", padx=24, pady=(22, 0)
        )

    # ------------------------------------------------------------------
    # Boîtes à outils
    # ------------------------------------------------------------------
    def _entry(self, master, bg: str | None = None) -> tk.Entry:
        theme = self.theme
        return tk.Entry(
            master,
            bg=bg or theme.bg,
            fg=theme.text,
            insertbackground=theme.accent,
            relief="flat",
            highlightthickness=1,
            highlightbackground=theme.hairline,
            highlightcolor=theme.accent,
            font=theme.body,
        )

    def _dialog(self, key: str, title: str, width: int, height: int) -> tk.Toplevel:
        existing = self._dialogs.get(key)
        if existing is not None and existing.winfo_exists():
            existing.lift()
            return existing
        theme = self.theme
        dialog = tk.Toplevel(self.root, bg=theme.surface)
        dialog.title(title)
        dialog.transient(self.root)
        dialog.resizable(False, False)
        dialog.configure(bg=theme.surface)
        x = self.root.winfo_rootx() + (self.root.winfo_width() - width) // 2
        y = self.root.winfo_rooty() + (self.root.winfo_height() - height) // 3
        dialog.geometry(f"{width}x{height}+{max(0, x)}+{max(0, y)}")
        self._dialogs[key] = dialog
        dialog.protocol("WM_DELETE_WINDOW", lambda: self._close_dialog(key))
        if self._dump_path:
            self.root.after(
                700,
                lambda k=key, d=dialog: Path(f"{self._dump_path}.{k}").write_text(
                    f"{d.winfo_rootx()},{d.winfo_rooty()},{d.winfo_width()},{d.winfo_height()}"
                )
                if d.winfo_exists()
                else None,
            )
        try:
            dialog.attributes("-topmost", True)
            dialog.after(400, lambda: dialog.attributes("-topmost", False))
        except tk.TclError:
            pass
        if IS_MAC:
            try:
                dialog.tk.call("tk::unsupported::MacWindowStyle", "appearance", dialog._w, "dark")
            except tk.TclError:
                pass
        return dialog

    def _close_dialog(self, key: str) -> None:
        dialog = self._dialogs.pop(key, None)
        if dialog is not None and dialog.winfo_exists():
            dialog.destroy()

    def toast(self, message: str, kind: str = "") -> None:
        if not message:
            return
        theme = self.theme
        current = getattr(self, "_toast", None)
        if current is not None and current.winfo_exists():
            current.destroy()
        frame = tk.Frame(self.main, bg=theme.surface_hi, padx=16, pady=9)
        tk.Label(frame, text=message, bg=theme.surface_hi, fg=theme.text, font=theme.small).pack()
        frame.place(relx=0.5, rely=1.0, anchor="s", y=-58)
        self._toast = frame
        self.root.after(3200, lambda: frame.destroy() if frame.winfo_exists() else None)

    # ------------------------------------------------------------------
    # Fermeture
    # ------------------------------------------------------------------
    def _close(self) -> None:
        try:
            geometry = f"{self.root.winfo_width()}x{self.root.winfo_height()}"
            self.store.update_settings({"window_geometry": geometry})
        except Exception:
            pass
        self.backend.stop()
        self.root.after(150, self.root.destroy)

    def run(self) -> None:
        self.root.after(250, self._focus_window)
        if self._dump_path:
            self.root.after(1400, self._dump_geometry)
        if self._initial_view in {"clip", "screen"}:
            self._switch_view(self._initial_view)
        if self._demo_screen:
            self.root.after(1600, self._show_demo_frame)
        if self._demo_dialogs:
            for index, name in enumerate(self._demo_dialogs.split(",")):
                self.root.after(2200 + index * 4200, lambda n=name.strip(): self._open_demo(n))
        self.root.mainloop()

    def _open_demo(self, name: str) -> None:
        """Ouvre une feuille de démonstration (captures, vérification visuelle)."""
        for key in ("pairing", "guest", "tools", "settings", "add", "android", "cast"):
            self._close_dialog(key)
        if name == "pairing":
            self._show_pairing(
                {
                    "peer": {"id": "demo", "name": "iPhone de Léa", "platform": "ios", "host": "192.168.1.24"},
                    "sas": "418203",
                }
            )
        elif name == "guest":
            self._open_guest()
        elif name == "tools":
            self._open_tools()
        elif name == "settings":
            self._open_settings()
        elif name == "android":
            self._open_android()
        elif name == "cast":
            self._open_cast()
        elif name == "update":
            # état factice : capture de la feuille de mise à jour pour la doc
            self.backend.update = {
                "checked": True,
                "available": True,
                "installing": False,
                "progress": None,
                "version": "1.2.0",
                "current": VERSION,
                "notes": (
                    "Nouveautés\n\n"
                    "· Mise à jour signée et vérifiée avant installation\n"
                    "· Retour arrière en une commande\n"
                    "· Feuille de mise à jour avec les notes de version\n"
                    "· Corrections de stabilité sur Windows et Linux"
                ),
            }
            self._refresh_update_label()
            self._open_update()

    def _focus_window(self) -> None:
        try:
            self.root.deiconify()
            self.root.lift()
            self.root.attributes("-topmost", True)
            self.root.after(900, lambda: self.root.attributes("-topmost", False))
            if IS_MAC:
                try:
                    self.root.tk.call("tk::unsupported::MacWindowStyle", "appearance", self.root._w, "dark")
                except tk.TclError:
                    pass
                self.root.tk.call("tk::unsupported::MacWindowStyle", "style", self.root._w, "document", "closeBox")
        except tk.TclError:
            pass
        self.root.focus_force()

    def _dump_geometry(self) -> None:
        if not self._dump_path:
            return
        payload = f"{self.root.winfo_rootx()},{self.root.winfo_rooty()},{self.root.winfo_width()},{self.root.winfo_height()}"
        Path(self._dump_path).write_text(payload)


def _draw_mark(canvas: tk.Canvas, theme: Theme) -> None:
    """Le logo : une planète et son orbite inclinée, dessinées à la main."""
    cx, cy = 15, 15
    rx, ry, tilt = 13.5, 5.2, math.radians(-24)
    front, back = [], []
    for index in range(49):
        angle = 2 * math.pi * index / 48
        x = rx * math.cos(angle)
        y = ry * math.sin(angle)
        px = cx + x * math.cos(tilt) - y * math.sin(tilt)
        py = cy + x * math.sin(tilt) + y * math.cos(tilt)
        (front if math.sin(angle) < 0 else back).append((px, py))
    for points in (back, front):
        if len(points) > 1:
            canvas.create_line([c for point in points for c in point], fill="#5D74D6", width=1.2,
                               smooth=True, splinesteps=12)
    canvas.create_oval(cx - 5, cy - 5, cx + 5, cy + 5, fill=theme.accent, outline="")


def _draw_qr(canvas: tk.Canvas, url: str, size: int = 196, margin: int = 14) -> None:
    """Dessine la matrice du QR code directement sur un canevas."""
    canvas.delete("all")
    try:
        modules = qr.matrix(url, ecc="M")
    except ValueError:
        canvas.create_text(size / 2, size / 2, text="lien trop long pour un QR", fill="#666", font=("Helvetica", 9))
        return
    count = len(modules)
    cell = (size - margin * 2) / count
    canvas.create_rectangle(0, 0, size, size, fill="#FFFFFF", outline="")
    for y, row in enumerate(modules):
        for x, value in enumerate(row):
            if value:
                x1 = margin + x * cell
                y1 = margin + y * cell
                canvas.create_rectangle(x1, y1, x1 + cell + 0.6, y1 + cell + 0.6, fill="#000000", outline="")


def _platform_label(platform: str | None) -> str:
    return {
        "macos": "macOS",
        "windows": "Windows",
        "linux": "Linux",
        "android": "Android",
        "ios": "iOS",
    }.get((platform or "").lower(), "Appareil")


# ---------------------------------------------------------------------------
# Point d'entrée
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    import argparse

    # Capture audio native (CoreAudio), lancée par Orbit lui-même : le module
    # doit tourner dans son propre processus, voir orbit/audio_native.py.
    if "--audio-capture" in (sys.argv if argv is None else argv):
        from . import audio_native

        raise SystemExit(audio_native.main(sys.argv[1:] if argv is None else argv))

    # Assistant de mise à jour : `Orbit --apply-update <payload> <racine> <pid>`.
    # Il doit être reconnu avant argparse, puisque l'application empaquetée est
    # aussi le binaire qui exécute la bascule des fichiers (elle lève SystemExit).
    if updater.maybe_run_helper(sys.argv if argv is None else argv):
        return 0

    parser = argparse.ArgumentParser(prog="orbit-app", description="Orbit (application de bureau)")
    parser.add_argument("--home", help="dossier de configuration")
    parser.add_argument("--geometry", help="géométrie de la fenêtre, ex. 1020x680")
    parser.add_argument("--dump-geometry", help="écrit la position de la fenêtre (développement)")
    parser.add_argument("--demo-dialogs", help=argparse.SUPPRESS)
    parser.add_argument("--demo-screen", help=argparse.SUPPRESS)
    parser.add_argument("--view", choices=["clip", "screen"], help=argparse.SUPPRESS)
    parser.add_argument("--diagnose", action="store_true", help="affiche l'état du système et quitte")
    args = parser.parse_args(argv)

    store = Store(args.home)
    if args.diagnose:
        print(updater.diagnose(store))
        return 0
    app = OrbitApp(
        store,
        geometry=args.geometry,
        dump_geometry=args.dump_geometry,
        demo_dialogs=args.demo_dialogs,
        demo_screen=args.demo_screen,
        view=args.view,
    )
    app.run()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
