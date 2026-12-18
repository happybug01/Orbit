"""Serveur HTTP local : interface d'Orbit, événements temps réel et page invitée."""

from __future__ import annotations

import asyncio
import json
import logging
import mimetypes
import secrets
import time
import uuid
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

from . import system
from .config import VERSION, Store
from .node import Node, safe_filename, unique_path

log = logging.getLogger("orbit.http")

WEB_DIR = Path(__file__).parent / "web"
UI_PORT = 47802
MAX_JSON = 2 * 1024 * 1024
MAX_UPLOAD = 8 * 1024 * 1024 * 1024


class HttpError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


class Request:
    __slots__ = ("method", "path", "query", "headers", "reader")

    def __init__(self, method, path, query, headers, reader):
        self.method = method
        self.path = path
        self.query = query
        self.headers = headers
        self.reader = reader

    @property
    def token(self) -> str | None:
        if "t" in self.query:
            values = self.query["t"]
            return values[0] if values else None
        header = self.headers.get("x-orbit-token")
        if header:
            return header
        cookie = self.headers.get("cookie", "")
        for part in cookie.split(";"):
            name, _, value = part.strip().partition("=")
            if name == "orbit_token":
                return value
        return None

    def q(self, name: str, default: str = "") -> str:
        values = self.query.get(name)
        return values[0] if values else default


class HttpApp:
    def __init__(self, store: Store, node: Node, bind: str = "0.0.0.0", updates: dict | None = None):
        self.store = store
        self.node = node
        self.updates = updates or {}
        self.bind = bind
        self.port = int(store.ui_port)
        self.guest_tokens: dict[str, dict] = {}
        self._server: asyncio.Server | None = None
        self._started = time.time()

    # ------------------------------------------------------------------
    # Cycle de vie
    # ------------------------------------------------------------------
    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, self.bind, self.port)
        log.info("interface en ligne sur http://127.0.0.1:%d", self.port)

    async def stop(self) -> None:
        if self._server:
            self._server.close()
            try:
                await self._server.wait_closed()
            except Exception:
                pass

    def ui_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/?t={self.store.ui_token}"

    def guest_url(self, ttl: float = 3600) -> dict:
        for token, info in list(self.guest_tokens.items()):
            if info["expires"] < time.time():
                self.guest_tokens.pop(token, None)
        token = secrets.token_urlsafe(9)
        self.guest_tokens[token] = {"expires": time.time() + ttl, "created": time.time(), "uploads": 0}
        url = f"http://{system.primary_ip()}:{self.port}/join?t={token}"
        return {"token": token, "url": url, "expires_in": ttl}

    # ------------------------------------------------------------------
    # Auth
    # ------------------------------------------------------------------
    def _role(self, request: Request) -> str | None:
        token = request.token
        if not token:
            return None
        if secrets.compare_digest(token, self.store.ui_token):
            return "ui"
        info = self.guest_tokens.get(token)
        if info and info["expires"] > time.time():
            return "guest"
        return None

    # ------------------------------------------------------------------
    # Boucle HTTP
    # ------------------------------------------------------------------
    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request = await self._read_request(reader)
            if request is None:
                return
            await self._route(request, writer)
        except HttpError as exc:
            try:
                await self._send_json(writer, exc.status, {"ok": False, "error": exc.message})
            except (OSError, ConnectionError):
                pass
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        except Exception as exc:  # pragma: no cover - défensif
            log.exception("requête en échec: %s", exc)
            try:
                await self._send_json(writer, 500, {"ok": False, "error": "erreur interne"})
            except (OSError, ConnectionError):
                pass
        finally:
            try:
                await writer.drain()
            except (OSError, ConnectionError):
                pass
            writer.close()
            try:
                await writer.wait_closed()
            except (OSError, ConnectionError):
                pass

    async def _read_request(self, reader: asyncio.StreamReader) -> Request | None:
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=15)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError):
            return None
        if len(head) > 32768:
            raise HttpError(431, "en-têtes trop volumineux")
        try:
            text = head.decode("iso-8859-1")
            lines = text.split("\r\n")
            method, target, _ = lines[0].split(" ", 2)
        except (ValueError, UnicodeDecodeError):
            raise HttpError(400, "requête invalide")
        headers: dict[str, str] = {}
        for line in lines[1:]:
            if not line:
                continue
            name, _, value = line.partition(":")
            headers[name.strip().lower()] = value.strip()
        parsed = urlparse(target)
        query = parse_qs(parsed.query)
        return Request(method.upper(), unquote(parsed.path), query, headers, reader)

    # ------------------------------------------------------------------
    # Réponses
    # ------------------------------------------------------------------
    async def _send(self, writer, status: int, body: bytes, ctype: str, extra: dict | None = None):
        reason = {
            200: "OK",
            204: "No Content",
            400: "Bad Request",
            401: "Unauthorized",
            403: "Forbidden",
            404: "Not Found",
            405: "Method Not Allowed",
            413: "Payload Too Large",
            500: "Internal Server Error",
            503: "Service Unavailable",
        }.get(status, "OK")
        fields = {
            "Content-Type": ctype,
            "Content-Length": str(len(body)),
            "Connection": "close",
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
        }
        fields.update(extra or {})
        lines = [f"HTTP/1.1 {status} {reason}"] + [f"{k}: {v}" for k, v in fields.items()]
        writer.write(("\r\n".join(lines) + "\r\n\r\n").encode("iso-8859-1") + body)
        await writer.drain()

    async def _send_json(self, writer, status: int, payload):
        await self._send(
            writer,
            status,
            json.dumps(payload, ensure_ascii=False, default=str).encode(),
            "application/json; charset=utf-8",
        )

    async def _send_file(self, writer, path: Path, ctype: str | None = None, download_name: str | None = None):
        try:
            data = await asyncio.to_thread(path.read_bytes)
        except OSError:
            raise HttpError(404, "fichier introuvable")
        extra = {}
        if download_name:
            extra["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(download_name)}"
        await self._send(writer, 200, data, ctype or mimetypes.guess_type(path.name)[0] or "application/octet-stream", extra)

    # ------------------------------------------------------------------
    # Routage
    # ------------------------------------------------------------------
    async def _route(self, request: Request, writer) -> None:
        path = request.path
        role = self._role(request)

        if request.method == "GET" and path in {"/", "/index.html"}:
            if role != "ui":
                await self._send(writer, 401, LOGIN_PAGE.encode(), "text/html; charset=utf-8")
                return
            await self._send(writer, 200, (WEB_DIR / "index.html").read_bytes(), "text/html; charset=utf-8",
                             {"Content-Security-Policy": CSP,
                              "Set-Cookie": f"orbit_token={self.store.ui_token}; Path=/; SameSite=Strict"})
            return

        if request.method == "GET" and path == "/join":
            info = self.guest_tokens.get(request.q("t"))
            if not info or info["expires"] < time.time():
                await self._send(writer, 403, GUEST_EXPIRED.encode(), "text/html; charset=utf-8")
                return
            await self._send(writer, 200, (WEB_DIR / "join.html").read_bytes(), "text/html; charset=utf-8",
                             {"Content-Security-Policy": CSP})
            return

        if request.method == "GET" and path.startswith("/static/"):
            await self._static(path[len("/static/"):], writer)
            return

        if request.method == "GET" and path == "/favicon.svg":
            await self._send(writer, 200, FAVICON.encode(), "image/svg+xml")
            return

        if path.startswith("/api/"):
            if role is None:
                if path == "/api/ping":
                    await self._send_json(writer, 200, {"ok": True, "app": "Orbit", "version": VERSION})
                    return
                await self._send_json(writer, 401, {"ok": False, "error": "jeton invalide"})
                return

        if request.method == "GET" and path in {"/api/state", "/api/events"}:
            if role != "ui":
                await self._send_json(writer, 403, {"ok": False, "error": "jeton d'interface requis"})
                return
            if path == "/api/state":
                await self._send_json(writer, 200, self.public_state())
            else:
                await self._stream_events(writer)
            return

        if request.method == "GET" and path.startswith("/api/file/"):
            transfer_id = path[len("/api/file/"):]
            transfer = self.node.transfers.get(transfer_id)
            if not transfer or transfer.get("direction") != "in":
                raise HttpError(404, "transfert inconnu")
            target = Path(transfer["path"])
            if not target.is_file():
                raise HttpError(404, "fichier absent")
            await self._send_file(writer, target, download_name=target.name)
            return

        if request.method == "GET" and path == "/api/screen/frame":
            if role != "ui":
                await self._send_json(writer, 403, {"ok": False, "error": "jeton d'interface requis"})
                return
            frame = self.node.latest_frame()
            if not frame:
                raise HttpError(404, "aucune trame disponible")
            meta = self.node.frame_meta()
            await self._send(writer, 200, frame, "image/png", {
                "Cache-Control": "no-store",
                "X-Orbit-At": f"{float(meta.get('at') or 0):.3f}",
                "X-Orbit-Seq": str(int(meta.get("seq") or 0)),
            })
            return

        if request.method == "GET" and path == "/api/screen/audio":
            if role != "ui":
                await self._send_json(writer, 403, {"ok": False, "error": "jeton d'interface requis"})
                return
            try:
                since = int(request.q("since") or 0)
            except (TypeError, ValueError):
                since = 0
            chunk = self.node.audio_chunk(since)
            if not chunk:
                await self._send(writer, 204, b"", "application/json")
                return
            await self._send_json(writer, 200, {"ok": True, **chunk})
            return

        if request.method == "GET" and path == "/api/qr.svg":
            await self._qr(request, writer)
            return

        if request.method == "POST" and path == "/api/action":
            payload = await self._json_body(request)
            result = await self.action(payload, role)
            await self._send_json(writer, 200, result)
            return

        if request.method == "POST" and path == "/api/upload":
            if role != "ui":
                raise HttpError(403, "envoi réservé à l'interface")
            await self._receive_upload(request, writer, guest=False)
            return

        if request.method == "POST" and path == "/api/guest/upload":
            if role != "guest":
                raise HttpError(403, "jeton invité requis")
            await self._receive_upload(request, writer, guest=True)
            return

        if request.method == "POST" and path == "/api/guest/text":
            if role != "guest":
                raise HttpError(403, "jeton invité requis")
            body = await self._body_bytes(request, limit=64 * 1024)
            text = body.decode("utf-8", "replace")
            await self.node.apply_clipboard_local(text)
            result = await self.node.push_clipboard(text)
            token = request.token or ""
            if token in self.guest_tokens:
                self.guest_tokens[token]["last_text"] = time.time()
            await self._send_json(writer, 200, {"ok": True, **result})
            return

        if request.method == "GET" and path == "/api/guest/state":
            if role != "guest":
                raise HttpError(403, "jeton invité requis")
            text = await asyncio.to_thread(system.clipboard_get_text) or ""
            await self._send_json(
                writer,
                200,
                {
                    "device": {"name": self.store.name, "platform": self.node.store.peer_info()["platform"]},
                    "clipboard": text[-8000:],
                    "receive_dir": str(self.node.receive_dir),
                },
            )
            return

        raise HttpError(404, "route inconnue")

    async def _static(self, name: str, writer) -> None:
        if "/" in name or "\\" in name or name.startswith("."):
            raise HttpError(404, "fichier inconnu")
        target = WEB_DIR / name
        if not target.is_file():
            raise HttpError(404, "fichier inconnu")
        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        if name.endswith((".js", ".css", ".html")):
            ctype += "; charset=utf-8"
        await self._send(writer, 200, await asyncio.to_thread(target.read_bytes), ctype)

    async def _qr(self, request: Request, writer) -> None:
        url = request.q("url") or self.guest_url()["url"]
        try:
            from . import qr  # module optionnel

            svg = await asyncio.to_thread(qr.svg, url, 260)
        except Exception:
            raise HttpError(503, "générateur de QR indisponible")
        await self._send(writer, 200, svg.encode(), "image/svg+xml")

    # ------------------------------------------------------------------
    # Corps de requête
    # ------------------------------------------------------------------
    async def _body_bytes(self, request: Request, limit: int = MAX_JSON) -> bytes:
        length = int(request.headers.get("content-length") or 0)
        if length > limit:
            raise HttpError(413, "corps trop volumineux")
        if length <= 0:
            return b""
        return await request.reader.readexactly(length)

    async def _json_body(self, request: Request) -> dict:
        data = await self._body_bytes(request)
        if not data:
            return {}
        try:
            payload = json.loads(data.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise HttpError(400, "JSON invalide")
        if not isinstance(payload, dict):
            raise HttpError(400, "objet JSON attendu")
        return payload

    async def _receive_upload(self, request: Request, writer, guest: bool) -> None:
        length = int(request.headers.get("content-length") or 0)
        if length <= 0:
            raise HttpError(411, "Content-Length requis")
        if length > MAX_UPLOAD:
            raise HttpError(413, "fichier trop volumineux")
        raw_name = request.q("name") or request.headers.get("x-orbit-filename") or "fichier"
        name = safe_filename(unquote(raw_name))
        peer_id = request.q("peer")
        temp = self.node.receive_dir / f".orbit-upload-{uuid.uuid4().hex[:8]}"
        written = 0
        try:
            handle = await asyncio.to_thread(open, temp, "wb")
            try:
                while written < length:
                    chunk = await request.reader.read(min(256 * 1024, length - written))
                    if not chunk:
                        break
                    await asyncio.to_thread(handle.write, chunk)
                    written += len(chunk)
            finally:
                await asyncio.to_thread(handle.close)
            if written != length:
                raise HttpError(400, "envoi interrompu")

            if guest:
                target = unique_path(self.node.receive_dir, name)
                await asyncio.to_thread(temp.replace, target)
                token = request.token or ""
                if token in self.guest_tokens:
                    self.guest_tokens[token]["uploads"] += 1
                self.node.log_activity("file", f"« {target.name} » reçu d'un invité web")
                if self.store.settings.get("notifications", True):
                    await asyncio.to_thread(system.notify, "Orbit · Invité web", f"{target.name} reçu")
                await self._send_json(writer, 200, {"ok": True, "name": target.name})
                return

            if not peer_id or peer_id not in self.node.sessions:
                target = unique_path(self.node.receive_dir, name)
                await asyncio.to_thread(temp.replace, target)
                await self._send_json(
                    writer, 200, {"ok": True, "local": True, "name": target.name,
                                  "note": "appareil non connecté : fichier conservé localement"}
                )
                return
            result = await self.node.send_file(peer_id, path=str(temp), name=name)
            await asyncio.to_thread(temp.unlink, True)
            await self._send_json(writer, 200, result)
        finally:
            if temp.exists():
                try:
                    await asyncio.to_thread(temp.unlink, True)
                except OSError:
                    pass

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
    async def action(self, payload: dict, role: str | None) -> dict:
        action = str(payload.get("action") or "")
        peer = payload.get("peer")
        if role == "guest":
            raise HttpError(403, "action réservée à l'interface")
        try:
            if action == "clipboard.push":
                return await self.node.push_clipboard(str(payload.get("text") or ""))
            if action == "clipboard.apply":
                return await self.node.apply_clipboard_local(str(payload.get("text") or ""))
            if action == "clipboard.copy":  # relit le presse-papiers local
                text = await asyncio.to_thread(system.clipboard_get_text) or ""
                return {"ok": True, "text": text}
            if action == "file.send":
                return await self.node.send_file(
                    str(peer), path=payload.get("path"), name=payload.get("name")
                )
            if action == "notify.send":
                return await self.node.send_notification(
                    str(payload.get("title") or "Orbit"),
                    str(payload.get("body") or ""),
                    str(peer) if peer else None,
                )
            if action == "handoff.send":
                url = str(payload.get("url") or "").strip()
                if not url:
                    return {"ok": False, "error": "URL vide"}
                return await self.node.send_handoff(url, str(peer) if peer else None)
            if action == "input.text":
                return await self.node.remote_type(str(peer), str(payload.get("text") or ""))
            if action == "input.key":
                return await self.node.remote_key(str(peer), str(payload.get("key") or ""))
            if action == "pair.confirm":
                return await self.node.confirm_pairing(str(peer), bool(payload.get("accept", True)))
            if action == "peer.connect":
                host = str(payload.get("host") or "").strip()
                port = int(payload.get("port") or self.store.port)
                if not host:
                    return {"ok": False, "error": "adresse manquante"}
                return await self.node.connect(host, port)
            if action == "peer.forget":
                return await self.node.forget_peer(str(peer))
            if action == "settings.update":
                settings = await self.node.update_settings(payload.get("settings") or {})
                return {"ok": True, "settings": settings}
            if action == "device.rename":
                return await self.node.rename(str(payload.get("name") or ""))
            if action == "guest.link":
                return {"ok": True, **self.guest_url()}
            if action == "android.discover":
                return {"ok": True, **await self.node.android_discover()}
            if action == "android.pair":
                return await self.node.android_pair(
                    str(payload.get("address") or ""),
                    str(payload.get("code") or ""),
                    str(payload.get("name") or ""),
                )
            if action == "android.connect":
                return await self.node.android_connect(
                    str(payload.get("address") or payload.get("peer") or ""),
                    str(payload.get("name") or ""),
                )
            if action == "android.disconnect":
                return await self.node.android_disconnect(
                    str(payload.get("peer") or payload.get("serial") or payload.get("address") or "")
                )
            if action == "android.forget":
                return await self.node.android_forget(
                    str(payload.get("peer") or payload.get("serial") or payload.get("address") or "")
                )
            if action == "cast.scan":
                return await self.node.cast_scan()
            if action == "cast.connect":
                return await self.node.cast_connect(
                    str(payload.get("host") or ""),
                    str(payload.get("code") or ""),
                    bool(payload.get("control", True)),
                    int(payload.get("width") or 0) or None,
                )
            if action == "screen.request":
                peer_id = str(payload.get("peer") or "")
                return {"ok": True, **await self.node.request_screen(
                    peer_id, bool(payload.get("control")), bool(payload.get("audio")),
                    int(payload.get("width") or 0) or None)}
            if action == "screen.answer":
                return {"ok": True, **await self.node.answer_screen(
                    bool(payload.get("accept")), bool(payload.get("control")),
                    bool(payload.get("audio")))}
            if action == "screen.stop":
                return {"ok": True, **await self.node.stop_screen()}
            if action == "control.send":
                event = {"action": str(payload.get("mode") or "click")}
                for key in ("x", "y", "button", "count", "amount", "keys", "text"):
                    if key in payload:
                        event[key] = payload[key]
                mode = event.pop("action")
                return {"ok": True, **await self.node.send_control(mode, event)}
            if action == "update.check":
                if not self.updates.get("check"):
                    return {"ok": False, "error": "mise à jour non disponible"}
                return {"ok": True, **(await self.updates["check"]())}
            if action == "update.install":
                if not self.updates.get("install"):
                    return {"ok": False, "error": "mise à jour non disponible"}
                return {"ok": True, **(await self.updates["install"]())}
            if action == "update.status":
                if not self.updates.get("state"):
                    return {"ok": False, "error": "mise à jour non disponible"}
                return {"ok": True, "update": self.updates["state"]()}
            if action == "discovery.announce":
                if self.node.discovery:
                    self.node.discovery.announce()
                count = len(self.node.discovery.peers) if self.node.discovery else 0
                return {"ok": True, "peers": count}
            if action == "ping":
                return {"ok": True, "ts": time.time()}
            return {"ok": False, "error": f"action inconnue: {action}"}
        except (ValueError, OSError) as exc:
            return {"ok": False, "error": str(exc)}

    # ------------------------------------------------------------------
    # État & SSE
    # ------------------------------------------------------------------
    def public_state(self) -> dict:
        state = self.node.state()
        state["ui"] = {"port": self.port, "started_at": self._started}
        state["guest"] = {"active": len(self.guest_tokens)}
        if self.updates.get("state"):
            state["update"] = self.updates["state"]()
        return state

    async def _stream_events(self, writer) -> None:
        queue = self.node.subscribe()
        try:
            head = (
                "HTTP/1.1 200 OK\r\n"
                "Content-Type: text/event-stream\r\n"
                "Cache-Control: no-store\r\n"
                "Connection: close\r\n"
                "X-Accel-Buffering: no\r\n"
                "X-Content-Type-Options: nosniff\r\n"
                "\r\n"
            )
            writer.write(head.encode("iso-8859-1"))
            # Pas de Content-Length : le flux se termine à la fermeture.
            writer.write(
                b"retry: 2000\n\n"
                + b"event: state\ndata: "
                + json.dumps(self.public_state(), ensure_ascii=False, default=str).encode()
                + b"\n\n"
            )
            await writer.drain()
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=20)
                except asyncio.TimeoutError:
                    writer.write(b": keepalive\n\n")
                    await writer.drain()
                    continue
                payload = json.dumps(event, ensure_ascii=False, default=str)
                writer.write(f"event: {event.get('type', 'message')}\ndata: {payload}\n\n".encode())
                await writer.drain()
        except (ConnectionError, OSError, asyncio.CancelledError):
            pass
        finally:
            self.node.unsubscribe(queue)


CSP = (
    "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; "
    "script-src 'self'; connect-src 'self'; font-src 'self' data:"
)

LOGIN_PAGE = """<!doctype html><html lang="fr"><head><meta charset="utf-8">
<title>Orbit</title><meta name="viewport" content="width=device-width,initial-scale=1">
<style>body{background:#08090c;color:#e8e8ed;font-family:-apple-system,system-ui,sans-serif;
display:grid;place-items:center;height:100vh;margin:0;text-align:center}
div{max-width:420px;padding:32px}a{color:#7ab8ff}</style></head>
<body><div><h1>Orbit</h1><p>Cette page demande un jeton d'accès.</p>
<p>Ouvre le lien affiché par <code>orbit start</code> dans ton terminal.</p></div></body></html>"""

GUEST_EXPIRED = """<!doctype html><html lang="fr"><head><meta charset="utf-8">
<title>Orbit</title><meta name="viewport" content="width=device-width,initial-scale=1">
<style>body{background:#08090c;color:#e8e8ed;font-family:-apple-system,system-ui,sans-serif;
display:grid;place-items:center;height:100vh;margin:0;text-align:center}div{max-width:420px;padding:32px}</style>
</head><body><div><h1>Lien expiré</h1>
<p>Demande un nouveau lien depuis l'application Orbit.</p></div></body></html>"""

FAVICON = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
<stop offset="0" stop-color="#6ea8ff"/><stop offset="1" stop-color="#a06cff"/></linearGradient></defs>
<rect width="64" height="64" rx="16" fill="#0b0c10"/>
<circle cx="32" cy="32" r="13" fill="url(#g)"/>
<ellipse cx="32" cy="32" rx="26" ry="10" fill="none" stroke="url(#g)" stroke-opacity="0.9" stroke-width="3"
 transform="rotate(-25 32 32)"/></svg>"""
