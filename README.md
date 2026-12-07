# RISKHALIYEV REMOTE STUDIO

Control the **camera, timeline and live viewport of Blender on your Windows PC from an Android phone** - same Wi-Fi or over the internet.

```
Phone (index.html) <-- ws/wss + secret key --> bridge.py (Windows) <-- 127.0.0.1 --> riskhaliyev_remote_studio.py (inside Blender)
                          Cloudflare Tunnel (free) for remote mode
```

## The 6 files
| File | Goes to |
|---|---|
| `index.html` | GitHub (optional GitHub Pages). Also copied to the PC. No secrets inside. |
| `bridge.py` | GitHub -> installed on Windows |
| `riskhaliyev_remote_studio.py` | GitHub -> installed into Blender (single-file add-on) |
| `install.bat` | GitHub -> run on Windows (install / start / uninstall) |
| `README.md` | GitHub (this guide) |
| `test_all.py` | GitHub (developer tests, not needed to use the app) |

## Install - the ideal way (one file)
**Uzbek:**
1. Telefondan 6 ta faylni GitHub repo'ga yuklang (repo **Public** bo'lsin, nomi `RISKHALIYEV-REMOTE-STUDIO`; boshqacha bo'lsa, o'rnatuvchi o'zi so'raydi).
2. Kompyuterda GitHub'dan faqat **`install.bat`** ni yuklab oling (fayl > Download raw file) va ikki marta bosing. Windows "SmartScreen" chiqarsa: *More info > Run anyway*.
3. Hammasi o'zi bajariladi (2-5 daqiqa): fayllar yuklanadi, Python (yo'q bo'lsa), kutubxonalar, maxfiy kalit, Cloudflare tunnel, Blender addon, Wi-Fi uchun firewall ruxsati (Windows bir marta "Yes" so'raydi), ish stoli yorlig'i. Oxirida dastur o'zi ishga tushadi va QR kod chiqadi.
4. Telefon kamerasi bilan QR ni skanerlang. Blender'ni oching. Tamom.
Yangilash: `install.bat` ni yana bosing (yangi fayllarni GitHub'dan oladi: `install.bat update`).

**English:** download only `install.bat` from your GitHub repo and double-click it. It downloads the other files itself, installs Python (user-only) if missing, creates a private environment, installs `aiohttp segno mss Pillow`, generates your secret key, downloads `cloudflared`, finds every Blender (Program Files, Steam, or the path in `RRS_BLENDER`), installs + enables the add-on and **verifies it**, opens the Wi-Fi port for your local subnet only (one UAC prompt, skippable), creates shortcuts (optional autostart, default no after 12 s), then starts the bridge and shows the QR code. If you already have all files in one folder (e.g. extracted ZIP), it uses them instead of downloading. On any failure it shows the last log lines and can simply be run again. Log: `%TEMP%\rrs_install.log`. Remove everything: `install.bat uninstall`.

## Use
1. Open Blender (N-panel > *Remote Studio* shows the status). 2. Start the shortcut; the pairing page shows two QR codes: **Local Wi-Fi** and **Internet**. 3. Scan one with the phone camera. The page opens from your PC, pairs, and removes the key from the address bar.
Optional: host `index.html` on GitHub Pages (*Settings > Pages > main / root*) and type the Internet address + key on the Connect page; add your Pages origin to `allowed_origins` in `%APPDATA%\RiskhaliyevRemoteStudio\config.json`. A Pages page (https) cannot use the `http://` local address - use the Internet address or the local QR.

Features: Move / Up-Down / Look pads, drag-to-look, lens chips + focal length, speed, sensitivity, smoothing, pitch/yaw/roll steps, lock, reset, focus selected, 6 standard views + saved presets (rename/delete, stored inside the .blend), timeline, play, frame step, range/FPS, keyframes, record, preview, save, scene/camera switching, safe object selection, video width/FPS/quality/pause, landscape mode, quality indicator, auto-reconnect.

## Remote mode (Cloudflare Tunnel)
Default is a free **quick tunnel**: no account; an address like `https://xxxx.trycloudflare.com` appears on the pairing page each run. For a stable address (free account + your own domain) set in `config.json`: `"tunnel":"named","tunnel_token":"<token>","public_url":"https://studio.example.com"` and point the tunnel's public hostname to `http://localhost:8765`. Local only: `"tunnel":"off"`. The PC, Blender and the bridge must be running.

## Security
256-bit key per PC (sent only in the QR link's `#` part, then scrubbed) - constant-time check, 8 s login window, 5 failures = 2 min block - browser Origin check - strict command whitelist with typed, clamped fields; **no command can run code**; names must exist in the open Blender file - camera stops 0.6 s after input stops and on disconnect - Blender socket on 127.0.0.1 with a second key - the pairing page is served only to the PC itself (not via tunnel, not via DNS rebinding) - Rotate key: `install.bat start --rotate-token`. Limit: on local Wi-Fi traffic is plain `ws://`; use Internet mode on untrusted networks. Do not share the QR code.

## Tested vs not tested
**Executed (Linux sandbox, all passed):** `python -m pytest test_all.py` = 20 tests: login, rate limit, validation/injection names, camera maths (move, yaw 90/360, pitch, views, lock, watchdog, presets), phone -> bridge -> add-on socket -> back (state + JPEG), zero-drive on disconnect, origin/pair-page protection, automatic reconnect; plus the real `index.html` run against the real bridge (pairing, state display, buttons sending commands). Two bugs found and fixed this way.
**NOT tested - needs your PC:** `install.bat`, Python/winget install, shortcuts, the add-on inside Blender (`bpy` calls, keyframes, scene switching, save), **viewport capture** (GPU off-screen -> JPEG; most likely to need a per-version fix), real Cloudflare tunnel, real phone touch and latency. WebRTC is not implemented: video is JPEG over WebSocket (works through the tunnel without TURN).

## Troubleshooting
| Problem | Fix |
|---|---|
| Install failed | Read `%TEMP%\rrs_install.log` (usually no internet); run again. |
| Blender not found | Follow the popup, or set `RRS_BLENDER` to the full blender.exe path and rerun. |
| "Bridge online" but not Blender | Blender closed/add-on off: N-panel > Remote Studio > Start. Port busy: same number in add-on Preferences and `blender_port` in config.json. |
| Black video / "Viewport capture failed" | Keep a 3D Viewport visible; Settings > View source > Blender viewport. Send me the message; the bridge falls back to a screen grab after 3 s. |
| Slow video | Width 480-720, FPS 5-10, quality 50-60. |
| "Wrong pairing key" | Scan the QR again. |
| No Internet QR | `cloudflared.exe` blocked/missing: rerun install.bat, allow it in the firewall. |
| Local QR fails | Different/guest Wi-Fi or Firewall blocked Python (allow Private networks). |
| Camera does not move | No active camera, Camera lock is on, or camera has a parent (unsupported). |
| "Too many attempts" | Wait 2 minutes. |
