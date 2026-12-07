"""All tests in one file.  Run:  pip install aiohttp segno mss pillow pytest pytest-asyncio  &&  python -m pytest test_all.py -q
(works from the project folder; no Blender needed - the Blender add-on's pure-Python parts are imported without bpy)"""
import asyncio
import json
import math
import os
import socket
import struct
import sys
import tempfile
from pathlib import Path

os.environ["RRS_HOME"] = tempfile.mkdtemp(prefix="rrs_test_")
sys.path.insert(0, str(Path(__file__).resolve().parent))

import aiohttp
import pytest
import pytest_asyncio
from aiohttp import web

import bridge as B
import riskhaliyev_remote_studio as A

def test_token_compare():
    t = B.generate_token()
    assert len(t) >= 40
    assert B.verify_token(t, t)
    assert not B.verify_token(t + "x", t)
    assert not B.verify_token(None, t)
    assert not B.verify_token("", "")


def test_unknown_command_rejected():
    for bad in ("exec", "python", "eval", "os.system", "__import__"):
        with pytest.raises(ValueError):
            B.validate_command({"cmd": bad, "code": "print(1)"})
    with pytest.raises(ValueError):
        B.validate_command("drive")


def test_values_clamped_and_extra_fields_dropped():
    c = B.validate_command({"cmd": "drive", "move": [9, -9], "look": [0.5, 0], "evil": "x"})
    assert c["move"] == [1.0, -1.0] and "evil" not in c
    c = B.validate_command({"cmd": "set_cam", "speed": 1e9})
    assert c["speed"] == 100.0


def test_bad_types_rejected():
    for msg in ({"cmd": "drive", "move": "up"}, {"cmd": "frame", "frame": "1; drop"},
                {"cmd": "set_cam", "locked": 1}, {"cmd": "rotate", "axis": "w", "deg": 5},
                {"cmd": "drive", "updown": float("nan")}, {"cmd": "rotate", "axis": "x"}):
        with pytest.raises(ValueError):
            B.validate_command(msg)


def test_name_validation():
    assert B.validate_command({"cmd": "select_object", "name": "Cube.001"})["name"] == "Cube.001"
    for bad in ("", "a" * 101, "x'; import os", "../../etc", "a\nb", "<script>"):
        with pytest.raises(ValueError):
            B.validate_command({"cmd": "select_object", "name": bad})


def test_rate_limiter():
    now = [0.0]
    rl = B.RateLimiter(limit=3, window=60, block=100, clock=lambda: now[0])
    for _ in range(3):
        assert not rl.blocked("1.2.3.4")
        rl.failure("1.2.3.4")
    assert rl.blocked("1.2.3.4")
    assert not rl.blocked("5.6.7.8")
    now[0] = 101
    assert not rl.blocked("1.2.3.4")


def close(a, b, tol=1e-6):
    return all(abs(x - y) < tol for x, y in zip(a, b))


def test_euler_matrix_roundtrip():
    for e in ([0.3, -0.5, 1.2], [math.pi / 2, 0, 0.4], [-1.0, 0.7, -2.5]):
        assert close(A.matrix_to_euler(A.euler_to_matrix(e), e), e)


def test_forward_moves_along_minus_z_and_front_view_looks_plus_y():
    loc, eul = A.apply_motion([0, 0, 0], [0, 0, 0], {"move": [0, 1], "updown": 0, "look": [0, 0], "roll": 0}, 1.0, 2.0, 90)
    assert close(loc, [0, 0, -2])                       # identity camera looks down -Z
    loc, _ = A.apply_motion([0, 0, 0], [math.pi / 2, 0, 0], {"move": [0, 1], "updown": 0, "look": [0, 0], "roll": 0}, 1.0, 2.0, 90)
    assert close(loc, [0, 2, 0], 1e-9)                   # Blender "front" camera looks toward +Y


def test_strafe_and_updown():
    loc, _ = A.apply_motion([0, 0, 0], [math.pi / 2, 0, 0], {"move": [1, 0], "updown": 0.5, "look": [0, 0], "roll": 0}, 1.0, 2.0, 90)
    assert close(loc, [2, 0, 1], 1e-9)


def test_yaw_right_turns_clockwise_and_full_turn():
    e0 = [math.pi / 2, 0, 0]
    v = {"move": [0, 0], "updown": 0, "look": [1, 0], "roll": 0}
    _, e = A.apply_motion([0, 0, 0], e0, v, 1.0, 1, 90)           # 90 deg to the right
    fwd = A.mvec(A.euler_to_matrix(e), [0, 0, -1])
    assert close(fwd, [1, 0, 0], 1e-9)                              # started facing +Y, now +X
    _, e = A.apply_motion([0, 0, 0], e0, v, 4.0, 1, 90)           # 360 deg
    assert close(A.mvec(A.euler_to_matrix(e), [0, 0, -1]), [0, 1, 0], 1e-9)


def test_pitch_up_raises_view():
    v = {"move": [0, 0], "updown": 0, "look": [0, 1], "roll": 0}
    _, e = A.apply_motion([0, 0, 0], [math.pi / 2, 0, 0], v, 0.5, 1, 90)
    assert A.mvec(A.euler_to_matrix(e), [0, 0, -1])[2] > 0.5


def test_look_at():
    m = A.look_at_matrix([0, 0, 0], [0, 5, 0])
    assert close(A.mvec(m, [0, 0, -1]), [0, 1, 0], 1e-9)
    m = A.look_at_matrix([0, 0, 0], [0, 0, -5])                    # looking straight down: no NaN
    assert all(abs(v) <= 1.0 for r in m for v in r)


def test_standard_views_face_center():
    for name in A.VIEWS:
        loc, eul = A.view_pose(name, [1, 2, 3], 10)
        fwd = A.mvec(A.euler_to_matrix(eul), [0, 0, -1])
        to_c = [(c - l) / 10 for c, l in zip([1, 2, 3], loc)]
        assert close(fwd, to_c, 1e-9), name


class Obj:
    def __init__(self):
        self.name, self.type = "Cam", "CAMERA"
        self.location, self.rotation_euler, self.rotation_mode = [0, 0, 0], [math.pi / 2, 0, 0], "XYZ"
        self.data = type("D", (), {"lens": 50.0})()


class Scene(dict):
    def __init__(self):
        super().__init__()
        self.camera = Obj()


def test_controller_watchdog_lock_reset_presets():
    sc, ctl = Scene(), A.CameraController()
    ctl.smooth = 0.0
    ctl.set_drive({"move": [0, 1]}, now=10.0)
    assert ctl.tick(sc, 0.1, 10.05) and sc.camera.location[1] > 0
    y = sc.camera.location[1]
    assert not ctl.tick(sc, 0.1, 11.0)                               # no input for >0.6 s -> stops
    assert sc.camera.location[1] == y
    ctl.locked = True
    ctl.set_drive({"move": [0, 1]}, now=12.0)
    assert not ctl.tick(sc, 0.1, 12.05)
    ctl.locked = False
    assert ctl.reset(sc) and sc.camera.location == [0, 0, 0]
    assert ctl.preset_save(sc, "A") and ctl.preset_rename(sc, "A", "B")
    sc.camera.location = [9, 9, 9]
    assert ctl.preset_apply(sc, "B") and sc.camera.location == [0, 0, 0]
    assert ctl.preset_delete(sc, "B") and not ctl.preset_apply(sc, "B")


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


@pytest_asyncio.fixture
async def env():
    cfg = B.load_config()
    cfg.update(port=free_port(), blender_port=free_port(), tunnel="off", screen_fallback=False)
    bridge = B.Bridge(cfg)
    runner = web.AppRunner(B.build_app(bridge))
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", cfg["port"]).start()
    blender = A.Server()
    task = asyncio.create_task(bridge.blender.run())
    sess = aiohttp.ClientSession()
    yield type("E", (), dict(cfg=cfg, bridge=bridge, blender=blender, sess=sess,
                              url=f"http://127.0.0.1:{cfg['port']}"))
    task.cancel()
    await sess.close()
    blender.stop()
    await runner.cleanup()


async def login(e, token=None):
    ws = await e.sess.ws_connect(e.url + "/ws")
    await ws.send_json({"cmd": "auth", "token": token or e.cfg["token"]})
    return ws


async def wait_for(pred, timeout=5.0):
    end = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < end:
        if pred():
            return True
        await asyncio.sleep(0.05)
    return False


@pytest.mark.asyncio
async def test_wrong_token_rejected_then_rate_limited(env):
    for _ in range(5):
        ws = await login(env, "wrong")
        msg = await ws.receive_json()
        assert msg["type"] == "auth_failed"
    ws = await login(env)                                   # right key, but IP is now blocked
    assert (await ws.receive_json())["type"] == "error"


@pytest.mark.asyncio
async def test_good_login_ping_and_errors_without_blender(env):
    ws = await login(env)
    hello = await ws.receive_json()
    assert hello["type"] == "hello" and hello["blender"] is False
    await ws.send_json({"cmd": "ping", "t": 5})
    assert (await ws.receive_json()) == {"type": "pong", "t": 5.0}
    await ws.send_json({"cmd": "drive", "move": [0, 1]})
    assert "not connected" in (await ws.receive_json())["error"]
    await ws.send_json({"cmd": "os_system", "x": "calc"})
    assert (await ws.receive_json())["type"] == "error"


@pytest.mark.asyncio
async def test_full_path_commands_state_and_frames(env):
    assert env.blender.start(env.cfg["blender_port"])
    ws = await login(env)
    await ws.receive_json()                                  # hello
    assert await wait_for(lambda: env.blender.connected)
    # phone -> bridge -> blender (validated + clamped)
    await ws.send_json({"cmd": "drive", "move": [3, 0.5], "junk": 1})
    await ws.send_json({"cmd": "set_cam", "lens": 85})
    assert await wait_for(lambda: env.blender.inbox.qsize() >= 2)
    got = env.blender.poll()
    assert got[0] == {"cmd": "drive", "move": [1.0, 0.5]} and got[1] == {"cmd": "set_cam", "lens": 85.0}
    # blender -> phone: state JSON and binary JPEG
    env.blender.send_json({"type": "state", "scene": "Scene", "frame": 7})
    env.blender.send_jpeg(b"\xff\xd8fakejpeg\xff\xd9")
    seen = {}
    for _ in range(6):
        m = await asyncio.wait_for(ws.receive(), 3)
        if m.type == aiohttp.WSMsgType.TEXT and json.loads(m.data).get("type") == "state":
            seen["state"] = json.loads(m.data)
        elif m.type == aiohttp.WSMsgType.BINARY:
            seen["jpeg"] = m.data
        if len(seen) == 2:
            break
    assert seen["state"]["frame"] == 7 and seen["jpeg"].startswith(b"\xff\xd8")
    # safety: dropping the phone makes the bridge send a zero drive so the camera cannot drift
    await ws.close()
    assert await wait_for(lambda: env.blender.inbox.qsize() >= 1)
    last = env.blender.poll()[-1]
    assert last["cmd"] == "drive" and last["move"] == [0, 0]


@pytest.mark.asyncio
async def test_blender_restart_reconnects(env):
    env.blender.start(env.cfg["blender_port"])
    assert await wait_for(lambda: env.blender.connected)
    env.blender.stop()
    assert await wait_for(lambda: not env.bridge.blender.connected)
    again = A.Server()
    again.start(env.cfg["blender_port"])
    assert await wait_for(lambda: again.connected, 8)       # automatic reconnection
    again.stop()


@pytest.mark.asyncio
async def test_origin_and_pair_page_protection(env):
    r = await env.sess.get(env.url + "/ws", headers={"Origin": "https://evil.example"})
    assert r.status == 403
    r = await env.sess.get(env.url + "/pair")
    assert r.status == 200 and "<svg" in await r.text()
    r = await env.sess.get(env.url + "/pair", headers={"X-Forwarded-For": "8.8.8.8"})
    assert r.status == 403                                  # looks like tunnel traffic
    r = await env.sess.get(env.url + "/pair", headers={"CF-Connecting-IP": "8.8.8.8"})
    assert r.status == 403
    r = await env.sess.get(env.url + "/pair", headers={"Host": "attacker.com"})
    assert r.status == 403                                  # DNS-rebinding guard
    assert (await env.sess.get(env.url + "/")).status == 200


@pytest.mark.asyncio
async def test_addon_socket_rejects_bad_local_key(env):
    srv = A.Server()
    port = free_port()
    assert srv.start(port)
    r, w = await asyncio.open_connection("127.0.0.1", port)
    payload = json.dumps({"cmd": "hello", "token": "nope"}).encode()
    w.write(struct.pack(">BI", 0, len(payload)) + payload)
    await w.drain()
    assert await r.read(10) == b""                          # closed without a reply
    assert not srv.connected
    srv.stop()
