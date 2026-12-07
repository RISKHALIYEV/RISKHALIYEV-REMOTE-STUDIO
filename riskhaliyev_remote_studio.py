bl_info = {
    "name": "RISKHALIYEV Remote Studio",
    "author": "RISKHALIYEV",
    "version": (1, 0, 0),
    "blender": (3, 0, 0),
    "location": "3D Viewport > Sidebar (N) > Remote Studio",
    "description": "Control the Blender camera, timeline and live viewport from a phone",
    "category": "3D View",
}
# Single-file add-on. Sections: connection, camera maths + control, animation, scene, stream, commands, UI.
import hmac
import json
import math
import os
import queue
import socket
import struct
import sys
import tempfile
import threading
import time
from pathlib import Path

try:
    import bpy
except ImportError:          # lets the pure-Python parts be unit-tested outside Blender
    bpy = None

# ======================= CONNECTION =======================
T_JSON, T_JPEG = 0, 1
MAX_MSG = 64 * 1024


def data_dir() -> Path:
    override = os.environ.get("RRS_HOME")
    if override:
        return Path(override)
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", str(Path.home()))) / "RiskhaliyevRemoteStudio"
    return Path.home() / ".riskhaliyev_remote_studio"


def read_local_token() -> str:
    try:
        return (data_dir() / "local_token.txt").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _recv_exact(sock, n):
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("closed")
        buf += chunk
    return buf


class Server:
    def __init__(self):
        self.inbox = queue.Queue()
        self.client = None
        self.authed = False
        self.new_client = False        # set when a bridge just authenticated
        self._lock = threading.Lock()
        self._sock = None
        self._running = False

    @property
    def connected(self):
        return self.client is not None and self.authed

    def start(self, port):
        if self._running:
            return True
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))          # loopback only, never 0.0.0.0
        except OSError:
            s.close()
            return False
        s.listen(1)
        self._sock, self._running = s, True
        threading.Thread(target=self._accept_loop, daemon=True).start()
        return True

    def stop(self):
        self._running = False
        self._drop()
        sock, self._sock = self._sock, None
        if sock:
            try:                                  # wake the thread blocked in accept()
                port = sock.getsockname()[1]
                socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass

    def _drop(self):
        with self._lock:
            c, self.client, self.authed = self.client, None, False
        if c:
            try:
                c.shutdown(socket.SHUT_RDWR)      # wakes the blocked reader thread, signals the bridge
            except OSError:
                pass
            try:
                c.close()
            except OSError:
                pass

    def _accept_loop(self):
        while self._running:
            try:
                conn, addr = self._sock.accept()
            except OSError:
                return
            if not self._running or addr[0] != "127.0.0.1":
                conn.close()
                if not self._running:
                    return
                continue
            self._drop()
            conn.settimeout(None)
            self.client = conn
            threading.Thread(target=self._reader, args=(conn,), daemon=True).start()

    def _reader(self, conn):
        try:
            conn.settimeout(5)
            kind, length = struct.unpack(">BI", _recv_exact(conn, 5))
            if kind != T_JSON or length > MAX_MSG:
                raise ConnectionError("bad hello")
            hello = json.loads(_recv_exact(conn, length).decode("utf-8"))
            expected = read_local_token()
            tok = hello.get("token", "")
            if (hello.get("cmd") != "hello" or not expected or not isinstance(tok, str)
                    or not hmac.compare_digest(tok.encode(), expected.encode())):
                raise ConnectionError("auth failed")
            conn.settimeout(1.0)               # bounded sends keep Blender responsive
            self.authed = True
            self.send_json({"type": "hello_ok"})
            self.new_client = True
            conn.settimeout(None)
            while self._running and self.client is conn:
                kind, length = struct.unpack(">BI", _recv_exact(conn, 5))
                if length > MAX_MSG:
                    raise ConnectionError("too large")
                payload = _recv_exact(conn, length)
                if kind == T_JSON:
                    self.inbox.put(json.loads(payload.decode("utf-8")))
        except (ConnectionError, OSError, ValueError, struct.error):
            pass
        finally:
            if self.client is conn:
                self._drop()

    def _send(self, kind, payload):
        c = self.client
        if c is None or not self.authed:
            return False
        try:
            with self._lock:
                c.settimeout(1.0)
                c.sendall(struct.pack(">BI", kind, len(payload)) + payload)
                c.settimeout(None)
            return True
        except (OSError, socket.timeout):
            self._drop()
            return False

    def send_json(self, obj):
        return self._send(T_JSON, json.dumps(obj).encode("utf-8"))

    def send_jpeg(self, data: bytes):
        return self._send(T_JPEG, data)

    def poll(self, limit=200):
        out = []
        while len(out) < limit:
            try:
                out.append(self.inbox.get_nowait())
            except queue.Empty:
                break
        return out


# ======================= CAMERA =======================
# ---------- 3x3 matrix helpers (Blender XYZ euler: R = Rz @ Ry @ Rx) ----------
def mmul(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]


def mvec(m, v):
    return [sum(m[i][k] * v[k] for k in range(3)) for i in range(3)]


def rx(a):
    c, s = math.cos(a), math.sin(a)
    return [[1, 0, 0], [0, c, -s], [0, s, c]]


def ry(a):
    c, s = math.cos(a), math.sin(a)
    return [[c, 0, s], [0, 1, 0], [-s, 0, c]]


def rz(a):
    c, s = math.cos(a), math.sin(a)
    return [[c, -s, 0], [s, c, 0], [0, 0, 1]]


def euler_to_matrix(e):
    return mmul(rz(e[2]), mmul(ry(e[1]), rx(e[0])))


def matrix_to_euler(m, prev=None):
    sy = max(-1.0, min(1.0, -m[2][0]))
    y = math.asin(sy)
    if abs(sy) < 0.99999:
        x = math.atan2(m[2][1], m[2][2])
        z = math.atan2(m[1][0], m[0][0])
    else:                                   # gimbal lock
        x = math.atan2(-m[1][2], m[1][1])
        z = 0.0
    e = [x, y, z]
    if prev is not None:                    # keep angles continuous for animation curves
        for i in range(3):
            while e[i] - prev[i] > math.pi:
                e[i] -= 2 * math.pi
            while e[i] - prev[i] < -math.pi:
                e[i] += 2 * math.pi
    return e


def look_at_matrix(loc, target, up=(0, 0, 1)):
    """Camera looks down its local -Z with +Y up."""
    f = [target[i] - loc[i] for i in range(3)]
    n = math.sqrt(sum(c * c for c in f)) or 1.0
    z = [-c / n for c in f]
    x = [up[1] * z[2] - up[2] * z[1], up[2] * z[0] - up[0] * z[2], up[0] * z[1] - up[1] * z[0]]
    xn = math.sqrt(sum(c * c for c in x))
    if xn < 1e-6:
        x, xn = [1, 0, 0], 1.0
    x = [c / xn for c in x]
    y = [z[1] * x[2] - z[2] * x[1], z[2] * x[0] - z[0] * x[2], z[0] * x[1] - z[1] * x[0]]
    return [[x[0], y[0], z[0]], [x[1], y[1], z[1]], [x[2], y[2], z[2]]]


def apply_motion(loc, euler, vel, dt, speed, sens_deg, smooth_state=None):
    """vel = dict(move=(right,fwd), updown, look=(yaw,pitch), roll) in [-1,1].
    Returns (new_loc, new_euler)."""
    r = euler_to_matrix(euler)
    right, fwd = vel["move"]
    d = mvec(r, [right, 0.0, -fwd])           # local X = right, local -Z = forward
    new_loc = [loc[0] + d[0] * speed * dt, loc[1] + d[1] * speed * dt,
               loc[2] + (d[2] + vel["updown"]) * speed * dt]
    k = math.radians(sens_deg) * dt
    yaw, pitch = vel["look"]
    if yaw or pitch or vel["roll"]:
        r = mmul(rz(-yaw * k), r)              # yaw about world Z (right stick right = turn right)
        r = mmul(r, rx(pitch * k))             # pitch about local X
        r = mmul(r, rz(vel["roll"] * k))       # roll about local Z
    return new_loc, matrix_to_euler(r, euler)


def rotate_axis(euler, axis, deg):
    a = math.radians(deg)
    r = euler_to_matrix(euler)
    if axis == "z":      # yaw (world)
        r = mmul(rz(a), r)
    elif axis == "x":    # pitch (local)
        r = mmul(r, rx(a))
    else:                # roll (local)
        r = mmul(r, rz(a))
    return matrix_to_euler(r, euler)


VIEWS = {  # name: (direction offset unit, euler)
    "front": ((0, -1, 0), (math.pi / 2, 0, 0)),
    "back": ((0, 1, 0), (math.pi / 2, 0, math.pi)),
    "right": ((1, 0, 0), (math.pi / 2, 0, math.pi / 2)),
    "left": ((-1, 0, 0), (math.pi / 2, 0, -math.pi / 2)),
    "top": ((0, 0, 1), (0, 0, 0)),
    "bottom": ((0, 0, -1), (math.pi, 0, 0)),
}


def view_pose(name, center, dist):
    off, eul = VIEWS[name]
    return [center[i] + off[i] * dist for i in range(3)], list(eul)


# ---------- Blender-facing controller ----------
class CameraController:
    def __init__(self):
        self.vel = {"move": [0.0, 0.0], "updown": 0.0, "look": [0.0, 0.0], "roll": 0.0}
        self.cur = {"move": [0.0, 0.0], "updown": 0.0, "look": [0.0, 0.0], "roll": 0.0}
        self.speed = 3.0          # metres / second
        self.sens = 90.0          # degrees / second at full stick
        self.smooth = 0.6
        self.locked = False
        self.last_drive = 0.0
        self.homes = {}           # camera name -> (loc, euler, lens)

    # -- helpers
    @staticmethod
    def active(scene):
        cam = scene.camera
        return cam if cam is not None and cam.type == "CAMERA" else None

    def remember_home(self, cam):
        if cam.name not in self.homes:
            self.homes[cam.name] = (list(cam.location), list(cam.rotation_euler), cam.data.lens)

    def set_drive(self, msg, now):
        if "move" in msg: self.vel["move"] = msg["move"]
        if "look" in msg: self.vel["look"] = msg["look"]
        if "updown" in msg: self.vel["updown"] = msg["updown"]
        if "roll" in msg: self.vel["roll"] = msg["roll"]
        self.last_drive = now

    def stop(self):
        self.vel = {"move": [0.0, 0.0], "updown": 0.0, "look": [0.0, 0.0], "roll": 0.0}

    def tick(self, scene, dt, now):
        cam = self.active(scene)
        if cam is None or self.locked:
            return False
        if now - self.last_drive > 0.6:          # watchdog: phone vanished -> stop
            self.stop()
        a = 1.0 - self.smooth
        moving = False
        for key in ("move", "look"):
            for i in range(2):
                self.cur[key][i] += (self.vel[key][i] - self.cur[key][i]) * a
        for key in ("updown", "roll"):
            self.cur[key] += (self.vel[key] - self.cur[key]) * a
        flat = self.cur["move"] + self.cur["look"] + [self.cur["updown"], self.cur["roll"]]
        if max(abs(v) for v in flat) < 0.002:
            return False
        self.remember_home(cam)
        loc, eul = apply_motion(list(cam.location), list(cam.rotation_euler), self.cur,
                                dt, self.speed, self.sens)
        cam.rotation_mode = "XYZ"
        cam.location, cam.rotation_euler = loc, eul
        return True

    def look_delta(self, scene, dx, dy):
        cam = self.active(scene)
        if cam is None or self.locked:
            return
        self.remember_home(cam)
        k = math.radians(self.sens) / 400.0
        r = euler_to_matrix(list(cam.rotation_euler))
        r = mmul(rz(-dx * k), r)
        r = mmul(r, rx(-dy * k))
        cam.rotation_euler = matrix_to_euler(r, list(cam.rotation_euler))

    def rotate(self, scene, axis, deg):
        cam = self.active(scene)
        if cam is None or self.locked:
            return
        self.remember_home(cam)
        cam.rotation_euler = rotate_axis(list(cam.rotation_euler), axis, deg)

    def reset(self, scene):
        cam = self.active(scene)
        if cam is None or cam.name not in self.homes:
            return False
        loc, eul, lens = self.homes[cam.name]
        cam.location, cam.rotation_euler, cam.data.lens = loc, eul, lens
        return True

    def focus_selected(self, scene, obj):
        cam = self.active(scene)
        if cam is None or obj is None or obj == cam:
            return False
        self.remember_home(cam)
        m = look_at_matrix(list(cam.location), list(obj.matrix_world.translation))
        cam.rotation_euler = matrix_to_euler(m, list(cam.rotation_euler))
        return True

    @staticmethod
    def scene_bounds(scene):
        pts = []
        for o in scene.objects:
            if o.type in {"MESH", "CURVE", "SURFACE", "META", "FONT"} and o.visible_get():
                for c in o.bound_box:
                    p = o.matrix_world @ __import__("mathutils").Vector(c)
                    pts.append((p.x, p.y, p.z))
        if not pts:
            return (0.0, 0.0, 0.0), 5.0
        lo = [min(p[i] for p in pts) for i in range(3)]
        hi = [max(p[i] for p in pts) for i in range(3)]
        center = [(lo[i] + hi[i]) / 2 for i in range(3)]
        diag = math.sqrt(sum((hi[i] - lo[i]) ** 2 for i in range(3)))
        return center, max(diag * 1.1, 2.0)

    def go_view(self, scene, name):
        cam = self.active(scene)
        if cam is None or self.locked:
            return False
        self.remember_home(cam)
        center, dist = self.scene_bounds(scene)
        loc, eul = view_pose(name, center, dist)
        cam.location, cam.rotation_euler = loc, eul
        return True

    # -- presets (stored inside the .blend: scene["rrs_presets"])
    @staticmethod
    def presets(scene):
        try:
            return json.loads(scene.get("rrs_presets", "{}"))
        except ValueError:
            return {}

    def save_presets(self, scene, data):
        scene["rrs_presets"] = json.dumps(data)

    def preset_save(self, scene, name):
        cam = self.active(scene)
        if cam is None:
            return False
        d = self.presets(scene)
        d[name] = {"loc": list(cam.location), "rot": list(cam.rotation_euler), "lens": cam.data.lens}
        self.save_presets(scene, d)
        return True

    def preset_apply(self, scene, name):
        cam, d = self.active(scene), self.presets(scene)
        if cam is None or name not in d or self.locked:
            return False
        self.remember_home(cam)
        p = d[name]
        cam.location, cam.rotation_euler, cam.data.lens = p["loc"], p["rot"], p["lens"]
        return True

    def preset_delete(self, scene, name):
        d = self.presets(scene)
        if name not in d:
            return False
        del d[name]
        self.save_presets(scene, d)
        return True

    def preset_rename(self, scene, name, new):
        d = self.presets(scene)
        if name not in d or new in d:
            return False
        d[new] = d.pop(name)
        self.save_presets(scene, d)
        return True


# ======================= ANIMATION =======================
class Animator:
    def __init__(self):
        self.playing = False
        self.recording = False
        self._acc = 0.0

    def play(self, scene):
        self.playing = True
        self._acc = 0.0
        if scene.frame_current >= scene.frame_end:
            scene.frame_set(scene.frame_start)

    def pause(self):
        self.playing = False
        self.recording = False

    def set_frame(self, scene, frame):
        scene.frame_set(max(-100000, min(int(frame), 1000000)))

    def step(self, scene, n):
        self.set_frame(scene, scene.frame_current + n)

    def set_range(self, scene, start=None, end=None, fps=None):
        s = scene.frame_start if start is None else int(start)
        e = scene.frame_end if end is None else int(end)
        if e <= s:
            e = s + 1
        scene.frame_start, scene.frame_end = s, e
        if fps:
            scene.render.fps = int(fps)

    def key_add(self, scene, cam):
        f = scene.frame_current
        cam.keyframe_insert("location", frame=f)
        cam.keyframe_insert("rotation_euler", frame=f)
        cam.data.keyframe_insert("lens", frame=f)

    def key_delete(self, scene, cam):
        f = scene.frame_current
        for target, path in ((cam, "location"), (cam, "rotation_euler"), (cam.data, "lens")):
            try:
                target.keyframe_delete(path, frame=f)
            except RuntimeError:
                pass

    def rec_start(self, scene, cam):
        self.recording = True
        self.playing = True
        self._acc = 0.0
        self.key_add(scene, cam)

    def rec_stop(self):
        self.recording = False
        self.playing = False

    def preview(self, scene):
        self.recording = False
        scene.frame_set(scene.frame_start)
        self.play(scene)

    def tick(self, scene, cam, dt):
        """Advance the timeline in real time; key the camera while recording."""
        if not self.playing:
            return False
        self._acc += dt * (scene.render.fps / scene.render.fps_base)
        n = int(self._acc)
        if n <= 0:
            return False
        self._acc -= n
        nxt = scene.frame_current + n
        if nxt > scene.frame_end:
            if self.recording:               # recording finished at the end of the range
                scene.frame_set(scene.frame_end)
                self.rec_stop()
                return True
            nxt = scene.frame_start          # loop preview
        scene.frame_set(nxt)
        if self.recording and cam is not None and self.playing:
            self.key_add(scene, cam)
        return True


# ======================= SCENE =======================
def project_name():
    return os.path.basename(bpy.data.filepath) if bpy.data.filepath else "Unsaved project"


def state_info(scene, ctl, anim, stream):
    cam = scene.camera
    sel = bpy.context.view_layer.objects.active if bpy.context.view_layer else None
    st = {
        "type": "state",
        "project": project_name(),
        "scene": scene.name,
        "scenes": [s.name for s in bpy.data.scenes][:100],
        "cameras": [o.name for o in scene.objects if o.type == "CAMERA"][:100],
        "objects": [o.name for o in scene.objects][:300],
        "object_count": len(scene.objects),
        "camera": cam.name if cam else None,
        "selected": sel.name if sel else None,
        "resolution": [scene.render.resolution_x, scene.render.resolution_y],
        "frame": scene.frame_current, "start": scene.frame_start, "end": scene.frame_end,
        "fps": scene.render.fps,
        "playing": anim.playing, "recording": anim.recording,
        "locked": ctl.locked, "speed": ctl.speed, "sens": ctl.sens, "smooth": ctl.smooth,
        "presets": sorted(ctl.presets(scene).keys()),
        "stream": {"paused": stream.paused, "width": stream.width, "fps": stream.fps,
                   "quality": stream.quality, "mode": stream.mode, "shading": stream.shading},
        "saved": bool(bpy.data.filepath),
    }
    if cam:
        st["cam_loc"] = [round(v, 3) for v in cam.location]
        st["cam_rot"] = [round(math.degrees(v), 1) for v in cam.rotation_euler]
        st["lens"] = round(cam.data.lens, 1)
    return st


def switch_scene(name):
    sc = bpy.data.scenes.get(name)
    if sc is None:
        return None
    wm = bpy.context.window_manager
    if wm.windows:
        wm.windows[0].scene = sc
    return sc


def switch_camera(scene, name):
    obj = scene.objects.get(name)
    if obj is None or obj.type != "CAMERA":
        return False
    scene.camera = obj
    return True


def select_object(scene, name):
    obj = scene.objects.get(name)          # only objects that exist in this scene
    if obj is None:
        return None
    vl = bpy.context.view_layer
    for o in vl.objects:
        o.select_set(False)
    obj.select_set(True)
    vl.objects.active = obj
    return obj


def save_project():
    if not bpy.data.filepath:
        return False, "Project has no file yet - save it once in Blender (Ctrl+S)."
    bpy.ops.wm.save_mainfile()
    return True, "Saved"


# ======================= VIEWPORT STREAM =======================
SHADING = {"solid": "SOLID", "material": "MATERIAL", "rendered": "RENDERED"}


class Streamer:
    def __init__(self):
        self.paused = False
        self.width = 960
        self.fps = 10
        self.quality = 70
        self.mode = "camera"          # camera | viewport
        self.shading = "solid"
        self._last = 0.0
        self._off = None
        self._size = None
        self._img = None
        self._fails = 0
        self._retry_at = 0.0
        self.last_error = ""
        self._path = os.path.join(tempfile.gettempdir(), "rrs_stream.jpg")

    def configure(self, msg):
        for k in ("paused", "width", "fps", "quality", "mode", "shading"):
            if k in msg:
                setattr(self, k, msg[k])
        if "shading" in msg:
            self.apply_shading()

    @staticmethod
    def find_view3d():
        for win in bpy.context.window_manager.windows:
            for area in win.screen.areas:
                if area.type == "VIEW_3D":
                    region = next((r for r in area.regions if r.type == "WINDOW"), None)
                    if region:
                        return area.spaces.active, region
        return None, None

    def apply_shading(self):
        space, _ = self.find_view3d()
        if space:
            space.shading.type = SHADING.get(self.shading, "SOLID")

    def _ensure(self, w, h):
        import gpu
        if self._size != (w, h):
            self.release()
            self._off = gpu.types.GPUOffScreen(w, h)
            self._img = bpy.data.images.new("rrs_stream", w, h, alpha=False)
            self._img.colorspace_settings.name = "Non-Color"
            self._size = (w, h)

    def release(self):
        if self._off:
            try:
                self._off.free()
            except Exception:
                pass
        if self._img:
            try:
                bpy.data.images.remove(self._img)
            except Exception:
                pass
        self._off = self._img = self._size = None

    def tick(self, scene, server, now):
        if self.paused or not server.connected:
            return
        if now - self._last < 1.0 / max(1, self.fps) or now < self._retry_at:
            return
        self._last = now
        try:
            data = self.capture(scene)
        except Exception as e:                       # never crash Blender's timer
            self._fails += 1
            self.last_error = f"{type(e).__name__}: {e}"
            self._retry_at = now + min(2.0 * self._fails, 10.0)
            if self._fails in (1, 5):
                server.send_json({"type": "error", "error": "Viewport capture failed: " + self.last_error})
            return
        self._fails = 0
        server.send_jpeg(data)

    def capture(self, scene):
        import gpu
        import numpy as np
        space, region = self.find_view3d()
        if space is None:
            raise RuntimeError("no 3D Viewport is open in Blender")
        depsgraph = bpy.context.evaluated_depsgraph_get()
        cam = scene.camera
        w = max(160, int(self.width) // 2 * 2)
        if self.mode == "camera" and cam is not None:
            rr = scene.render
            h = max(90, int(w * rr.resolution_y / max(1, rr.resolution_x)) // 2 * 2)
            view = cam.matrix_world.inverted()
            proj = cam.calc_matrix_camera(depsgraph, x=w, y=h, scale_x=rr.pixel_aspect_x,
                                          scale_y=rr.pixel_aspect_y)
        else:
            h = max(90, int(w * region.height / max(1, region.width)) // 2 * 2)
            r3d = space.region_3d
            view, proj = r3d.view_matrix.copy(), r3d.window_matrix.copy()
        self._ensure(w, h)
        self._off.draw_view3d(scene, bpy.context.view_layer, space, region, view, proj,
                              do_color_management=True)
        with self._off.bind():
            fb = gpu.state.active_framebuffer_get()
            buf = fb.read_color(0, 0, w, h, 4, 0, "UBYTE")
        try:
            arr = np.frombuffer(buf, dtype=np.uint8)
        except (TypeError, ValueError):
            arr = np.array(buf.to_list(), dtype=np.uint8).ravel()
        self._img.pixels.foreach_set((arr.astype(np.float32) / 255.0))
        self._img.file_format = "JPEG"
        self._img.filepath_raw = self._path
        try:
            self._img.save(quality=int(self.quality))
        except TypeError:
            self._img.save()
        with open(self._path, "rb") as f:
            return f.read()


# ======================= COMMANDS =======================
ctl = CameraController()
anim = Animator()
streamer = Streamer()
server = Server()
_state = {"last": 0.0, "running": False, "dirty": True, "port": 8766}


def _scene():
    return bpy.context.scene


def _err(text):
    server.send_json({"type": "error", "error": text})


def _push_state():
    server.send_json(state_info(_scene(), ctl, anim, streamer))
    _state["dirty"] = False


def _cam_or_err(sc):
    cam = ctl.active(sc)
    if cam is None:
        _err("This scene has no active camera")
    return cam


# --- handlers: each takes (scene, msg) ---
def h_drive(sc, m): ctl.set_drive(m, time.monotonic())
def h_look_delta(sc, m): ctl.look_delta(sc, m.get("dx", 0), m.get("dy", 0))
def h_rotate(sc, m): ctl.rotate(sc, m["axis"], m["deg"])


def h_set_cam(sc, m):
    if "speed" in m: ctl.speed = m["speed"]
    if "sens" in m: ctl.sens = m["sens"]
    if "smooth" in m: ctl.smooth = m["smooth"]
    if "locked" in m:
        ctl.locked = m["locked"]
        ctl.stop()
    if "lens" in m and not ctl.locked:
        cam = _cam_or_err(sc)
        if cam:
            ctl.remember_home(cam)
            cam.data.lens = m["lens"]


def h_cam_reset(sc, m):
    if not ctl.reset(sc):
        _err("Nothing to reset yet - move the camera first")


def h_focus(sc, m):
    obj = bpy.context.view_layer.objects.active
    if not ctl.focus_selected(sc, obj):
        _err("Select an object (Scene page) to focus on")


def h_view(sc, m):
    if not ctl.go_view(sc, m["name"]):
        _err("Cannot move camera (no camera or camera is locked)")


def h_preset_save(sc, m):
    if not ctl.preset_save(sc, m["name"]): _err("No active camera")


def h_preset_apply(sc, m):
    if not ctl.preset_apply(sc, m["name"]): _err("Preset not found or camera locked")


def h_preset_delete(sc, m):
    if not ctl.preset_delete(sc, m["name"]): _err("Preset not found")


def h_preset_rename(sc, m):
    if not ctl.preset_rename(sc, m["name"], m["new_name"]): _err("Rename failed (missing or name taken)")


def h_frame(sc, m):
    if "frame" in m: anim.set_frame(sc, m["frame"])
    if "step" in m: anim.step(sc, m["step"])


def h_play(sc, m): anim.play(sc)
def h_pause(sc, m): anim.pause()
def h_anim_range(sc, m): anim.set_range(sc, m.get("start"), m.get("end"), m.get("fps"))


def h_key_add(sc, m):
    cam = _cam_or_err(sc)
    if cam: anim.key_add(sc, cam)


def h_key_delete(sc, m):
    cam = _cam_or_err(sc)
    if cam: anim.key_delete(sc, cam)


def h_rec_start(sc, m):
    cam = _cam_or_err(sc)
    if cam: anim.rec_start(sc, cam)


def h_rec_stop(sc, m): anim.rec_stop()
def h_preview(sc, m): anim.preview(sc)


def h_save(sc, m):
    ok, text = save_project()
    server.send_json({"type": "notice" if ok else "error", ("text" if ok else "error"): text})


def h_scene_info(sc, m): pass
def h_preset_list(sc, m): pass


def h_switch_scene(sc, m):
    if switch_scene(m["name"]) is None: _err("Scene not found")


def h_switch_camera(sc, m):
    if not switch_camera(sc, m["name"]): _err("Camera not found")


def h_select_object(sc, m):
    if select_object(sc, m["name"]) is None: _err("Object not found in this scene")


def h_stream(sc, m): streamer.configure(m)


HANDLERS = {k[2:]: v for k, v in globals().items() if k.startswith("h_") and callable(v)}


def dispatch(msg):
    """Only whitelisted names in HANDLERS can run. The bridge validates fields; we re-check types."""
    name = msg.get("cmd")
    fn = HANDLERS.get(name) if isinstance(name, str) else None
    if fn is None:
        _err("Unknown command")
        return
    try:
        fn(_scene(), msg)
        _state["dirty"] = True
    except Exception as e:      # a bad command must never break Blender
        _err(f"{name}: {type(e).__name__}: {e}")


def _tick():
    if not _state["running"]:
        return None
    now = time.monotonic()
    dt = min(now - _state["last"], 0.2) if _state["last"] else 1 / 30
    _state["last"] = now
    try:
        sc = _scene()
        if server.new_client:
            server.new_client = False
            _state["dirty"] = True
        for msg in server.poll():
            dispatch(msg)
        if ctl.tick(sc, dt, now):
            _state["dirty"] = True
        if anim.tick(sc, ctl.active(sc), dt):
            _state["dirty"] = True
        if server.connected:
            if _state["dirty"] and now - _state.get("sent", 0) > 0.15 or now - _state.get("sent", 0) > 1.0:
                _push_state()
                _state["sent"] = now
            streamer.tick(sc, server, now)
    except Exception as e:
        print("[RRS] tick error:", e)
    return 1 / 30


def start(port=8766):
    if _state["running"]:
        return True
    if not server.start(port):
        return False
    _state.update(running=True, last=0.0, port=port)
    bpy.app.timers.register(_tick, first_interval=0.1, persistent=True)
    return True


def stop():
    _state["running"] = False
    server.stop()
    streamer.release()




# ======================= BLENDER UI (only defined inside Blender) =======================
if bpy is not None:
    class RRS_OT_start(bpy.types.Operator):
        bl_idname = "rrs.start"
        bl_label = "Start Remote Studio"

        def execute(self, context):
            ok = start(get_prefs().port)
            self.report({"INFO"} if ok else {"ERROR"},
                        "Remote Studio listening" if ok else "Port busy - change it in add-on preferences")
            return {"FINISHED"}


    class RRS_OT_stop(bpy.types.Operator):
        bl_idname = "rrs.stop"
        bl_label = "Stop Remote Studio"

        def execute(self, context):
            stop()
            return {"FINISHED"}






    class RRSPreferences(bpy.types.AddonPreferences):
        bl_idname = __name__

        port: bpy.props.IntProperty(name="Local port (bridge <-> Blender)", default=8766, min=1024, max=65535)
        autostart: bpy.props.BoolProperty(name="Start automatically when Blender opens", default=True)

        def draw(self, context):
            col = self.layout.column()
            col.prop(self, "port")
            col.prop(self, "autostart")
            tok = data_dir() / "local_token.txt"
            col.label(text="Shared key file: " + str(tok), icon="LOCKED")
            col.label(text="Port is open on 127.0.0.1 only and needs the key above.")




    class RRS_PT_panel(bpy.types.Panel):
        bl_label = "Remote Studio"
        bl_idname = "RRS_PT_panel"
        bl_space_type = "VIEW_3D"
        bl_region_type = "UI"
        bl_category = "Remote Studio"

        def draw(self, context):
            col = self.layout.column()
            if not _state["running"]:
                col.label(text="Stopped", icon="X")
                col.operator("rrs.start", icon="PLAY")
            else:
                ok = server.connected
                col.label(text="Bridge connected" if ok else "Waiting for bridge...",
                          icon="CHECKMARK" if ok else "TIME")
                col.operator("rrs.stop", icon="PAUSE")




    def get_prefs():
        return bpy.context.preferences.addons[__name__].preferences


    def _autostart():
        try:
            if get_prefs().autostart:
                start(get_prefs().port)
        except Exception as e:
            print("[RRS] autostart failed:", e)
        return None


    classes = (RRS_OT_start, RRS_OT_stop, RRSPreferences, RRS_PT_panel)


    def register():
        for c in classes:
            bpy.utils.register_class(c)
        bpy.app.timers.register(_autostart, first_interval=1.5, persistent=True)


    def unregister():
        stop()
        for c in reversed(classes):
            bpy.utils.unregister_class(c)
