"""RISKHALIYEV REMOTE STUDIO - Windows companion (bridge), single file.

Phone <--ws/wss + secret key--> this bridge <--127.0.0.1--> Blender add-on.
Also serves index.html (next to this file) so the phone can open it from the bridge / tunnel URL.
Sections: configuration, security, Blender client, Cloudflare tunnel, web server.
"""
import argparse
import asyncio
import hmac
import io
import json
import os
import re
import secrets
import shutil
import socket
import struct
import sys
import time
import webbrowser
from collections import defaultdict
from pathlib import Path

import segno
from aiohttp import WSMsgType, web

# ======================= CONFIGURATION =======================
VERSION = "1.0.0"
APP_NAME = "RiskhaliyevRemoteStudio"


def data_dir() -> Path:
    override = os.environ.get("RRS_HOME")
    if override:
        base = Path(override)
    elif sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", str(Path.home()))) / APP_NAME
    else:
        base = Path.home() / ".riskhaliyev_remote_studio"
    base.mkdir(parents=True, exist_ok=True)
    return base


DEFAULTS = {
    "port": 8765,                 # phone-facing HTTP/WebSocket port
    "blender_port": 8766,         # loopback port opened by the Blender addon
    "token": "",                  # pairing token (generated on first run)
    "allowed_origins": ["https://riskhaliyev.github.io"],
    "tunnel": "quick",            # quick | named | off
    "tunnel_token": "",           # only for tunnel = named
    "public_url": "",             # only for tunnel = named (https://studio.example.com)
    "screen_fallback": True,      # grab the screen if the addon cannot stream
}


def _protect(path: Path) -> None:
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def load_config() -> dict:
    path = data_dir() / "config.json"
    cfg = dict(DEFAULTS)
    if path.exists():
        try:
            cfg.update(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
    changed = False
    if not cfg.get("token"):
        cfg["token"] = secrets.token_urlsafe(32)
        changed = True
    if changed or not path.exists():
        save_config(cfg)
    ensure_local_token()
    return cfg


def save_config(cfg: dict) -> None:
    path = data_dir() / "config.json"
    path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    _protect(path)


def rotate_token(cfg: dict) -> dict:
    cfg["token"] = secrets.token_urlsafe(32)
    save_config(cfg)
    return cfg


def local_token_path() -> Path:
    return data_dir() / "local_token.txt"


def ensure_local_token() -> str:
    """Shared secret between this bridge and the Blender addon (loopback only)."""
    p = local_token_path()
    if not p.exists() or not p.read_text(encoding="utf-8").strip():
        p.write_text(secrets.token_urlsafe(32), encoding="utf-8")
        _protect(p)
    return p.read_text(encoding="utf-8").strip()


def find_index_html() -> Path | None:
    here = Path(__file__).resolve().parent
    for p in (here / "index.html", here.parent / "index.html"):
        if p.exists():
            return p
    return None


# ======================= SECURITY =======================
NAME_RE = re.compile(r"^[\w .\-()\[\]]{1,100}$", re.UNICODE)

# kind: ("num", lo, hi) | ("int", lo, hi) | ("bool",) | ("name",) | ("enum", {..}) | ("vec2", lo, hi)
# a field listed in REQUIRED[cmd] must be present.
COMMANDS = {
    "ping": {"t": ("num", 0, 1e15)},
    "drive": {"move": ("vec2", -1, 1), "look": ("vec2", -1, 1),
              "updown": ("num", -1, 1), "roll": ("num", -1, 1)},
    "look_delta": {"dx": ("num", -3000, 3000), "dy": ("num", -3000, 3000)},
    "rotate": {"axis": ("enum", {"x", "y", "z"}), "deg": ("num", -360, 360)},
    "set_cam": {"speed": ("num", 0.01, 100), "sens": ("num", 5, 360),
                "smooth": ("num", 0, 0.98), "lens": ("num", 4, 500),
                "locked": ("bool",)},
    "cam_reset": {}, "focus": {},
    "view": {"name": ("enum", {"front", "back", "left", "right", "top", "bottom"})},
    "preset_list": {}, "preset_save": {"name": ("name",)},
    "preset_apply": {"name": ("name",)}, "preset_delete": {"name": ("name",)},
    "preset_rename": {"name": ("name",), "new_name": ("name",)},
    "frame": {"frame": ("int", -100000, 1000000), "step": ("int", -1000, 1000)},
    "play": {}, "pause": {},
    "anim_range": {"start": ("int", 0, 1000000), "end": ("int", 1, 1000000),
                   "fps": ("int", 1, 240)},
    "key_add": {}, "key_delete": {},
    "rec_start": {}, "rec_stop": {}, "preview": {}, "save": {},
    "scene_info": {},
    "switch_scene": {"name": ("name",)}, "switch_camera": {"name": ("name",)},
    "select_object": {"name": ("name",)},
    "stream": {"paused": ("bool",), "width": ("int", 160, 1920),
               "fps": ("int", 1, 30), "quality": ("int", 20, 95),
               "mode": ("enum", {"camera", "viewport"}),
               "shading": ("enum", {"solid", "material", "rendered"})},
}
REQUIRED = {
    "rotate": ["axis", "deg"], "view": ["name"], "preset_save": ["name"],
    "preset_apply": ["name"], "preset_delete": ["name"],
    "preset_rename": ["name", "new_name"], "switch_scene": ["name"],
    "switch_camera": ["name"], "select_object": ["name"],
}


def generate_token(n: int = 32) -> str:
    import secrets
    return secrets.token_urlsafe(n)


def verify_token(supplied, expected: str) -> bool:
    if not isinstance(supplied, str) or not expected:
        return False
    return hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8"))


def _num(v, lo, hi):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ValueError("number expected")
    if v != v or v in (float("inf"), float("-inf")):
        raise ValueError("finite number expected")
    return float(min(max(v, lo), hi))


def _check(spec, v):
    kind = spec[0]
    if kind == "num":
        return _num(v, spec[1], spec[2])
    if kind == "int":
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ValueError("integer expected")
        return int(_num(v, spec[1], spec[2]))
    if kind == "bool":
        if not isinstance(v, bool):
            raise ValueError("bool expected")
        return v
    if kind == "name":
        if not isinstance(v, str) or not NAME_RE.match(v):
            raise ValueError("invalid name")
        return v
    if kind == "enum":
        if v not in spec[1]:
            raise ValueError("invalid option")
        return v
    if kind == "vec2":
        if not isinstance(v, (list, tuple)) or len(v) != 2:
            raise ValueError("2-vector expected")
        return [_num(v[0], spec[1], spec[2]), _num(v[1], spec[1], spec[2])]
    raise ValueError("bad schema")


def validate_command(msg) -> dict:
    """Return a sanitised command dict or raise ValueError."""
    if not isinstance(msg, dict):
        raise ValueError("command must be an object")
    cmd = msg.get("cmd")
    if not isinstance(cmd, str) or cmd not in COMMANDS:
        raise ValueError("unknown command")
    out = {"cmd": cmd}
    schema = COMMANDS[cmd]
    for field, spec in schema.items():
        if field in msg:
            out[field] = _check(spec, msg[field])
    for field in REQUIRED.get(cmd, []):
        if field not in out:
            raise ValueError(f"missing field: {field}")
    if "id" in msg and isinstance(msg["id"], (int, str)) and len(str(msg["id"])) <= 32:
        out["id"] = msg["id"]
    return out


class RateLimiter:
    """Blocks an IP after `limit` failed logins within `window` seconds."""

    def __init__(self, limit=5, window=60.0, block=120.0, clock=time.monotonic):
        self.limit, self.window, self.block, self.clock = limit, window, block, clock
        self.fails = defaultdict(list)
        self.blocked_until = {}

    def blocked(self, ip: str) -> bool:
        until = self.blocked_until.get(ip, 0)
        if until > self.clock():
            return True
        self.blocked_until.pop(ip, None)
        return False

    def failure(self, ip: str) -> None:
        now = self.clock()
        self.fails[ip] = [t for t in self.fails[ip] if now - t < self.window] + [now]
        if len(self.fails[ip]) >= self.limit:
            self.blocked_until[ip] = now + self.block
            self.fails[ip].clear()

    def success(self, ip: str) -> None:
        self.fails.pop(ip, None)


# ======================= BLENDER CLIENT =======================
T_JSON, T_JPEG = 0, 1
MAX_FRAME = 8 * 1024 * 1024


def pack(kind: int, payload: bytes) -> bytes:
    return struct.pack(">BI", kind, len(payload)) + payload


class BlenderClient:
    def __init__(self, port, local_token, on_json, on_frame, on_status):
        self.port, self.local_token = port, local_token
        self.on_json, self.on_frame, self.on_status = on_json, on_frame, on_status
        self.writer = None
        self.connected = False
        self._stop = False

    async def send(self, obj: dict) -> bool:
        if not self.writer:
            return False
        try:
            self.writer.write(pack(T_JSON, json.dumps(obj).encode("utf-8")))
            await self.writer.drain()
            return True
        except (ConnectionError, OSError):
            return False

    async def run(self):
        delay = 1.0
        while not self._stop:
            try:
                reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
            except OSError:
                await asyncio.sleep(delay)
                delay = min(delay * 1.5, 5.0)
                continue
            delay = 1.0
            self.writer = writer
            await self.send({"cmd": "hello", "token": self.local_token})
            try:
                while True:
                    head = await reader.readexactly(5)
                    kind, length = struct.unpack(">BI", head)
                    if length > MAX_FRAME:
                        raise ValueError("frame too large")
                    payload = await reader.readexactly(length)
                    if kind == T_JSON:
                        msg = json.loads(payload.decode("utf-8"))
                        if msg.get("type") == "hello_ok":
                            self.connected = True
                            await self.on_status(True)
                        await self.on_json(msg)
                    elif kind == T_JPEG:
                        await self.on_frame(payload)
            except (asyncio.IncompleteReadError, ConnectionError, OSError, ValueError):
                pass
            finally:
                was = self.connected
                self.connected = False
                self.writer = None
                try:
                    writer.close()
                except Exception:
                    pass
                if was:
                    await self.on_status(False)
            await asyncio.sleep(1.0)

    def stop(self):
        self._stop = True


# ======================= CLOUDFLARE TUNNEL =======================
URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")


def find_cloudflared(data_dir: Path):
    for cand in (data_dir / "cloudflared.exe", data_dir / "cloudflared"):
        if cand.exists():
            return str(cand)
    return shutil.which("cloudflared")


class Tunnel:
    def __init__(self, cfg, data_dir, on_url):
        self.cfg, self.data_dir, self.on_url = cfg, data_dir, on_url
        self.url = ""
        self.state = "off"      # off | starting | up | missing | error
        self._proc = None
        self._stop = False

    async def run(self):
        mode = self.cfg.get("tunnel", "quick")
        if mode == "off":
            return
        exe = find_cloudflared(self.data_dir)
        if not exe:
            self.state = "missing"
            return
        port = self.cfg["port"]
        if mode == "named" and self.cfg.get("tunnel_token"):
            args = [exe, "tunnel", "--no-autoupdate", "run", "--token", self.cfg["tunnel_token"]]
            fixed = self.cfg.get("public_url", "").rstrip("/")
        else:
            args = [exe, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{port}"]
            fixed = ""
        flags = 0x08000000 if sys.platform == "win32" else 0   # CREATE_NO_WINDOW
        delay = 2.0
        while not self._stop:
            self.state = "starting"
            try:
                self._proc = await asyncio.create_subprocess_exec(
                    *args, stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.PIPE, creationflags=flags)
            except OSError:
                self.state = "error"
                await asyncio.sleep(10)
                continue
            if fixed:
                self.url, self.state = fixed, "up"
                await self.on_url(self.url)
            async for raw in self._proc.stderr:
                m = URL_RE.search(raw.decode("utf-8", "ignore"))
                if m and not fixed:
                    self.url, self.state = m.group(0), "up"
                    await self.on_url(self.url)
            await self._proc.wait()
            self.url, self.state = "", "starting"
            await self.on_url("")
            if self._stop:
                break
            await asyncio.sleep(delay)       # auto-reconnect
            delay = min(delay * 1.5, 30)

    def stop(self):
        self._stop = True
        if self._proc and self._proc.returncode is None:
            try:
                self._proc.terminate()
            except ProcessLookupError:
                pass


# ======================= WEB SERVER =======================
LOOPBACK = {"127.0.0.1", "::1", "localhost"}
PROXY_HEADERS = ("CF-Connecting-IP", "CF-Ray", "X-Forwarded-For", "Forwarded")


def lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def client_ip(request) -> str:
    return request.headers.get("CF-Connecting-IP") or request.remote or "?"


class Bridge:
    def __init__(self, cfg):
        self.cfg = cfg
        self.limiter = RateLimiter()
        self.clients = {}          # ws -> {"busy": bool}
        self.last_state = {}
        self.stream = {"paused": False, "fps": 10}
        self.last_frame = 0.0
        self.remote_url = ""
        self.blender = BlenderClient(cfg["blender_port"], ensure_local_token(),
                                     self.on_blender_json, self.on_blender_frame,
                                     self.on_blender_status)
        self.tunnel = Tunnel(cfg, data_dir(), self.on_tunnel_url)

    # ---- fan-out to phones -------------------------------------------------
    async def broadcast_json(self, obj):
        text = json.dumps(obj)
        for ws in list(self.clients):
            try:
                await ws.send_str(text)
            except ConnectionError:
                pass

    async def broadcast_frame(self, data: bytes):
        self.last_frame = time.monotonic()
        for ws, info in list(self.clients.items()):
            if info["busy"]:
                continue                       # drop frames for slow phones
            info["busy"] = True
            asyncio.ensure_future(self._send_frame(ws, info, data))

    async def _send_frame(self, ws, info, data):
        try:
            await ws.send_bytes(data)
        except (ConnectionError, RuntimeError):
            pass
        finally:
            info["busy"] = False

    async def on_blender_json(self, msg):
        if msg.get("type") == "state":
            self.last_state = msg
        await self.broadcast_json(msg)

    async def on_blender_frame(self, data):
        await self.broadcast_frame(data)

    async def on_blender_status(self, up):
        await self.broadcast_json({"type": "bridge", "blender": up, "remote_url": self.remote_url})

    async def on_tunnel_url(self, url):
        self.remote_url = url
        await self.broadcast_json({"type": "bridge", "blender": self.blender.connected,
                                   "remote_url": url})
        if url:
            print(f"[remote] {url}")

    # ---- optional screen-capture fallback (only if the addon sends no frames) ----
    async def screen_fallback(self):
        try:
            import mss
            from PIL import Image
        except ImportError:
            return
        loop = asyncio.get_running_loop()

        def grab(width, quality):
            with mss.mss() as sct:
                shot = sct.grab(sct.monitors[1])
                img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
            img.thumbnail((width, width * 2))
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=quality)
            return buf.getvalue()

        while True:
            fps = max(1, int(self.stream.get("fps", 10)))
            await asyncio.sleep(1 / min(fps, 8))
            if (not self.clients or self.stream.get("paused") or self.blender.connected
                    and time.monotonic() - self.last_frame < 3):
                continue
            if not self.blender.connected and not self.cfg.get("screen_fallback"):
                continue
            try:
                data = await loop.run_in_executor(
                    None, grab, int(self.stream.get("width", 960)), int(self.stream.get("quality", 60)))
                await self.broadcast_frame(data)
            except Exception:
                await asyncio.sleep(2)

    # ---- HTTP handlers -----------------------------------------------------
    def is_local_request(self, request) -> bool:
        host = request.host.split(":")[0].strip("[]")
        return (request.remote in LOOPBACK and host in LOOPBACK
                and not any(h in request.headers for h in PROXY_HEADERS))

    async def index(self, request):
        p = find_index_html()
        if not p:
            return web.Response(status=404, text="index.html not found next to the bridge")
        return web.FileResponse(p, headers={"Cache-Control": "no-store"})

    async def health(self, request):
        return web.json_response({"ok": True, "blender": self.blender.connected,
                                  "version": VERSION})

    def urls(self):
        token = self.cfg["token"]
        out = [("Local Wi-Fi", f"http://{lan_ip()}:{self.cfg['port']}/#t={token}")]
        if self.remote_url:
            out.append(("Internet (remote)", f"{self.remote_url}/#t={token}"))
        return out

    async def pair(self, request):
        if not self.is_local_request(request):
            return web.Response(status=403, text="Pairing page is only available on this PC")
        cards = ""
        for label, url in self.urls():
            svg = segno.make(url, error="m").svg_inline(scale=5, dark="#0b0b0c", light="#ffffff", border=2)
            cards += f"<div class=c><h2>{label}</h2>{svg}<p>{url.split('#')[0]}</p></div>"
        state = "connected" if self.blender.connected else "waiting for Blender addon"
        tun = self.tunnel.state
        note = {"missing": "cloudflared not found - remote mode off (run install.bat again).",
                "starting": "Starting internet tunnel...", "error": "Tunnel error."}.get(tun, "")
        html = f"""<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<meta http-equiv=refresh content=6><title>Pair - RISKHALIYEV REMOTE STUDIO</title>
<style>body{{background:#0b0b0c;color:#eee;font:16px system-ui;text-align:center;padding:24px}}
h1{{color:#d4af37;letter-spacing:.12em;font-size:20px}}.c{{display:inline-block;margin:12px;padding:16px;background:#17171a;border:1px solid #3a3320;border-radius:16px}}
.c svg{{background:#fff;border-radius:8px}}p{{color:#999;font-size:13px}}</style>
<h1>RISKHALIYEV REMOTE STUDIO</h1><p>Scan with your phone camera. Keep this page private - it contains your pairing key.</p>
{cards}<p>Blender: {state}. {note}</p>"""
        return web.Response(text=html, content_type="text/html", headers={"Cache-Control": "no-store"})

    # ---- WebSocket ---------------------------------------------------------
    async def ws(self, request):
        ip = client_ip(request)
        origin = request.headers.get("Origin")
        if origin:
            same = origin.split("://", 1)[-1] == request.host
            if not same and origin not in self.cfg["allowed_origins"]:
                return web.Response(status=403, text="origin not allowed")
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=64 * 1024)
        await ws.prepare(request)
        if self.limiter.blocked(ip):
            await ws.send_json({"type": "error", "error": "too many attempts, try later"})
            await ws.close()
            return ws
        try:
            first = await asyncio.wait_for(ws.receive(), timeout=8)
            data = json.loads(first.data) if first.type == WSMsgType.TEXT else {}
        except (asyncio.TimeoutError, ValueError):
            data = {}
        if data.get("cmd") != "auth" or not verify_token(data.get("token"), self.cfg["token"]):
            self.limiter.failure(ip)
            await ws.send_json({"type": "auth_failed"})
            await ws.close()
            return ws
        self.limiter.success(ip)
        self.clients[ws] = {"busy": False}
        await ws.send_json({"type": "hello", "version": VERSION,
                            "blender": self.blender.connected, "remote_url": self.remote_url})
        if self.last_state:
            await ws.send_json(self.last_state)
        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                await self.handle_command(ws, msg.data)
        finally:
            self.clients.pop(ws, None)
            if self.blender.connected:           # safety: never leave the camera drifting
                await self.blender.send({"cmd": "drive", "move": [0, 0], "look": [0, 0],
                                         "updown": 0, "roll": 0})
        return ws

    async def handle_command(self, ws, raw):
        try:
            cmd = validate_command(json.loads(raw))
        except ValueError as e:
            await ws.send_json({"type": "error", "error": str(e)})
            return
        if cmd["cmd"] == "ping":
            await ws.send_json({"type": "pong", "t": cmd.get("t", 0)})
            return
        if cmd["cmd"] == "stream":
            self.stream.update({k: v for k, v in cmd.items() if k != "cmd"})
        if not self.blender.connected:
            await ws.send_json({"type": "error", "error": "Blender is not connected"})
            return
        await self.blender.send(cmd)


def build_app(bridge):
    app = web.Application()
    app.add_routes([web.get("/", bridge.index), web.get("/health", bridge.health),
                    web.get("/pair", bridge.pair), web.get("/ws", bridge.ws)])
    return app


async def amain(args):
    cfg = load_config()
    if args.rotate_token:
        cfg = rotate_token(cfg)
        print("Pairing token rotated: old phones must pair again.")
    if args.port:
        cfg["port"] = args.port
    bridge = Bridge(cfg)
    app = build_app(bridge)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", cfg["port"]).start()
    print(f"RISKHALIYEV REMOTE STUDIO bridge {VERSION} on port {cfg['port']}")
    print(f"Pairing page: http://127.0.0.1:{cfg['port']}/pair")
    tasks = [asyncio.create_task(bridge.blender.run()), asyncio.create_task(bridge.tunnel.run()),
             asyncio.create_task(bridge.screen_fallback())]
    if not args.no_browser:
        webbrowser.open(f"http://127.0.0.1:{cfg['port']}/pair")
    try:
        await asyncio.gather(*tasks)
    finally:
        bridge.tunnel.stop()
        await runner.cleanup()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--rotate-token", action="store_true")
    ap.add_argument("--port", type=int)
    args = ap.parse_args()
    try:
        asyncio.run(amain(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    sys.exit(main())
