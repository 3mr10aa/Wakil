"""Local web chat UI + installable PWA + JSON API (stdlib http.server).

Security model (review 1.0.1 §4.2-4.5, §5.1, Phase 0):
- Web UI: pairing/login sets a short-lived HttpOnly SameSite=Strict
  session cookie (Secure under HTTPS). JavaScript never sees a device
  token and nothing secret is kept in localStorage.
- API clients (Android): per-device Bearer token, unchanged.
- Devices carry roles (owner/trusted/readonly) enforced per endpoint;
  pairing mints trusted, owner only via the local wizard/CLI.
- Loopback is NOT trusted by default: allow_localhost is an explicit
  dev-only opt-in. The local owner pairs like any other device.
- Host allowlist (agent.allowed_hosts for DNS names), Origin and
  Sec-Fetch-Site checks, JSON content-type enforcement, per-IP rate
  limiting and connection timeouts on every request.
- Strict CSP with a per-response nonce; no unsafe-inline anywhere.
- TLS: set agent.tls_cert_file/tls_key_file for direct HTTPS, or
  terminate TLS at a reverse proxy / Tailscale (agent.tls_proxy).
  Binding beyond loopback without TLS is refused unless the owner
  explicitly sets agent.insecure_lan=true.
"""
from __future__ import annotations

import ipaddress
import errno
import json
import os
import subprocess
import secrets
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import attachments as _attachments
from . import diagnostics as _diagnostics
from . import provider_layer as _provider_layer
from .auth import role_at_least
from . import __version__
from .config import Config
from .lan import apply_lan_setting, lan_status
from .loop import Agent
from .models_catalog import (DEFAULT_MODEL, ModelPuller, apply_primary_model,
                             installed_models, models_status)

_MODEL_PULLER = ModelPuller()
# آخر فحص تحديث ناجح — عشان زرار التركيب يعرف ينزّل إيه.
_UPDATE_STATE: dict = {}

SESSION_COOKIE = "wakili_session"
SESSION_COOKIE_SECURE = "__Host-wakili_session"
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}

UI = r"""<!DOCTYPE html>
<html lang="ar" dir="rtl" data-theme="dark">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>وكيل عمرو</title>
<link rel="manifest" href="/manifest.webmanifest">
<meta name="theme-color" content="#0a0e1a">
<link rel="icon" href="/icon.png" type="image/png">
<style nonce="__CSP_NONCE__">
:root{
  --radius:32px; --radius-s:20px;
  --font:"Segoe UI",system-ui,Tahoma,"Noto Sans Arabic",sans-serif;
  --fs:16px;
}
html[data-theme="dark"]{
  --bg:#070b16; --text:#f2f5fc; --muted:#a7b4cc; --faint:#7286a6;
  --glass:rgba(24,26,31,.58); --glass-2:rgba(255,255,255,.06);
  --glass-3:rgba(255,255,255,.10); --stroke:rgba(255,255,255,.14);
  --stroke-soft:rgba(255,255,255,.08);
  --bubble:rgba(10,11,14,.74); --bubble-text:#f2f2f0;
  --accent:#c9cdd6; --accent-2:#8d93a1; --accent-ink:#15171c;
  --danger:#e0876f; --ok:#d7dae0; --warn:#d8b26a;
  --shadow:0 24px 60px rgba(0,0,0,.45);
  --blob1:#3a3f49; --blob2:#2b2f37; --blob3:#4a4038; --blob-op:.5;
  --code:rgba(0,0,0,.45);
}
html[data-theme="light"]{
  --bg:#dfe7f5; --text:#14203a; --muted:#4c5d7d; --faint:#7c8dab;
  --glass:rgba(255,255,255,.52); --glass-2:rgba(255,255,255,.45);
  --glass-3:rgba(255,255,255,.68); --stroke:rgba(255,255,255,.75);
  --stroke-soft:rgba(20,40,80,.10);
  --bubble:rgba(16,26,48,.88); --bubble-text:#f4f7ff;
  --accent:#0d9488; --accent-2:#7c3aed; --accent-ink:#ffffff;
  --danger:#e11d48; --ok:#059669; --warn:#d97706;
  --shadow:0 24px 55px rgba(50,70,120,.28);
  --blob1:#cfd3da; --blob2:#dcdfe5; --blob3:#d8cfc4; --blob-op:.6;
  --code:rgba(16,26,48,.08);
}
*{box-sizing:border-box}
html,body{height:100%}
body{
  margin:0;font-family:var(--font);font-size:var(--fs);color:var(--text);
  background:var(--bg);overflow:hidden;
  -webkit-font-smoothing:antialiased;
}
/* خلفية متحركة: سطح واحد (canvas) تحت الزجاج. مفيش حبيبات ولا dither،
   ونعومة التدرّج جاية من ميله الطويل مش من ضوضاء. */
#bgfx{position:fixed;inset:0;width:100%;height:100%;z-index:0;pointer-events:none;display:block}
@media (prefers-reduced-motion:reduce){#bgfx{opacity:1}}
.app{position:relative;z-index:1;display:flex;gap:18px;height:100dvh;padding:18px}
.glass{
  background:var(--glass);border:1px solid var(--stroke);
  backdrop-filter:blur(26px) saturate(1.5);-webkit-backdrop-filter:blur(26px) saturate(1.5);
  box-shadow:var(--shadow),inset 0 1px 0 rgba(255,255,255,.18);
  border-radius:var(--radius);
}
/* ---------- sidebar ---------- */
.sidebar{width:252px;flex:0 0 252px;display:flex;flex-direction:column;padding:24px 18px;gap:6px}
.brand{display:flex;align-items:center;gap:12px;padding:2px 8px 18px}
.brand .mark{width:46px;height:46px;flex:0 0 46px;border-radius:16px;display:grid;place-items:center;
  background:var(--glass-2);border:1px solid var(--stroke-soft)}
.brand h1{font-size:18px;margin:0;font-weight:700;letter-spacing:.2px}
.brand small{display:block;color:var(--muted);font-size:12px;margin-top:2px;font-weight:400}
.pill{display:inline-flex;align-items:center;gap:7px;font-size:12.5px;color:var(--muted);
  background:var(--glass-2);border:1px solid var(--stroke-soft);border-radius:999px;
  padding:6px 12px;margin:0 8px 16px;align-self:flex-start}
.dot{display:inline-block;vertical-align:middle;width:8px;height:8px;border-radius:50%;background:var(--ok);box-shadow:0 0 10px var(--ok)}
.dot.off{background:var(--danger);box-shadow:0 0 10px var(--danger)}
.dot.idle{background:var(--faint);box-shadow:none}
.dot.warn{background:var(--warn);box-shadow:0 0 10px var(--warn)}
nav{display:flex;flex-direction:column;gap:4px}
nav button{
  display:flex;align-items:center;gap:12px;width:100%;text-align:start;cursor:pointer;
  font:inherit;font-size:15.5px;color:var(--muted);background:transparent;border:1px solid transparent;
  border-radius:18px;padding:12px 14px;transition:background .18s,color .18s;
}
nav button svg{width:21px;height:21px;flex:0 0 21px}
nav button:hover{background:var(--glass-2);color:var(--text)}
nav button.active{background:var(--glass-3);color:var(--text);border-color:var(--stroke-soft);font-weight:600}
nav .badge{margin-inline-start:auto;background:var(--danger);color:#fff;font-size:11.5px;font-weight:700;
  min-width:21px;height:21px;border-radius:999px;display:grid;place-items:center;padding:0 6px}
.side-foot{margin-top:auto;display:flex;flex-direction:column;gap:10px;padding-top:16px;
  border-top:1px solid var(--stroke-soft)}
.side-foot .row{display:flex;align-items:center;justify-content:space-between;padding:0 8px;
  color:var(--muted);font-size:13.5px}
.icon-btn{width:40px;height:40px;border-radius:14px;border:1px solid var(--stroke-soft);
  background:var(--glass-2);color:var(--muted);cursor:pointer;display:grid;place-items:center;transition:.18s}
.icon-btn:hover{color:var(--text);background:var(--glass-3)}
.icon-btn svg{width:19px;height:19px}
/* ---------- main ---------- */
.main{flex:1;min-width:0;display:flex;flex-direction:column;overflow:hidden}
.screen{display:none;flex:1;min-height:0;flex-direction:column}
.screen.on{display:flex}
.screen-head{padding:24px 30px 14px;display:flex;align-items:baseline;gap:14px;flex-wrap:wrap;position:relative;z-index:2;background:linear-gradient(to bottom,var(--bg) 62%,transparent)}
.screen-head h2{margin:0;font-size:23px;font-weight:700}
.screen-head p{margin:0;color:var(--muted);font-size:14px}
.scroll{flex:1;overflow-y:auto;padding:22px 30px calc(96px + env(safe-area-inset-bottom));scrollbar-width:thin;
  scrollbar-color:var(--glass-3) transparent;
  -webkit-mask-image:linear-gradient(to bottom,transparent 0,#000 34px);
  mask-image:linear-gradient(to bottom,transparent 0,#000 34px)}
.scroll::-webkit-scrollbar{width:6px}
.scroll::-webkit-scrollbar-thumb{background:var(--glass-3);border-radius:99px}
.inner{max-width:820px;margin:0 auto;width:100%}
/* ---------- chat ---------- */
.welcome{padding:7vh 10px 10px;text-align:center}
.welcome .mark{width:74px;height:74px;margin:0 auto 18px;border-radius:24px;display:grid;place-items:center;
  background:var(--glass-2);border:1px solid var(--stroke)}
.welcome h2{font-size:27px;margin:0 0 8px}
.welcome p{color:var(--muted);margin:0 auto;max-width:520px;line-height:1.9}
.suggest{display:flex;flex-wrap:wrap;gap:9px;justify-content:center;margin-top:24px}
.suggest button{font:inherit;font-size:14px;color:var(--text);cursor:pointer;
  background:var(--glass-2);border:1px solid var(--stroke-soft);border-radius:999px;padding:9px 16px;transition:.18s}
.suggest button:hover{background:var(--glass-3)}
.turn{margin:20px 0}
.me{display:flex;justify-content:flex-start}
.me .bubble{max-width:78%;background:var(--bubble);color:var(--bubble-text);
  border:1px solid var(--stroke-soft);border-radius:26px;border-end-start-radius:8px;
  padding:13px 19px;line-height:1.85;white-space:pre-wrap;word-break:break-word;
  box-shadow:0 10px 26px rgba(0,0,0,.22)}
.bot{display:flex;gap:13px;align-items:flex-start}
.bot .ava{width:34px;height:34px;flex:0 0 34px;border-radius:12px;display:grid;place-items:center;
  background:var(--glass-2);border:1px solid var(--stroke-soft);margin-top:2px}
.bot .body{flex:1;min-width:0;line-height:1.95;word-break:break-word;padding-top:4px}
.bot .body p{margin:0 0 10px}
.bot .body p:last-child{margin-bottom:0}
.bot .body ul{margin:4px 0 12px;padding-inline-start:22px}
.bot .body li{margin:3px 0}
.bot .body code{font-family:ui-monospace,Consolas,monospace;font-size:.88em;direction:ltr;
  background:var(--code);border-radius:7px;padding:1px 7px}
.bot .body pre{direction:ltr;text-align:left;background:var(--code);border:1px solid var(--stroke-soft);
  border-radius:16px;padding:14px 16px;overflow-x:auto;font-size:13.5px;line-height:1.6}
.bot .body pre code{background:none;padding:0}
.table-card{background:var(--glass-2);border:1px solid var(--stroke-soft);border-radius:20px;
  padding:6px 16px;margin:12px 0;overflow-x:auto;backdrop-filter:blur(14px)}
.table-card table{width:100%;border-collapse:collapse;font-size:14.5px}
.table-card th,.table-card td{padding:10px 8px;text-align:start;border-bottom:1px solid var(--stroke-soft)}
.table-card tr:last-child td{border-bottom:0}
.table-card th{color:var(--muted);font-weight:600;font-size:13px}
.steps{background:var(--glass-2);border:1px solid var(--stroke-soft);border-radius:20px;
  padding:12px 16px;margin:12px 0 4px;backdrop-filter:blur(14px)}
.steps .cap{font-size:12.5px;color:var(--faint);margin-bottom:8px;display:flex;align-items:center;gap:7px}
.steps .cap svg{width:14px;height:14px}
.step{display:flex;gap:10px;align-items:flex-start;padding:6px 0;font-size:13.5px;color:var(--muted)}
.step svg{width:16px;height:16px;flex:0 0 16px;color:var(--ok);margin-top:3px}
.step .tool{font-family:ui-monospace,Consolas,monospace;direction:ltr;color:var(--text);font-size:13px}
.step .res{word-break:break-word}
.typing{display:inline-flex;gap:5px;padding:8px 2px}
.typing i{width:7px;height:7px;border-radius:50%;background:var(--muted);animation:blink 1.2s infinite}
.typing i:nth-child(2){animation-delay:.2s}.typing i:nth-child(3){animation-delay:.4s}
@keyframes blink{0%,80%,100%{opacity:.25;transform:translateY(0)}40%{opacity:1;transform:translateY(-3px)}}
.econ{font-size:12.5px;color:var(--faint);margin-top:10px}
/* approval card */
.approval{background:linear-gradient(160deg,var(--glass-3),var(--glass-2));
  border:1px solid var(--stroke);border-radius:24px;padding:18px 20px;margin:14px 0;
  backdrop-filter:blur(18px);box-shadow:0 14px 34px rgba(0,0,0,.18)}
.approval .head{display:flex;align-items:center;gap:10px;font-weight:700;font-size:15.5px}
.approval .head svg{width:20px;height:20px;color:var(--warn)}
.approval .tool{font-family:ui-monospace,Consolas,monospace;direction:ltr;font-size:13px;color:var(--accent)}
.approval pre{direction:ltr;text-align:left;background:var(--code);border-radius:14px;
  padding:11px 14px;font-size:12.5px;overflow-x:auto;margin:12px 0;color:var(--muted);
  max-height:150px;overflow-y:auto}
.approval .when{font-size:12.5px;color:var(--faint)}
.approval .meta{margin-top:8px}
.approval .acts{display:flex;gap:10px;margin-top:14px}
.btn{font:inherit;font-size:14.5px;font-weight:600;cursor:pointer;border-radius:16px;
  padding:11px 22px;border:1px solid var(--stroke-soft);background:var(--glass-2);color:var(--text);transition:.18s}
.btn:hover{background:var(--glass-3)}
.btn.primary{background:linear-gradient(135deg,var(--accent),var(--accent-2));color:#fff;border:0}
html[data-theme="dark"] .btn.primary{color:#06121f}
.btn.danger{color:var(--danger)}
.btn:disabled{opacity:.5;cursor:default}
.btn.small{padding:8px 16px;font-size:13.5px;border-radius:13px}
/* كارت المهمة: الحالة بتتغير في مكانها، مش بيتعاد رسمه */
.mission{background:linear-gradient(160deg,var(--glass-3),var(--glass-2));
  border:1px solid var(--stroke);border-radius:24px;padding:16px 18px;margin:14px 0;
  backdrop-filter:blur(18px);box-shadow:0 14px 34px rgba(0,0,0,.18)}
.mission .cap{display:flex;align-items:center;gap:9px;font-weight:700;font-size:15px}
.mission .cap svg{width:18px;height:18px;color:var(--accent)}
.mission .goal{color:var(--muted);font-size:13.5px;margin:6px 0 10px;line-height:1.8}
.mission .mstep{display:flex;gap:10px;align-items:flex-start;padding:7px 0;
  font-size:13.5px;color:var(--muted);transition:color .35s ease,opacity .35s ease}
.mission .mstep .dot{flex:0 0 10px;width:10px;height:10px;border-radius:50%;margin-top:5px;
  background:var(--faint);opacity:.55;transition:background .35s ease,opacity .35s ease}
.mission .mstep .who{display:block;font-size:12px;color:var(--faint);margin-top:3px}
.mission .mstep[data-st="running"] .dot{background:var(--accent);opacity:1}
.mission .mstep[data-st="done"] .dot{background:var(--ok);opacity:1}
.mission .mstep[data-st="done"]{color:var(--text)}
.mission .mstep[data-st="failed"] .dot{background:var(--danger);opacity:1}
.mission .mstep[data-st="blocked"] .dot{background:var(--warn);opacity:1}
.mission .mstep[data-st="unverified"] .dot{background:var(--warn);opacity:1}
.mission .line{font-size:12.5px;color:var(--faint);margin-top:10px;min-height:18px}
.mission .chk,.mission .ev,.mission .why{display:block;font-size:11.5px;
  color:var(--faint);margin-top:3px;line-height:1.7}
.mission .vd{display:inline-block;font-size:11.5px;margin-top:4px;padding:1px 7px;
  border-radius:999px;border:1px solid var(--line)}
.mission .vd.ok{color:var(--ok);border-color:var(--ok)}
.mission .vd.bad{color:var(--danger);border-color:var(--danger)}
.mission .vd.warn{color:var(--warn);border-color:var(--warn);font-weight:700}
.mission .warnbar{font-size:12.5px;color:var(--warn);border:1px solid var(--warn);
  border-radius:10px;padding:7px 10px;margin-top:10px;line-height:1.8}
.mission .lvl{font-size:11.5px;color:var(--faint);margin:0 0 8px;line-height:1.8}
.clean{margin-top:12px;border:1px solid var(--line);border-radius:12px;padding:10px 12px}
.clean .crow{display:flex;gap:10px;align-items:flex-start;padding:6px 0;
  border-bottom:1px dashed var(--line);font-size:12.5px}
.clean .crow:last-child{border-bottom:none}
.clean .crow input{flex:0 0 auto;width:auto;margin:2px 0 0}
.clean .crow .nm{flex:1 1 auto;min-width:0;overflow-wrap:anywhere;word-break:break-word}
.clean .crow .sz{flex:0 0 auto;color:var(--muted);white-space:nowrap}
.clean .tag{font-size:11px;padding:1px 7px;border-radius:999px;border:1px solid var(--line);
  color:var(--muted)}
.clean .tag.part{color:var(--warn);border-color:var(--warn)}
.clean .tag.busy{color:var(--danger);border-color:var(--danger);font-weight:700}
.clean .tot{font-size:12.5px;color:var(--text);margin:8px 0 4px}
.clean input{width:100%;margin-top:6px}
.clean .clean-go{margin-top:8px}
.mission .recbar{font-size:12px;color:var(--muted);border:1px dashed var(--line);
  border-radius:10px;padding:7px 10px;margin-top:10px;line-height:1.8}
.mission .det-btn{margin-top:5px;font:inherit;font-size:11.5px;color:var(--accent);
  background:none;border:1px solid var(--line);border-radius:999px;
  padding:1px 9px;cursor:pointer}
.mission .sdet{margin-top:8px;border:1px solid var(--line);border-radius:12px;
  padding:9px 11px;font-size:12px;color:var(--muted);line-height:1.9}
.mission .sdet .drow{margin:2px 0}
.mission .sdet .drow b{color:var(--text);font-weight:700;margin-inline-end:6px}
.mission .sdet pre{white-space:pre-wrap;word-break:break-word;background:var(--glass-2);
  border-radius:8px;padding:7px 9px;margin:5px 0;font-size:11.5px;
  font-family:ui-monospace,Consolas,monospace;color:var(--text)}
.mission .sdet .ev-row{margin:8px 0;padding-top:7px;border-top:1px dashed var(--line)}
.mission .sdet .ev-h{font-size:12px;color:var(--text)}
.mission .sdet .ev-note{font-size:11.5px;color:var(--faint);margin-top:3px}
.approval .effect{font-size:13px;color:var(--text);margin:8px 0;line-height:1.9}
.approval .guard{margin:10px 0;padding:10px 12px;border:1px solid var(--warn);
  border-radius:12px;line-height:1.9}
.approval .gline{font-size:12.5px;color:var(--warn);margin-bottom:5px}
.approval .gtext{display:block;font-size:13px;color:var(--text);margin-bottom:7px;
  user-select:none}
.approval .ginput{width:100%;box-sizing:border-box;padding:8px 10px;border-radius:10px;
  border:1px solid var(--line);background:var(--glass-2);color:var(--text);
  font:inherit;font-size:13px}
.approval button:disabled{opacity:.45;cursor:not-allowed}
.mission .acts{display:flex;gap:10px;margin-top:12px}
.mission .off{display:none}
/* ---------- input bar ---------- */
.composer{padding:6px 30px 24px}
.composer .inner{max-width:820px}
.chips{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:9px}
.chip{display:inline-flex;align-items:center;gap:8px;font-size:13px;color:var(--muted);
  background:var(--glass-2);border:1px solid var(--stroke-soft);border-radius:999px;padding:6px 8px 6px 14px}
.chip button{border:0;background:var(--glass-3);color:var(--text);width:20px;height:20px;
  border-radius:50%;cursor:pointer;display:grid;place-items:center;font-size:12px;line-height:1}
.bar{display:flex;align-items:flex-end;gap:6px;padding:8px;border-radius:30px;
  background:var(--glass);border:1px solid var(--stroke);
  backdrop-filter:blur(26px) saturate(1.5);-webkit-backdrop-filter:blur(26px) saturate(1.5);
  box-shadow:var(--shadow),inset 0 1px 0 rgba(255,255,255,.18)}
.bar textarea{flex:1;min-width:0;background:transparent;border:0;outline:0;resize:none;
  font:inherit;color:var(--text);line-height:1.7;padding:10px 8px;max-height:150px}
.bar textarea::placeholder{color:var(--faint)}
.bar .icon-btn{border-radius:50%;width:44px;height:44px;flex:0 0 44px;border-color:transparent;background:transparent}
.bar .icon-btn:hover{background:var(--glass-2)}
.bar .icon-btn.rec{color:var(--danger);background:var(--glass-2)}
.send{width:46px;height:46px;flex:0 0 46px;border-radius:50%;border:0;cursor:pointer;display:grid;place-items:center;
  background:linear-gradient(160deg,#f2f3f6,#b9bec8);color:#15171c;transition:.18s;
  box-shadow:0 2px 10px rgba(0,0,0,.28), inset 0 1px 0 rgba(255,255,255,.55)}
html[data-theme="dark"] .send{color:#15171c}
.send:hover{transform:scale(1.05)}
.send:disabled{opacity:.45;transform:none;cursor:default}
.send svg{width:20px;height:20px;transform:scaleX(-1)}
.hint{text-align:center;color:var(--faint);font-size:12.5px;margin-top:10px}
/* ---------- cards / lists ---------- */
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(215px,1fr));gap:14px;margin:10px 0 22px}
.card{background:var(--glass-2);border:1px solid var(--stroke-soft);border-radius:24px;
  padding:18px 20px;backdrop-filter:blur(16px)}
.card .k{font-size:13px;color:var(--muted);display:flex;align-items:center;gap:8px}
.card .k svg{width:16px;height:16px;color:var(--accent)}
.card .v{font-size:21px;font-weight:700;margin-top:8px;word-break:break-word}
.card .s{font-size:13px;color:var(--faint);margin-top:4px;line-height:1.7}
.sec-title{font-size:16.5px;font-weight:700;margin:24px 0 12px;display:flex;align-items:center;gap:10px}
.sec-title .btn{margin-inline-start:auto}
.kv{background:var(--glass-2);border:1px solid var(--stroke-soft);border-radius:24px;
  padding:8px 20px;backdrop-filter:blur(16px)}
.kv .row{display:flex;justify-content:space-between;gap:18px;padding:12px 0;
  border-bottom:1px solid var(--stroke-soft);font-size:14.5px}
.kv .row:last-child{border-bottom:0}
.kv .row .k{color:var(--muted)}
.kv .row .v{text-align:end;word-break:break-word;font-weight:550}
.kv .mono{font-family:ui-monospace,Consolas,monospace;direction:ltr;font-size:13px}
.empty{text-align:center;color:var(--muted);padding:56px 20px;line-height:2}
.empty .mark{width:64px;height:64px;margin:0 auto 14px;border-radius:20px;display:grid;place-items:center;
  background:var(--glass-2);border:1px solid var(--stroke-soft);color:var(--ok)}
.empty .mark svg{width:30px;height:30px}
#models-path{min-width:0;flex:1 1 200px}
.notice{transition:opacity .28s ease, transform .28s ease;will-change:opacity}
.det-body{white-space:pre-wrap;font-size:12px;opacity:.85}
.notice.enter{opacity:0;transform:translateY(-4px)}
.notice.leave{opacity:0;transform:translateY(-4px)}
.notice .prog{display:block;height:2px;margin-top:8px;border-radius:2px;background:rgba(255,255,255,.10);overflow:hidden}
.notice .prog i{display:block;height:100%;width:38%;border-radius:2px;background:rgba(232,226,211,.55);animation:prog 1.4s ease-in-out infinite}
@keyframes prog{0%{transform:translateX(-40%)}100%{transform:translateX(260%)}}

/* settings */
.set-row{display:flex;align-items:flex-start;flex-wrap:wrap;gap:6px 14px;padding:17px 2px;border-bottom:1px solid var(--stroke-soft)}
.set-row:last-child{border-bottom:0}
.set-row .tx{flex:1 1 100%;min-width:0;overflow-wrap:anywhere}
.set-row>.field{flex:0 1 auto;margin-inline-start:auto;align-items:center}
.set-row .tx b{display:block;font-size:15.5px;font-weight:600;line-height:1.4}
.set-row .tx span{color:var(--muted);font-size:13.5px;line-height:1.8}
.set-row .tx span.kx{display:block}
.set-row .tx span.kxl,.set-row .tx b.kxl{display:block;direction:ltr;text-align:right}
.seg{display:flex;background:var(--glass-2);border:1px solid var(--stroke-soft);border-radius:16px;padding:4px;gap:4px}
.seg button{font:inherit;font-size:13.5px;border:0;background:transparent;color:var(--muted);
  border-radius:12px;padding:8px 15px;cursor:pointer;transition:.16s}
.seg button.on{background:var(--glass-3);color:var(--text);font-weight:600;
  box-shadow:inset 0 1px 0 rgba(255,255,255,.2)}
.switch{position:relative;width:52px;height:30px;flex:0 0 52px;cursor:pointer}
.switch input{opacity:0;width:0;height:0;position:absolute}
.switch i{position:absolute;inset:0;border-radius:999px;background:var(--glass-3);
  border:1px solid var(--stroke-soft);transition:.2s}
.switch i::after{content:"";position:absolute;top:3px;inset-inline-start:3px;width:22px;height:22px;
  border-radius:50%;background:#fff;box-shadow:0 2px 8px rgba(0,0,0,.3);transition:.2s}
.switch input:checked + i{background:linear-gradient(135deg,var(--accent),var(--accent-2))}
.switch input:checked + i::after{transform:translateX(-22px)}
input[type="range"]{accent-color:var(--accent);width:150px}
.field{display:flex;gap:10px;flex-wrap:wrap}
.field input[type="text"],.field input[type="tel"],.field input[type="password"]{
  font:inherit;color:var(--text);background:var(--glass-2);border:1px solid var(--stroke-soft);
  border-radius:16px;padding:11px 16px;outline:0;min-width:170px}
.field input:focus{border-color:var(--accent)}
.field select{font:inherit;color:var(--text);background:var(--glass-2);border:1px solid var(--stroke-soft);border-radius:16px;padding:11px 14px;outline:0}
.code-in{direction:ltr;text-align:center;letter-spacing:6px;font-size:19px!important;font-weight:700}
/* modal + toast */
.overlay{position:fixed;inset:0;z-index:50;display:none;place-items:center;padding:20px;
  background:rgba(4,8,18,.45);backdrop-filter:blur(8px)}
.overlay.on{display:grid}
.modal{width:min(460px,100%);padding:30px;border-radius:30px;
  background:var(--glass);border:1px solid var(--stroke);
  backdrop-filter:blur(30px) saturate(1.5);box-shadow:var(--shadow)}
.modal h3{margin:0 0 8px;font-size:20px}
.modal p{color:var(--muted);line-height:1.9;margin:0 0 18px;font-size:14.5px}
.modal textarea{width:100%;font:inherit;color:var(--text);background:var(--glass-2);
  border:1px solid var(--stroke-soft);border-radius:18px;padding:13px 16px;outline:0;
  resize:vertical;min-height:96px;line-height:1.8}
.modal .acts{display:flex;gap:10px;margin-top:18px;justify-content:flex-start}
#toast{position:fixed;bottom:26px;inset-inline:0;z-index:60;display:flex;justify-content:center;
  pointer-events:none;opacity:0;transform:translateY(10px);transition:.25s}
#toast.on{opacity:1;transform:none}
#toast span{background:var(--bubble);color:var(--bubble-text);border:1px solid var(--stroke-soft);
  border-radius:999px;padding:11px 22px;font-size:14px;box-shadow:var(--shadow)}
.spin{width:18px;height:18px;border-radius:50%;border:2px solid var(--stroke);
  border-top-color:var(--accent);animation:sp .7s linear infinite;display:inline-block;vertical-align:-4px}
@keyframes sp{to{transform:rotate(360deg)}}
/* ---------- mobile ---------- */
@media (max-width:840px){
  .app{padding:10px;gap:10px;flex-direction:column}
  .main{order:1;flex:1;min-height:0}
  .sidebar{order:2;width:auto;flex:0 0 auto;flex-direction:row;align-items:center;
    padding:8px 12px;border-radius:26px}
  .brand,.pill,.side-foot{display:none}
  nav{flex-direction:row;width:100%;justify-content:space-around}
  nav button{flex-direction:column;gap:3px;font-size:11.5px;padding:8px 10px;border-radius:16px;width:auto}
  nav button svg{width:22px;height:22px}
  nav .badge{position:absolute;margin:0;transform:translate(-14px,-6px)}
  nav button{position:relative}
  .scroll{padding:18px 16px calc(96px + env(safe-area-inset-bottom))}
  .screen-head{padding:18px 18px 4px}
  .composer{padding:4px 12px 12px}
  .me .bubble{max-width:88%}
}
.ops-bar{display:flex;gap:8px;flex-wrap:wrap;padding:0 0 12px}
.ops-bar input,.ops-bar select{font:inherit;font-size:13.5px;padding:9px 12px;border-radius:12px;
  background:var(--glass-2);border:1px solid var(--stroke-soft);color:var(--text)}
.ops-bar input{flex:1 1 220px;min-width:0}
.ops-list{display:flex;flex-direction:column;gap:4px;font-size:13px}
.ops-row{display:grid;grid-template-columns:74px 64px 1fr auto;gap:10px;align-items:center;
  padding:8px 10px;border-radius:12px;background:var(--glass-2);border:1px solid var(--stroke-soft)}
.ops-row .t{opacity:.55;font-variant-numeric:tabular-nums;direction:ltr;text-align:end}
.ops-row .k{font-weight:700;opacity:.85}
.ops-row .m{overflow-wrap:anywhere}
.ops-row .x{opacity:.6;font-size:12px;direction:ltr}
.ops-row.warn{border-color:rgba(255,196,90,.45)}
.ops-row.error{border-color:rgba(255,110,110,.5)}
.ops-empty{opacity:.55;font-size:13px;padding:12px}
.sc-pre{white-space:pre-wrap;font-size:12px;line-height:1.6;max-height:440px;overflow:auto;margin:0;padding:10px 14px;border-radius:14px;background:rgba(255,255,255,.03)}

/* ═══════════ التصميم المعتمد: 4-thin-rail (2026-12-23) ═══════════
   شريط أيقونات رفيع ٥٦px · ٤ أيقونات بلا نص · حدود شعرية بس (١px بشفافية
   ≤0.10) · شريط إرسال ٤٦px · مفيش خط فاصل تحت الهيدر · مفيش إطار حوالين
   أي كارت. العمق من ضوء وظل، مش من حدود. */
:root{--radius:22px;--radius-s:16px;--stroke:rgba(255,255,255,.10);
  --stroke-soft:rgba(255,255,255,.06);--glass-2:rgba(255,255,255,.045);
  --glass-3:rgba(255,255,255,.07);--shadow:none}
html[data-theme="light"]{--stroke:rgba(20,40,80,.10);--stroke-soft:rgba(20,40,80,.06)}
.app{gap:0;padding:0}
.glass{background:transparent;border:0;border-radius:0;box-shadow:none;
  backdrop-filter:none;-webkit-backdrop-filter:none}
/* ---------- الشريط ---------- */
.sidebar{width:56px;flex:0 0 56px;padding:18px 0;gap:0;align-items:center;
  background:transparent;border:0;box-shadow:none}
.brand{padding:0;margin:0 0 22px;justify-content:center;gap:0}
.brand .mark{width:30px;height:30px;flex:0 0 30px;border-radius:10px;
  box-shadow:0 6px 18px rgba(0,0,0,.45)}
.brand>div{display:none}
.pill{display:none}
nav{width:100%;align-items:center;gap:2px}
nav button{width:40px;height:40px;padding:0;border-radius:14px;justify-content:center;
  border:1px solid transparent;background:transparent;color:#8d95a4;position:relative;
  font-weight:400}
nav button span{display:none}
nav button svg{width:24px;height:24px;flex:0 0 24px}
nav button:hover{background:rgba(255,255,255,.05);color:var(--text)}
nav button.active{background:rgba(255,255,255,.07);color:#eef2fa;border-color:transparent;
  box-shadow:inset 0 1px 0 rgba(255,255,255,.05);font-weight:400}
nav .badge{position:absolute;top:1px;inset-inline-end:1px;margin:0;min-width:16px;
  height:16px;font-size:10px;font-weight:700;padding:0 4px;background:var(--danger)}
.side-foot{margin-top:auto;border-top:0;padding-top:0;gap:2px;align-items:center}
.side-foot .row{justify-content:center;padding:0;gap:0}
.side-foot .row>span{display:none}
.side-foot .row .icon-btn{width:40px;height:40px;border:0;background:transparent}
/* ---------- الهيدر: مفيش خط فاصل ولا خلفية ---------- */
.screen-head{padding:30px 44px 6px;background:none;gap:10px;align-items:center}
.screen-head h2{font-size:17px;font-weight:600;letter-spacing:.1px}
.screen-head p{font-size:12.5px;color:var(--muted);opacity:.6;margin-inline-start:auto;
  display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.tab{font:inherit;font-size:12.5px;color:var(--muted);background:transparent;border:0;
  border-radius:10px;padding:7px 11px;cursor:pointer;min-height:34px}
.tab:hover{color:var(--text);background:rgba(255,255,255,.05)}
.scroll{padding:10px 44px 26px;-webkit-mask-image:none;mask-image:none}
.inner{max-width:760px}
/* ---------- أزرار وأشرطة ٤٤–٤٨px ---------- */
.btn{min-height:44px;border-radius:14px;border:1px solid var(--stroke-soft);
  background:rgba(255,255,255,.05);box-shadow:inset 0 1px 0 rgba(255,255,255,.05)}
.btn.small{min-height:44px;padding:0 16px;font-size:13.5px}
.btn.primary{background:linear-gradient(135deg,var(--accent),var(--accent-2));border:0}
.icon-btn{width:44px;height:44px;border:0;background:transparent;color:var(--muted)}
.icon-btn:hover{background:rgba(255,255,255,.06)}
/* ---------- الكروت: خط ضوء واحد، بلا إطار ---------- */
.card,.approval,.mission,.steps,.table-card,.clean,.sdet,.recbar,.warnbar{
  border:0;border-radius:16px;background:rgba(255,255,255,.035);
  box-shadow:inset 0 1px 0 rgba(255,255,255,.05)}
.set-row{border-bottom:1px solid rgba(255,255,255,.06);padding:16px 2px;align-items:center}
.set-row .tx span{font-size:13px;opacity:.85}
/* ---------- المحادثة ---------- */
.me .bubble{border-radius:20px;border-start-end-radius:8px;
  background:rgba(120,160,235,.16);box-shadow:inset 0 1px 0 rgba(255,255,255,.05)}
.bot .body{font-size:15.5px;line-height:2}
.bot .ava{border-radius:10px}
.composer{padding:6px 44px 26px}
.bar{min-height:46px;padding:0 6px 0 16px;border-radius:24px;
  background:rgba(255,255,255,.05);border:0;align-items:center;gap:4px;
  box-shadow:inset 0 1px 0 rgba(255,255,255,.05)}
.bar .icon-btn{width:40px;height:40px;flex:0 0 40px;border-radius:50%}
.bar textarea{font-size:15px;padding:11px 0;max-height:120px}
.send{width:34px;height:34px;flex:0 0 34px;background:rgba(255,255,255,.10);color:#eef2fa}
.send svg{width:18px;height:18px}
.composer .hint{display:none}
/* ---------- العمليات: جدول بسطور شعرية ---------- */
.ops-bar{padding:0 0 10px}
.ops-bar input,.ops-bar select{min-height:44px;border-radius:12px;
  border:1px solid var(--stroke-soft);background:rgba(255,255,255,.04)}

/* ═══ 4-thin-rail — الجزء التاني: قوايم بدل كروت ═══
   الشاشات اللي فيها أرقام (الحالة، الإعدادات) بقت قوايم بسطور شعرية،
   مش صناديق مليانة. العمق من ضوء واحد فوق السطر، مش من إطار. */
.grid{grid-template-columns:1fr;gap:0;margin:2px 0 18px}
.card,.kv{background:transparent;border:0;border-radius:0;box-shadow:none;
  backdrop-filter:none;padding:13px 0;border-bottom:1px solid rgba(255,255,255,.06)}
.grid .card:last-child,.kv:last-child{border-bottom:0}
.kv{padding:0}
.card .k{font-size:12.5px;color:var(--muted);opacity:.85}
.card .v{font-size:17px;font-weight:600;margin-top:6px}
.card .s{font-size:12.5px;color:var(--faint);margin-top:3px}
.sec-title{font-size:12.5px;font-weight:600;color:var(--muted);opacity:.75;
  letter-spacing:.2px;margin:26px 0 4px}
.kv .row{border-bottom:1px solid rgba(255,255,255,.06);font-size:14px;padding:13px 0}
.set-row{padding:13px 0}
.set-row .tx b{font-size:14.5px;font-weight:550}
.set-row .tx span{font-size:12.5px;opacity:.8;line-height:1.7}
/* شريط تنبيه واحد: خلفية رمادية شبه شفافة، سطر واحد، بلا إطار.
   التنبيهين المتتاليين بيلتحموا في شريط واحد بسطر فاصل شعري. */
.notice{margin:0 auto;max-width:760px;padding:10px 14px;border-radius:0;
  background:rgba(255,255,255,.035);border:0;color:var(--muted);font-size:13px;
  line-height:1.6;text-align:start}
.notice b{color:var(--text);font-weight:600}
#health-box{margin:6px 44px 0}
#health-box .notice:first-child{border-start-start-radius:12px;border-start-end-radius:12px}
#health-box .notice:last-child{border-end-start-radius:12px;border-end-end-radius:12px}
#health-box .notice+.notice{margin-top:10px}
/* QR الربط: أبيض على أسود عشان الكاميرا تقراه من أي شاشة */
.qr-box{display:none;padding:12px 0 4px;justify-content:center;order:-1;width:100%}
.qr-box:not(:empty){display:flex}
.qr-box svg{width:170px;height:170px;border-radius:10px;background:#fff;padding:8px}
.warn-line{color:var(--warn)}
.bench-t{width:100%;border-collapse:collapse;font-size:13px;margin:2px 0}
.bench-t th{text-align:start;font-weight:600;color:var(--muted);font-size:12px;
  padding:6px 4px;border-bottom:1px solid rgba(255,255,255,.08)}
.bench-t td{padding:7px 4px;border-bottom:1px solid rgba(255,255,255,.05)}
.bench-t tr:last-child td{border-bottom:0}
/* زرار الإرسال: ٤٠px، وبينوّر لما يبقى فيه كلام */
.send{width:40px;height:40px;flex:0 0 40px;background:rgba(255,255,255,.08);
  opacity:.7;transition:opacity .18s,background .18s}
.bar textarea:not(:placeholder-shown)~.send{opacity:1;background:rgba(255,255,255,.18)}
.empty{padding:44px 16px}
</style>
</head>
<body>
<canvas id="bgfx" aria-hidden="true"></canvas>
<div class="app">

  <aside class="sidebar glass">
    <div class="brand">
      <div class="mark" id="brand-mark"></div>
      <div><h1>وكيل عمرو</h1><small>مساعدك الشخصي · <span dir="ltr" id="ver-brand"></span></small></div>
    </div>
    <div class="pill"><span class="dot" id="conn-dot"></span><span id="conn-text">بيتصل…</span></div>
    <nav id="nav">
      <button data-screen="chat" class="active"></button>
      <button data-screen="approvals"></button>
      <button data-screen="status"></button>
      <button data-screen="settings"></button>
    </nav>
    <div class="side-foot">
      <div class="row"><span id="pair-state">الجهاز ده</span>
        <button class="icon-btn" id="theme-btn" title="الوضع الليلي / النهاري"></button></div>
      <div class="row"><span>شغال على جهازك</span><span dir="ltr" id="ver-foot"></span></div>
    </div>
  </aside>

  <main class="main glass">
    <!-- chat -->
    <section class="screen on" id="screen-chat">
      <div class="screen-head"><h2>المحادثة</h2>
        <p><button class="tab" data-goto="memory">الذاكرة</button>
        <select id="conv-select" aria-label="المحادثات"></select>
        <button class="tab" id="conv-new">محادثة جديدة</button></p></div>
      <div id="health-box"></div>
      <div class="scroll" id="chat-scroll"><div class="inner" id="chat"></div></div>
      <div class="composer"><div class="inner">
        <div class="chips" id="chips"></div>
        <div class="bar">
          <button class="icon-btn" id="attach-btn" title="إرفاق ملف"></button>
          <button class="icon-btn" id="mic-btn" title="كلام بالصوت"></button>
          <button class="icon-btn" id="goal-btn" title="تنفيذ هدف كبير"></button>
          <button class="icon-btn" id="mission-btn" title="مهمة متعددة الخطوات"></button>
          <textarea id="input" rows="1" placeholder="اكتب أو اتكلم… مثال: فكّرني بعد ساعة أكلم المهندس"></textarea>
          <button class="send" id="send-btn" title="ابعت"></button>
        </div>
        <div class="hint">الوكيل مش هينفّذ أي خطوة حساسة من غير موافقتك</div>
        <input type="file" id="file-in" hidden multiple accept="image/png,image/jpeg,image/webp,.txt,.md,.csv,.json,.py,.js,.ts,.html,.css,.toml,.yaml,.yml,.log">
      </div></div>
    </section>

    <!-- approvals -->
    <section class="screen" id="screen-approvals">
      <div class="screen-head"><h2>الموافقات</h2>
        <p><button class="tab" data-goto="tasks">المهام</button>
        <span>خطوات مستنية إذنك قبل التنفيذ</span></p></div>
      <div class="scroll"><div class="inner" id="approvals-body"></div></div>
    </section>

    <!-- memory -->
    <section class="screen" id="screen-memory">
      <div class="screen-head"><h2>الذاكرة</h2><p>حقائق محفوظة بمصدرها وتناقضاتها</p></div>
      <div class="scroll"><div class="inner" id="memory-body"></div></div>
    </section>

    <!-- tasks -->
    <section class="screen" id="screen-tasks">
      <div class="screen-head"><h2>المهام</h2><p>مهام وتذكيرات وجدولة</p></div>
      <div class="scroll"><div class="inner" id="tasks-body"></div></div>
    </section>

    <!-- status -->
    <section class="screen" id="screen-status">
      <div class="screen-head"><h2>الحالة</h2>
        <p><button class="tab" data-goto="ops">العمليات</button>
        <span>المزوّد والأدوات والمهام المجدولة</span></p></div>
      <div class="scroll"><div class="inner" id="status-body"></div></div>
    </section>

    <!-- settings -->
    <section class="screen" id="screen-ops">
      <div class="screen-head"><h2>العمليات</h2>
        <p>كل أمر ونداء شبكة وتنزيل وتغيّر حالة للمحرك — حي، ومحفوظ على القرص.</p></div>
      <div class="ops-bar">
        <input id="ops-q" type="search" placeholder="دوّر في العمليات…" dir="auto">
        <select id="ops-level" aria-label="المستوى">
          <option value="">كل المستويات</option>
          <option value="info">معلومة</option>
          <option value="warn">تحذير</option>
          <option value="error">خطأ</option>
        </select>
        <button class="btn small" id="ops-copy">انسخ الظاهر</button>
        <button class="btn ghost small" id="ops-folder">افتح مجلد السجل</button>
      </div>
      <div class="scroll"><div class="inner">
        <div class="ops-list" id="ops-list"></div>
      </div></div>
      <p class="hint" id="ops-foot">—</p>
    </section>

    <section class="screen" id="screen-settings">
      <div class="screen-head"><h2>الإعدادات</h2><p>المظهر والاقتران والتنبيهات</p></div>
      <div class="scroll"><div class="inner" id="settings-body"></div></div>
    </section>
  </main>
</div>

<div class="overlay" id="pair-overlay"><div class="modal">
  <h3>اقتران الجهاز</h3>
  <p>اكتب كود الاقتران اللي ظاهر على الكمبيوتر (٦ أرقام) عشان الجهاز ده يقدر يكلم الوكيل.</p>
  <div class="field"><input type="tel" inputmode="numeric" class="code-in" id="pair-code"
    maxlength="6" placeholder="••••••" autocomplete="one-time-code"></div>
  <div class="acts"><button class="btn primary" id="pair-go">اقترن</button></div>
</div></div>

<div class="overlay" id="goal-overlay"><div class="modal">
  <h3>هدف كبير</h3>
  <p>اكتب الهدف، والوكيل هيقسّمه لمراحل وينفّذ خطوة خطوة — ويقف عند أي خطوة محتاجة موافقتك.</p>
  <textarea id="goal-text" placeholder="مثال: جهّز ملخص بملفات المشروع ورتّبها في مجلدات"></textarea>
  <div class="acts">
    <button class="btn primary" id="goal-go">ابدأ التنفيذ</button>
    <button class="btn" id="goal-cancel">إلغاء</button>
  </div>
</div></div>

<div class="overlay" id="mission-overlay"><div class="modal">
  <h3>مهمة متعددة الخطوات</h3>
  <p>اكتب الهدف، والتطبيق يعرض الخطة قبل التنفيذ. الخطوات المستقلة بتشتغل مع بعض،
     والخطوة اللي بتغيّر حاجة بره التطبيق بتوقف وتستنى موافقتك.</p>
  <textarea id="mission-text" placeholder="مثال: اجمع ملفات المشروع، راجعها، ورتّبها في مجلدات"></textarea>
  <div class="acts">
    <button class="btn primary" id="mission-plan">اعرض الخطة</button>
    <button class="btn" id="mission-cancel">إلغاء</button>
  </div>
</div></div>

<div id="toast"><span></span></div>

<script nonce="__CSP_NONCE__">
"use strict";
const $=s=>document.querySelector(s), $$=s=>[...document.querySelectorAll(s)];
const params=new URLSearchParams(location.search);
const DEMO=params.get("demo")==="1";
const VERSION="__VERSION__";
/* الإصدار من مكان واحد بس: مفيش رقم مكتوب بالإيد في الواجهة */
const showVersion=()=>{const b=$("#ver-brand"),f=$("#ver-foot");
  if(b)b.textContent="v"+VERSION; if(f)f.textContent=VERSION;};
if(document.readyState==="loading")
  document.addEventListener("DOMContentLoaded",showVersion);
else showVersion();
/* Wakil.exe --pair: النافذة تفتح على مكان الربط على طول */
if(params.get("pair")==="1")setTimeout(()=>{try{show("settings");}catch(e){}},400);

/* ---------- icons (inline SVG, no emoji) ---------- */

/* ---------- خلفية الوكيل: خمس كتل ضوء/ظل بتدور ببطء ---------- */
/* الأداء: السطح واحد، والفرشاة بتترسم مرة عند كل تغيير حجم (offscreen canvas)،
   والرسم كل إطار drawImage لمراجع جاهزة — صفر تخصيص داخل الحلقة. */
const BGFX=(()=>{
  const BLOBS=[
    {r:1.55, t:13, ax:0.16, ay:0.11, hue:[38,44,58],  a:0.55},
    {r:1.15, t:17, ax:0.13, ay:0.18, hue:[24,30,44],  a:0.60},
    {r:0.95, t:19, ax:0.20, ay:0.14, hue:[54,48,44],  a:0.42},
    {r:0.80, t:23, ax:0.11, ay:0.20, hue:[30,36,52],  a:0.48},
    {r:0.70, t:29, ax:0.18, ay:0.12, hue:[44,38,34],  a:0.40},
  ];
  const BASE=[18,20,26];
  let c=null, ctx=null, brushes=[], W=0, H=0, dpr=1, raf=0, t0=0, running=false;
  /* حالة السطح: كل انتقال بالتنعيم (damped) — مفيش قفزة ولا إعادة تشغيل.
     amp = سعة الحركة، speed = سرعة الدوران، light = إضاءة، lean = ميل برّه. */
  const STATES={
    idle:     {amp:0.85, speed:0.55, light:0.00, lean:0.00},
    listening:{amp:0.80, speed:0.75, light:0.04, lean:-0.10},
    thinking: {amp:1.55, speed:2.60, light:0.16, lean:0.00},
    streaming:{amp:1.25, speed:1.60, light:0.10, lean:0.12},
    tool:     {amp:1.60, speed:2.80, light:0.20, lean:0.00},
    approval: {amp:0.45, speed:0.30, light:-0.04, lean:0.00},
    error:    {amp:1.20, speed:1.40, light:-0.02, lean:0.00},
  };
  const DAMP=0.055;          /* معامل التنعيم لكل إطار: ~0.5 ثانية للوصول */
  let target=STATES.idle, cur={amp:1,speed:1,light:0,lean:0}, stateName="idle", errUntil=0;
  const now=()=>performance.now()/1000;
  function brushFor(b, R){
    const size=Math.max(2, Math.ceil(R*2));
    const off=document.createElement("canvas");
    off.width=size; off.height=size;
    const g=off.getContext("2d");
    const grad=g.createRadialGradient(size/2,size/2,0,size/2,size/2,size/2);
    const [r,gg,bb]=b.hue;
    /* ستوبات كتير بميل ناعم: ألفا بتوصل صفر عند 0.86 من نصف القطر،
       فالحافة نفسها داخل التدرّج — مفيش خط ولا حافة ولا حبيبات. */
    for(let i=0;i<=24;i++){
      const p=i/24, rp=p*0.86;
      const s=p*p*(3-2*p);              /* smoothstep */
      const alpha=b.a*(1-s);
      grad.addColorStop(Math.min(1,rp), "rgba("+r+","+gg+","+bb+","+alpha.toFixed(4)+")");
    }
    grad.addColorStop(0.87,"rgba("+r+","+gg+","+bb+",0)");
    grad.addColorStop(1,"rgba("+r+","+gg+","+bb+",0)");
    g.fillStyle=grad; g.fillRect(0,0,size,size);
    return off;
  }
  function build(){
    W=c.clientWidth||window.innerWidth; H=c.clientHeight||window.innerHeight;
    dpr=Math.min(window.devicePixelRatio||1, 2);
    c.width=Math.round(W*dpr); c.height=Math.round(H*dpr);
    ctx.setTransform(dpr,0,0,dpr,0,0);
    brushes=[];
    const side=Math.max(W,H);
    for(let i=0;i<BLOBS.length;i++) brushes.push(brushFor(BLOBS[i], side*BLOBS[i].r/2));
  }
  function paint(tt){
    ctx.globalAlpha=1;
    ctx.fillStyle="rgb("+BASE[0]+","+BASE[1]+","+BASE[2]+")";
    ctx.fillRect(0,0,W,H);
    const side=Math.max(W,H);
    const amp=cur.amp, sp=cur.speed, light=cur.light, lean=cur.lean+ptr.x*0.06;
    for(let i=0;i<BLOBS.length;i++){
      const b=BLOBS[i], ph=(tt*sp/b.t)*Math.PI*2+i*1.7;
      const cx=W*(0.5+Math.sin(ph)*b.ax*0.5*amp+Math.cos(ph*0.37)*b.ax*0.25*amp)+lean*W*0.5;
      const cy=H*(0.5+Math.cos(ph*0.83)*b.ay*0.5*amp+Math.sin(ph*0.29)*b.ay*0.25*amp)+ptr.y*0.04*H;
      const R=side*b.r/2;
      ctx.globalAlpha=Math.max(0,Math.min(1,(b.a*0.9+light)));
      ctx.drawImage(brushes[i], cx-R, cy-R, R*2, R*2);
    }
    ctx.globalAlpha=1;
  }
  const ptr={x:0,y:0,tx:0,ty:0};
  function step(){
    cur.amp+= (target.amp-cur.amp)*DAMP;
    cur.speed+=(target.speed-cur.speed)*DAMP;
    cur.light+=(target.light-cur.light)*DAMP;
    cur.lean+=(target.lean-cur.lean)*DAMP;
    ptr.x+=(ptr.tx-ptr.x)*0.05; ptr.y+=(ptr.ty-ptr.y)*0.05;
  }
  function loop(){ step(); paint(now()-t0); raf=requestAnimationFrame(loop); }
  function setState(name){
    if(name==="error"){ errUntil=now()+1.6; }
    const s=STATES[name]||STATES.idle;
    stateName=name; target=s;
    if(name!=="error" && now()<errUntil) return;   /* الخطأ بيخلص لوحده */
  }
  function start(){
    if(running||!c) return;
    running=true; t0=t0||now(); raf=requestAnimationFrame(loop);
  }
  function stop(){ running=false; if(raf)cancelAnimationFrame(raf); raf=0; }
  function boot(){
    c=document.getElementById("bgfx"); if(!c) return;
    ctx=c.getContext("2d",{alpha:false});
    if(!ctx) return;
    build(); paint(0);
    window.addEventListener("resize", ()=>{ build(); paint(now()-t0); }, {passive:true});
    document.addEventListener("visibilitychange", ()=>{ document.hidden?stop():start(); });
    window.addEventListener("blur", stop);
    window.addEventListener("focus", start);
    window.addEventListener("pointermove", e=>{
      ptr.tx=(e.clientX/W-0.5)*2; ptr.ty=(e.clientY/H-0.5)*2;
    }, {passive:true});
    /* ربط حقيقي بأحداث التطبيق: مؤشر الكتابة = تفكير، اختفاؤه = هدوء. */
    try{
      const chat=document.getElementById("chat")||document.body;
      new MutationObserver(()=>{
        const typing=!!document.querySelector(".typing");
        if(typing && stateName!=="thinking" && stateName!=="tool") setState("thinking");
        else if(!typing && (stateName==="thinking"||stateName==="streaming")) setState("idle");
      }).observe(chat, {childList:true, subtree:true});
    }catch(e){}
    if(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches){
      paint(0); return;           /* حركة ممنوعة تفضيلًا: صورة ساكنة بنفس التدرّج */
    }
    start();
  }
  if(document.readyState==="loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
  return {start,stop,paint,setState,state:()=>stateName};
})();
window.BGFX=BGFX;   /* نقطة تحكم واحدة للتشخيص والاختبار */
const I={
 inf:'<svg width="26" height="26" viewBox="0 0 24 24" fill="none"><defs><linearGradient id="ig" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#3a4250"/><stop offset="1" stop-color="#1b1f27"/></linearGradient></defs><rect x="1.2" y="1.2" width="21.6" height="21.6" rx="4.9" fill="url(#ig)" stroke="rgba(255,255,255,.26)" stroke-width=".9"/><path d="M6.6 8.4 9.4 16 12 11.4 14.6 16 17.4 8.4" stroke="#e8e2d3" stroke-width="2.05" stroke-linecap="round" stroke-linejoin="round"/></svg>',
 chat:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 11.5a8.5 8.5 0 0 1-8.5 8.5c-1.5 0-3-.4-4.2-1.1L3 20l1.1-5.3A8.5 8.5 0 1 1 21 11.5Z"/></svg>',
 shield:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3l7 3v5c0 4.6-3 7.7-7 9-4-1.3-7-4.4-7-9V6l7-3Z"/><path d="m9 11.5 2 2 4-4"/></svg>',
 pulse:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12h4l2.5-6 4 12L16 12h5"/></svg>',
 gear:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3.2"/><path d="M12 2.8v3M12 18.2v3M2.8 12h3M18.2 12h3M5.5 5.5l2.1 2.1M16.4 16.4l2.1 2.1M18.5 5.5l-2.1 2.1M7.6 16.4l-2.1 2.1"/></svg>',
 sun:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><circle cx="12" cy="12" r="4"/><path d="M12 2.5v2.4M12 19.1v2.4M2.5 12h2.4M19.1 12h2.4M5 5l1.7 1.7M17.3 17.3 19 19M19 5l-1.7 1.7M6.7 17.3 5 19"/></svg>',
 moon:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M20 14.5A8.5 8.5 0 1 1 9.5 4a7 7 0 0 0 10.5 10.5Z"/></svg>',
 clip:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m20.5 12.6-8.6 8.6a5 5 0 0 1-7.1-7.1l8.5-8.5a3.4 3.4 0 0 1 4.8 4.8l-8.4 8.4a1.7 1.7 0 0 1-2.4-2.4l7.6-7.6"/></svg>',
 mic:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5.5 11.5a6.5 6.5 0 0 0 13 0M12 18v3"/></svg>',
 target:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1.4" fill="currentColor" stroke="none"/></svg>',
 send:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 3 10.5 13.5M21 3l-6.8 18-3.7-7.5L3 9.8 21 3Z"/></svg>',
 check:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="m4.5 12.5 5 5 10-11"/></svg>',
 alert:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 4 2.8 20h18.4L12 4Z"/><path d="M12 10v4.5M12 17.4v.1"/></svg>',
 wrench:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M14.5 6.5a4 4 0 0 1 5.3-3.8l-3 3 1.2 2.8 3-.6a4 4 0 0 1-5.2 4.4L7 21a2.1 2.1 0 0 1-3-3l8.7-8.8a4 4 0 0 1 1.8-2.7Z"/></svg>',
 cpu:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><rect x="6" y="6" width="12" height="12" rx="2.5"/><path d="M9 2.8V6M15 2.8V6M9 18v3.2M15 18v3.2M2.8 9H6M2.8 15H6M18 9h3.2M18 15h3.2"/></svg>',
 phone:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><rect x="7" y="2.5" width="10" height="19" rx="2.8"/><path d="M11 18.6h2"/></svg>',
 clock:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3.5 2"/></svg>',
 layers:'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m12 3 9 5-9 5-9-5 9-5Z"/><path d="m3 13 9 5 9-5"/></svg>',
};
$("#brand-mark").innerHTML=I.inf;

/* ---------- state / prefs ---------- */
/* Session lives in an HttpOnly cookie set by the server; JS never
   sees a credential. Clear any token stored by older versions. */
localStorage.removeItem("agent_token");
let AUTH={authenticated:false,role:null};
const prefs=Object.assign({theme:"dark",notify:true,fs:16},
  JSON.parse(localStorage.getItem("agent_prefs")||"{}"));
if(params.get("theme"))prefs.theme=params.get("theme");
function savePrefs(){localStorage.setItem("agent_prefs",JSON.stringify(prefs))}
function applyTheme(){
  const t=prefs.theme==="auto"
    ?(window.matchMedia?.("(prefers-color-scheme: light)").matches?"light":"dark"):prefs.theme;
  document.documentElement.dataset.theme=t;
  $("#theme-btn").innerHTML=t==="dark"?I.sun:I.moon;
  document.querySelector('meta[name="theme-color"]').content=t==="dark"?"#0a0e1a":"#dfe7f5";
}
window.matchMedia?.("(prefers-color-scheme: light)").addEventListener?.("change",applyTheme);
document.documentElement.style.setProperty("--fs",prefs.fs+"px");
applyTheme();
$("#theme-btn").onclick=()=>{
  prefs.theme=document.documentElement.dataset.theme==="dark"?"light":"dark";
  savePrefs();applyTheme();renderSettings();
};

/* ---------- helpers ---------- */
const esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
let toastTimer;
function toast(msg){const t=$("#toast");if(!t)return;const s=t.querySelector("span");
  clearTimeout(toastTimer);
  // رسالة واحدة بس: النص بيتغيّر فوراً والحركة بتتقفل لحظة التغيير،
  // فمفيش رسالتين مركّبتين فوق بعض في نفس المكان.
  t.style.transition="none"; s.textContent=String(msg||""); t.classList.add("on");
  requestAnimationFrame(()=>{t.style.transition="";});
  toastTimer=setTimeout(()=>t.classList.remove("on"),3400);}
function fmtTime(ts){if(!ts)return"";
  return new Date(ts*1000).toLocaleString("ar-EG",
    {day:"numeric",month:"short",hour:"numeric",minute:"2-digit"});}
async function api(path,opts={}){
  const r=await fetch(path,{...opts,credentials:"same-origin",
    headers:{"Content-Type":"application/json",...(opts.headers||{})}});
  if(r.status===401&&path!=="/api/pair"){$("#pair-overlay").classList.add("on");
    throw new Error("محتاج اقتران الجهاز أولاً");}
  const d=await r.json().catch(()=>({}));
  if(!r.ok)throw new Error(d.error||("خطأ "+r.status));
  return d;
}
const post=(path,body)=>api(path,{method:"POST",body:JSON.stringify(body||{})});

/* markdown-lite: safe escape first, then bold/code/lists/tables/fences */
function md(text){
  const lines=String(text??"").split("\n");let html="",i=0;
  const inline=s=>esc(s)
    .replace(/\*\*([^*]+)\*\*/g,"<strong>$1</strong>")
    .replace(/`([^`]+)`/g,"<code>$1</code>");
  while(i<lines.length){
    const ln=lines[i];
    if(ln.trim().startsWith("```")){
      const buf=[];i++;
      while(i<lines.length&&!lines[i].trim().startsWith("```"))buf.push(lines[i++]);
      i++;html+="<pre><code>"+esc(buf.join("\n"))+"</code></pre>";continue;
    }
    if(/^\s*\|.*\|\s*$/.test(ln)&&i+1<lines.length&&/^\s*\|[\s:|-]+\|\s*$/.test(lines[i+1])){
      const cells=r=>r.trim().replace(/^\||\|$/g,"").split("|").map(c=>c.trim());
      const head=cells(ln);i+=2;const rows=[];
      while(i<lines.length&&/^\s*\|.*\|\s*$/.test(lines[i]))rows.push(cells(lines[i++]));
      html+='<div class="table-card"><table><thead><tr>'
        +head.map(h=>"<th>"+inline(h)+"</th>").join("")+"</tr></thead><tbody>"
        +rows.map(r=>"<tr>"+r.map(c=>"<td>"+inline(c)+"</td>").join("")+"</tr>").join("")
        +"</tbody></table></div>";continue;
    }
    if(/^\s*[-•]\s+/.test(ln)){
      const items=[];
      while(i<lines.length&&/^\s*[-•]\s+/.test(lines[i]))
        items.push(lines[i++].replace(/^\s*[-•]\s+/,""));
      html+="<ul>"+items.map(x=>"<li>"+inline(x)+"</li>").join("")+"</ul>";continue;
    }
    if(/^\s*#{1,3}\s+/.test(ln)){
      html+="<p><strong>"+inline(ln.replace(/^\s*#{1,3}\s+/,""))+"</strong></p>";i++;continue;
    }
    if(ln.trim())html+="<p>"+inline(ln)+"</p>";
    i++;
  }
  return html||"<p></p>";
}

/* ---------- navigation ---------- */
const NAV=[["chat","المحادثة",I.chat],["approvals","الموافقات",I.shield],
           ["status","الحالة",I.pulse],["settings","الإعدادات",I.gear]];
/* الشريط ٤ أيقونات بس: الشاشات التانية بتفتح من جوه الأب، والأب هو اللي
   بينوّر في الشريط. */
const RAIL_OF={chat:"chat",memory:"chat",approvals:"approvals",tasks:"approvals",
               status:"status",ops:"status",settings:"settings"};
$$("#nav button").forEach((b,idx)=>{
  const[,label,icon]=NAV[idx];
  b.innerHTML=icon+"<span>"+label+"</span>";
  b.title=label;
  b.setAttribute("aria-label",label);
  b.onclick=()=>show(b.dataset.screen);
});
$$("[data-goto]").forEach(b=>{b.onclick=()=>show(b.dataset.goto);});
function show(name){
  const rail=RAIL_OF[name]||name;
  $$("#nav button").forEach(b=>b.classList.toggle("active",b.dataset.screen===rail));
  $$(".screen").forEach(s=>s.classList.toggle("on",s.id==="screen-"+name));
  location.hash=name;
  if(name==="approvals")loadApprovals();
  if(name==="memory")loadMemory();
  if(name==="tasks")loadTasks();
  if(name==="ops")opsStart();
  if(name==="status")loadStatus();
  if(name==="settings")renderSettings();
  if(name==="chat")scrollChat();
}
function setBadge(n){
  const b=$('#nav button[data-screen="approvals"]');
  b.querySelector(".badge")?.remove();
  if(n>0){const s=document.createElement("span");s.className="badge";
    s.textContent=n;b.appendChild(s);}
}

/* ---------- chat rendering ---------- */
const chatEl=$("#chat"),chatScroll=$("#chat-scroll");
function scrollChat(){requestAnimationFrame(()=>chatScroll.scrollTop=chatScroll.scrollHeight)}
let history=DEMO?[]:JSON.parse(localStorage.getItem("agent_history")||"[]");
function remember(role,text){
  if(DEMO)return;
  history.push({role,text});history=history.slice(-100);
  localStorage.setItem("agent_history",JSON.stringify(history));
}
function welcome(){
  if(chatEl.children.length)return;
  const w=document.createElement("div");w.className="welcome";w.id="welcome";
  w.innerHTML='<div class="mark">'+I.inf+'</div><h2>أهلاً يا عمرو</h2>'
    +"<p>أنا وكيلك الشخصي، شغال على جهازك. اطلب أي حاجة — تذكير، بحث، ملفات، "
    +"أو هدف كبير أنفّذه خطوة خطوة بموافقتك.</p>"
    +'<div class="suggest"></div>';
  checkHealth();
  const sug=["فكّرني بعد ساعة أكلم المهندس","إيه اللي عندي النهاردة؟",
             "ابحث لي عن أحدث أخبار الذكاء الاصطناعي","نظّم ملفات التنزيلات"];
  const box=w.querySelector(".suggest");
  sug.forEach(s=>{const b=document.createElement("button");b.textContent=s;
    b.onclick=()=>{$("#input").value=s;send();};box.appendChild(b);});
  chatEl.appendChild(w);
}
function addUser(text){
  $("#welcome")?.remove();
  const t=document.createElement("div");t.className="turn me";
  t.innerHTML='<div class="bubble"></div>';
  t.querySelector(".bubble").textContent=text;
  chatEl.appendChild(t);scrollChat();return t;
}
function addBot(){
  $("#welcome")?.remove();
  const t=document.createElement("div");t.className="turn bot";
  t.innerHTML='<div class="ava">'+I.inf+'</div><div class="body"></div>';
  chatEl.appendChild(t);scrollChat();
  return t.querySelector(".body");
}
function botText(text){const b=addBot();b.innerHTML=md(text);scrollChat();return b;}
function renderTrace(body,trace){
  if(!trace||!trace.length)return;
  const card=document.createElement("div");card.className="steps";
  card.innerHTML='<div class="cap">'+I.wrench+" خطوات التنفيذ</div>"
    +trace.map(s=>'<div class="step">'+I.check
      +'<span><span class="tool">'+esc(s.tool||"")+'</span> '
      +'<span class="res">'+esc(String(s.result??"").slice(0,220))+"</span></span></div>").join("");
  body.appendChild(card);scrollChat();
}
const HIND=["٠","١","٢","٣","٤","٥","٦","٧","٨","٩"];
/* أرقام هندية في أي نص عربي بيظهر للمستخدم؛ المعرّفات (s1/mi_..) بتفضل لاتيني
   لأنها مفاتيح بتتطابق مع السجل. */
function hind(v){return String(v==null?"":v).replace(/[0-9]/g,d=>HIND[+d]);}
function approvalCard(parent,item,onDone){
  const card=document.createElement("div");card.className="approval";
  let args=item.args;
  if(typeof args==="string"){try{args=JSON.parse(args)}catch(e){}}
  const need=item.confirm||"none";
  const guard=(need==="typed")
    ? '<div class="guard"><div class="gline">الفعل ده خطره عالي: اكتب السطر ده بنفسك '
      +'عشان يتنفذ.</div><b class="gtext" dir="auto">'+esc(item.confirm_text||"")+"</b>"
      +'<input class="ginput" type="text" autocomplete="off" spellcheck="false" '
      +'placeholder="اكتب السطر هنا"></div>'
    : "";
  card.innerHTML='<div class="head">'+I.alert+" خطوة محتاجة موافقتك</div>"
    +'<div class="meta"><span class="tool">'+esc(item.tool||"")+"</span>"
    +(item.id?' <span class="when">· موافقة رقم '+hind(item.id)+"</span>":"")+"</div>"
    +(item.effect?'<div class="effect">'+esc(item.effect)+"</div>":"")
    +guard
    +"<pre>"+esc(typeof args==="string"?args:JSON.stringify(args,null,2))+"</pre>"
    +(item.created_at?'<div class="when">اتطلبت '+esc(fmtTime(item.created_at))+"</div>":"")
    +'<div class="acts"><button class="btn primary small" data-a="1">وافق ونفّذ</button>'
    +'<button class="btn danger small" data-a="0">ارفض</button></div>';
  const ginput=card.querySelector(".ginput");
  const okBtn=card.querySelector('[data-a="1"]');
  const norm=s=>String(s||"").replace(/\s+/g," ").trim();
  if(need==="typed"&&okBtn&&ginput){
    okBtn.disabled=true;
    ginput.addEventListener("input",()=>{
      okBtn.disabled=norm(ginput.value)!==norm(item.confirm_text);
    });
  }
  card.querySelectorAll("button").forEach(b=>b.onclick=async()=>{
    card.querySelectorAll("button").forEach(x=>x.disabled=true);
    if(DEMO){card.remove();toast(b.dataset.a==="1"?"اتنفذت الخطوة":"اترفضت الخطوة");onDone?.();return;}
    try{
      const d=await post("/api/approve",{id:item.id,approved:b.dataset.a==="1",
        confirm_text:ginput?ginput.value:""});
      card.remove();
      if(d.reply)botText(d.reply);
      toast(b.dataset.a==="1"?"اتنفذت الخطوة":"اترفضت الخطوة");
      refreshBadge();onDone?.(d);
    }catch(e){toast(e.message);
      card.querySelectorAll("button").forEach(x=>x.disabled=false);}
  });
  parent.appendChild(card);scrollChat();return card;
}
async function pendingItem(id){
  try{const d=await api("/api/approvals");
    return (d.pending||[]).find(p=>p.id===id)||{id,tool:"",args:""};
  }catch(e){return{id,tool:"",args:""};}
}

/* ---------- send / goal ---------- */
const input=$("#input"),sendBtn=$("#send-btn");
sendBtn.innerHTML=I.send;
$("#attach-btn").innerHTML=I.clip;
$("#mic-btn").innerHTML=I.mic;
$("#goal-btn").innerHTML=I.target;
$("#mission-btn").innerHTML=I.layers;
let attachments=[]; // {name,text|null,size,image?}
let conversationId=null;
async function loadConversations(){
  try{const d=await api("/api/conversations");
    const sel=$("#conv-select");sel.innerHTML="";
    (d.conversations||[]).forEach(c=>{
      const o=document.createElement("option");o.value=c.id;
      o.textContent=c.title+" ("+c.messages+")";sel.appendChild(o);});
    if(conversationId)sel.value=conversationId;
    else if(sel.options.length)conversationId=+sel.value;
  }catch(e){}
}
$("#conv-select").onchange=e=>{conversationId=+e.target.value;
  $("#chat").innerHTML="";welcome();toast("اتبدلت المحادثة");};
$("#conv-new").onclick=async()=>{
  try{const d=await post("/api/conversations",{title:"محادثة جديدة"});
    conversationId=d.id;await loadConversations();
    $("#conv-select").value=conversationId;
    $("#chat").innerHTML="";welcome();
  }catch(e){toast(e.message);}};
async function loadMemory(){
  const box=$("#memory-body");
  box.innerHTML='<div class="empty"><span class="spin"></span></div>';
  try{const d=await api("/api/memory");
    const rows=(d.facts||[]).map(f=>'<div class="row"><span class="k">'
      +esc(f.text)+'</span><span class="v">'+esc(f.source||"")+"</span></div>").join("");
    const cons=(d.contradictions||[]).map(c=>'<div class="row"><span class="k">تناقض: '
      +esc(c.text_a||"")+" ⚔ "+esc(c.text_b||"")+"</span></div>").join("");
    box.innerHTML='<div class="sec-title">حقائق ('+(d.facts||[]).length+')</div>'
      +'<div class="kv">'+(rows||'<div class="row"><span class="k">لا حقائق بعد</span></div>')+"</div>"
      +(cons?'<div class="sec-title">تناقضات مفتوحة</div><div class="kv">'+cons+"</div>":"");
  }catch(e){box.innerHTML='<div class="empty">'+esc(e.message)+"</div>";}
}
async function loadTasks(){
  const box=$("#tasks-body");
  box.innerHTML='<div class="empty"><span class="spin"></span></div>';
  try{const d=await api("/api/tasks");
    const row=(t,s)=>'<div class="row"><span class="k">'+esc(t)+'</span><span class="v">'+esc(s||"")+"</span></div>";
    box.innerHTML='<div class="sec-title">مهام مفتوحة</div><div class="kv">'
      +((d.tasks||[]).map(t=>row(t.text,"")).join("")||row("لا مهام",""))+"</div>"
      +'<div class="sec-title">تذكيرات مستحقة</div><div class="kv">'
      +((d.due||[]).map(t=>row(t.text,"")).join("")||row("لا شيء مستحق",""))+"</div>"
      +'<div class="sec-title">مجدولة</div><div class="kv">'
      +((d.jobs||[]).map(j=>row(j.name||j.prompt||"",j.cron||"")).join("")||row("لا جدولة",""))+"</div>";
  }catch(e){box.innerHTML='<div class="empty">'+esc(e.message)+"</div>";}
}
function renderChips(){
  const box=$("#chips");box.innerHTML="";
  attachments.forEach((a,idx)=>{
    const c=document.createElement("span");c.className="chip";
    c.innerHTML=esc(a.name)+" · "+(a.image?"صورة هتتبعت للموديل":a.text!=null?"نص هيتبعت مع الرسالة":"مرفق")
      +'<button title="شيل">×</button>';
    c.querySelector("button").onclick=()=>{attachments.splice(idx,1);renderChips();};
    box.appendChild(c);
  });
}
$("#attach-btn").onclick=()=>$("#file-in").click();
$("#file-in").onchange=async e=>{
  for(const f of e.target.files){
    const isText=/^(text\/|application\/(json|xml))/.test(f.type)
      ||/\.(txt|md|csv|json|py|js|ts|html|css|toml|ya?ml|log)$/i.test(f.name);
    if(/^image\/(png|jpeg|webp)$/.test(f.type)&&f.size<=3000000){
      const url=await new Promise(r=>{const fr=new FileReader();
        fr.onload=()=>r(fr.result);fr.readAsDataURL(f);});
      attachments.push({name:f.name,text:null,size:f.size,image:url});
    }else if(isText&&f.size<=200000){
      attachments.push({name:f.name,text:await f.text(),size:f.size});
    }else{
      attachments.push({name:f.name,text:null,size:f.size});
      toast("الملف ده مش نصي — هيتبعت اسمه بس، الوكيل مش هيشوف محتواه");
    }
  }
  e.target.value="";renderChips();input.focus();
};
let busy=false;
/* الموديل ناقص؟ زرار واحد. وأي خطأ تاني: سطر واحد + «تفاصيل» */
function failureCard(host, d){
  const f=d&&d.failure; if(!f) return;
  if(f.kind==="model_missing"){
    const n=document.createElement("div"); n.className="notice";
    n.innerHTML='<b>الموديل «'+esc(f.model||"")+'» مش متثبّت.</b> '
      +'مش هينفع أبعت للمحرك من غيره. '
      +'<button class="btn small" id="dl-model">نزّل الموديل</button> '
      +'<span class="hint" id="dl-progress"></span>';
    host.appendChild(n);
    const btn=n.querySelector("#dl-model"), pr=n.querySelector("#dl-progress");
    if(btn) btn.onclick=async()=>{
      btn.disabled=true; pr.textContent="بنبدأ التنزيل…";
      try{ await post("/api/settings/models/pull",{model:f.model||"qwen2.5:3b"}); }
      catch(e){ pr.textContent=e.message; btn.disabled=false; return; }
      const tick=async()=>{
        let m;
        try{ m=await api("/api/settings/models"); }catch(e){ return; }
        const p=(m&&m.pull)||{};
        pr.textContent=p.message||"";
        if(p.running){ setTimeout(tick, 2500); }
        else if(p.done && p.ok){ pr.textContent="خلص — ابعت تاني."; btn.remove(); }
        else { btn.disabled=false; }
      };
      setTimeout(tick, 2000);
    };
    return;
  }
  if(!f.detail) return;
  const det=document.createElement("details"); det.className="hint";
  det.innerHTML='<summary>تفاصيل</summary><div dir="ltr" class="det-body">'
    +esc(String(f.detail).slice(0,600))+'</div>';
  host.appendChild(det);
}

async function send(){
  const text=input.value.trim();
  if((!text&&!attachments.length)||busy)return;
  let full=text;
  attachments.forEach(a=>{
    full+=(full?"\n\n":"")+(a.text!=null
      ?"--- ملف مرفق: "+a.name+" ---\n"+a.text.slice(0,20000)
      :"[ملف مرفق: "+a.name+" ("+Math.round(a.size/1024)+" كيلوبايت)]");
  });
  const image=(attachments.find(a=>a.image)||{}).image||null;
  attachments=[];renderChips();
  input.value="";input.style.height="auto";
  addUser(text||"مرفقات");remember("me",text);
  const body=addBot();
  body.innerHTML='<span class="typing"><i></i><i></i><i></i></span>';
  busy=true;sendBtn.disabled=true;
  const t0=performance.now();
  try{
    const d=DEMO?await demoReply(text)
      :await sendStream(full,image,body);
    body.innerHTML=md(d.reply||d.error||"لا رد");
    failureCard(body, d);
    remember("bot",d.reply||"");
    renderTrace(body,d.trace);
    const secs=((performance.now()-t0)/1000).toFixed(1);
    const econ=document.createElement("div");econ.className="econ";
    econ.textContent=secs+" ثانية"+(d.trace?.length?" · "+d.trace.length+" خطوة":"");
    body.appendChild(econ);
    if(d.pending_approval)
      approvalCard(body,await pendingItem(d.pending_approval));
  }catch(e){body.innerHTML=md("حصلت مشكلة: "+e.message);}
  busy=false;sendBtn.disabled=false;scrollChat();input.focus();
}
async function sendStream(full,image,body){
  // SSE: tool/approval events render live; final event carries reply.
  try{
    const resp=await fetch("/api/chat/stream",{method:"POST",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify({message:full,conversation_id:conversationId,
                           image:image||undefined})});
    if(!resp.ok||!resp.body)throw new Error("stream "+resp.status);
    const reader=resp.body.getReader(),dec=new TextDecoder();
    let buf="",final=null;
    for(;;){
      const{done,value}=await reader.read();
      if(done)break;
      buf+=dec.decode(value,{stream:true});
      let i;
      while((i=buf.indexOf("\n\n"))>=0){
        const chunk=buf.slice(0,i);buf=buf.slice(i+2);
        const line=chunk.split("\n").find(l=>l.startsWith("data:"));
        if(!line)continue;
        const ev=JSON.parse(line.slice(5));
        if(ev.type==="tool")renderTrace(body,[{tool:ev.tool,result:ev.result}]);
        else if(ev.type==="final"||ev.type==="approval"||ev.type==="question")
          final=ev;
        else if(ev.type==="done")final=ev.result||final;
      }
    }
    if(final){
      if(final.conversation_id)conversationId=final.conversation_id;
      return{reply:final.reply||"",trace:[],failure:final.failure||null,
             pending_approval:final.approval_id||final.pending_approval};
    }
    throw new Error("انقطع البث");
  }catch(e){
    return await post("/api/chat",{message:full,
      conversation_id:conversationId,image:image||undefined});
  }
}
sendBtn.onclick=send;
input.addEventListener("keydown",e=>{
  if(e.key==="Enter"&&!e.shiftKey){e.preventDefault();send();}
});
input.addEventListener("input",()=>{
  input.style.height="auto";
  input.style.height=Math.min(input.scrollHeight,150)+"px";
});

/* goal flow */
$("#goal-btn").onclick=()=>{$("#goal-overlay").classList.add("on");
  $("#goal-text").focus();};
$("#goal-cancel").onclick=()=>$("#goal-overlay").classList.remove("on");
$("#goal-go").onclick=async()=>{
  const goal=$("#goal-text").value.trim();if(!goal)return;
  $("#goal-overlay").classList.remove("on");$("#goal-text").value="";
  addUser("هدف: "+goal);remember("me","هدف: "+goal);
  const body=addBot();
  body.innerHTML='<span class="typing"><i></i><i></i><i></i></span>';
  try{
    const d=await post("/api/goal",{goal});
    body.innerHTML=md(d.reply||d.error||"تم استلام الهدف.");
    remember("bot",d.reply||"");
    if(d.status==="paused_for_approval"&&d.pending_approval_id)
      approvalCard(body,await pendingItem(d.pending_approval_id),
        ()=>resumeGoal(d.run_id));
  }catch(e){body.innerHTML=md("حصلت مشكلة: "+e.message);}
  scrollChat();
};
async function resumeGoal(runId){
  if(!runId)return;
  const body=addBot();
  body.innerHTML='<span class="typing"><i></i><i></i><i></i></span>';
  try{
    const d=await post("/api/goal/resume",{run_id:runId});
    body.innerHTML=md(d.reply||d.error||"تم تحديث حالة الهدف.");
    if(d.status==="paused_for_approval"&&d.pending_approval_id)
      approvalCard(body,await pendingItem(d.pending_approval_id),
        ()=>resumeGoal(runId));
  }catch(e){body.innerHTML=md("حصلت مشكلة: "+e.message);}
  scrollChat();
}

/* mission flow: خطة معروضة، بعدها تنفيذ، والحالة بتتغيّر في مكانها */
const missionOverlay=$("#mission-overlay");
const MISSION_LABEL={pending:"في الانتظار",running:"شغالة",done:"تمت",failed:"فشلت",
  blocked:"محجوبة",unverified:"بلا دليل",awaiting_approval:"مستنية موافقة",cancelled:"اتلغت"};
$("#mission-btn").onclick=()=>{missionOverlay.classList.add("on");$("#mission-text").focus();};
$("#mission-cancel").onclick=()=>missionOverlay.classList.remove("on");

async function stepDetail(row,missionId,sid){
  let box=row.querySelector(".sdet");
  if(box){box.remove();return;}
  box=document.createElement("div");box.className="sdet";
  box.textContent="بجيب التفاصيل…";row.appendChild(box);
  try{
    const d=await post("/api/mission/step",{mission_id:missionId,sid});
    if(d.status!=="ok"){box.textContent=d.reply||"مش لاقي التفاصيل.";return;}
    const vd=d.verdict==="pass"?"مقبول":(d.verdict==="fail"?"مرفوض":"بلا حكم");
    let h='<div class="drow"><b>المعيار</b> '+esc(d.check||"—")+"</div>"
      +'<div class="drow"><b>الحكم</b> '+esc(vd)+"</div>";
    if(d.reason)h+='<div class="drow"><b>السبب</b> '+esc(d.reason)+"</div>";
    if(d.correction)h+='<div class="drow"><b>تعليمات المراجع</b> '+esc(d.correction)+"</div>";
    h+='<div class="drow"><b>الأدوات ('+hind((d.evidence||[]).length)+")</b></div>";
    (d.evidence||[]).forEach((e,i)=>{
      h+='<div class="ev-row"><div class="ev-h">'+hind(i+1)+". "+esc(e.tool||"")
        +" · "+esc(e.status||"")+"</div>"
        +'<pre dir="auto">'+esc(JSON.stringify(e.args||{},null,2))+"</pre>"
        +'<pre dir="auto">'+esc(e.result||"")+"</pre>"
        +(e.evidence?'<div class="ev-note">'+esc(e.evidence)+"</div>":"")+"</div>";
    });
    (d.reviews||[]).forEach(r=>{
      h+='<div class="ev-row"><div class="ev-h">قرار مراجع: '+esc(r.decision||"")
        +(r.class?" · "+esc(r.class):"")+"</div>"
        +(r.reason?'<div class="ev-note">'+esc(r.reason)+"</div>":"")
        +(r.instruction?'<div class="ev-note">'+esc(r.instruction)+"</div>":"")+"</div>";
    });
    box.innerHTML=h;
  }catch(e){box.textContent="حصلت مشكلة: "+e.message;}
}

function missionPaint(card,data){
  const list=card.querySelector(".mlist");
  (data.steps||[]).forEach((st,i)=>{
    let row=list.children[i];
    if(!row){
      row=document.createElement("div");row.className="mstep";
      row.innerHTML='<span class="dot"></span><span class="txt"></span>';
      list.appendChild(row);
    }
    row.dataset.st=st.status||"pending";
    const rep=((data.report&&data.report.steps)||[]).find(r=>r.sid===st.sid)||{};
    let extra="";
    if(rep.check)extra+='<span class="chk">معيار: '+esc(rep.check)+"</span>";
    if(rep.verdict==="pass")extra+='<span class="vd ok">المراجع: مقبول</span>';
    else if(rep.verdict==="fail")extra+='<span class="vd bad">المراجع: مرفوض</span>';
    else if(st.status==="done")extra+='<span class="vd warn">⚠ اتنفذت بلا حكم مراجع</span>';
    if(rep.evidence&&rep.evidence.length)
      extra+='<span class="ev">دليل: '+esc(rep.evidence[0].tool||"")+" · "
        +esc(rep.evidence[0].status||"")+"</span>";
    if(rep.retry_safe===false)
      extra+='<span class="vd warn">⚠ مش هتتعاد لو حصل انقطاع</span>';
    if(rep.reason)extra+='<span class="why">'+esc(rep.reason)+"</span>";
    row.querySelector(".txt").innerHTML='<span class="t">'+esc(st.title||"")+'</span>'
      +'<span class="who"><bdi>'+esc(st.role||"")+'</bdi> · '
      +'<bdi>'+esc(MISSION_LABEL[st.status]||st.status||"")+'</bdi></span>'+extra
      +'<button class="det-btn" data-sid="'+esc(st.sid||"")+'">التفاصيل</button>';
    row.querySelector(".det-btn").onclick=()=>
      stepDetail(row,card.dataset.mission,st.sid);
  });
  const noVerdict=((data.report&&data.report.steps)||[])
    .filter(r=>r.status==="done"&&!r.verdict);
  let bar=card.querySelector(".warnbar");
  if(noVerdict.length){
    if(!bar){bar=document.createElement("div");bar.className="warnbar";
      card.insertBefore(bar,card.querySelector(".line"));}
    bar.textContent="⚠ "+hind(noVerdict.length)+" خطوة اتنفذت بلا حكم مراجع: "
      +noVerdict.map(r=>r.sid).join(", ")+" — مش متحققة، راجعها.";
  }else if(bar){bar.remove();}
  // سطر الاستئناف: بأنهي خطوة مش هتتعاد لو حصل انقطاع، وليه.
  const rec=(data.report&&data.report.recovery)||null;
  let rbar=card.querySelector(".recbar");
  if(rec&&rec.note){
    if(!rbar){rbar=document.createElement("div");rbar.className="recbar";
      card.insertBefore(rbar,card.querySelector(".line"));}
    rbar.textContent="لو حصل انقطاع: "+rec.note;
  }else if(rbar){rbar.remove();}
  let lvl=card.querySelector(".lvl");
  if(data.level_note){
    if(!lvl){lvl=document.createElement("div");lvl.className="lvl";
      card.insertBefore(lvl,card.querySelector(".mlist"));}
    lvl.textContent=data.level_note;
  }else if(lvl){lvl.remove();}
  card.querySelector(".line").textContent=hind((data.status==="planned")
    ?"الخطة جاهزة — راجع الخطوات وبعدين نفّذ."
    :(data.reply||""));
  const run=card.querySelector('[data-a="run"]');
  if(run)run.classList.toggle("off",data.status!=="planned");
  const resume=card.querySelector('[data-a="resume"]');
  if(resume)resume.classList.toggle("off",data.status!=="paused_for_approval");
  const cancel=card.querySelector('[data-a="cancel"]');
  if(cancel)cancel.classList.toggle("off",
    ["done","cancelled","stopped"].includes(data.status));
  card.dataset.mission=data.mission_id||card.dataset.mission||"";
}

function missionCard(body,goal,data){
  const card=document.createElement("div");card.className="mission";
  card.innerHTML='<div class="cap">'+I.layers+" خطة المهمة</div>"
    +'<div class="goal">'+esc(goal)+"</div><div class=\"mlist\"></div>"
    +'<div class="line"></div><div class="acts">'
    +'<button class="btn primary small" data-a="run">اعتمد الخطة ونفّذ</button>'
    +'<button class="btn small" data-a="resume" class="btn small off">كمّل من آخر خطوة</button>'
    +'<button class="btn small" data-a="cancel">إلغاء المهمة</button></div>';
  body.appendChild(card);
  missionPaint(card,data);
  const id=()=>card.dataset.mission;
  card.querySelector('[data-a="run"]').onclick=()=>missionRun(card,id());
  card.querySelector('[data-a="resume"]').onclick=()=>missionResume(card,id());
  card.querySelector('[data-a="cancel"]').onclick=async()=>{
    if(!id())return;
    try{missionPaint(card,await post("/api/mission/cancel",{mission_id:id()}));}
    catch(e){card.querySelector(".line").textContent="حصلت مشكلة: "+e.message;}
  };
  return card;
}

async function missionRun(card,id){
  if(!id)return;
  const line=card.querySelector(".line");
  card.querySelectorAll("button").forEach(b=>b.disabled=true);
  line.textContent="بتنفّذ… الخطوات المستقلة بتشتغل مع بعض.";
  try{
    const d=await post("/api/mission/run",{mission_id:id});
    missionPaint(card,d);
    if(d.status==="paused_for_approval"&&d.pending_approval_id)
      approvalCard(card.parentNode,await pendingItem(d.pending_approval_id),
        ()=>missionResume(card,id));
  }catch(e){line.textContent="حصلت مشكلة: "+e.message;}
  card.querySelectorAll("button").forEach(b=>b.disabled=false);
  scrollChat();
}

async function missionResume(card,id){
  if(!id)return;
  card.querySelectorAll("button").forEach(b=>b.disabled=true);
  card.querySelector(".line").textContent="بستكمل…";
  try{
    const d=await post("/api/mission/resume",{mission_id:id});
    missionPaint(card,d);
    if(d.status==="paused_for_approval"&&d.pending_approval_id)
      approvalCard(card.parentNode,await pendingItem(d.pending_approval_id),
        ()=>missionResume(card,id));
  }catch(e){card.querySelector(".line").textContent="حصلت مشكلة: "+e.message;}
  card.querySelectorAll("button").forEach(b=>b.disabled=false);
  scrollChat();
}

$("#mission-plan").onclick=async()=>{
  const goal=$("#mission-text").value.trim();if(!goal)return;
  missionOverlay.classList.remove("on");$("#mission-text").value="";
  addUser("مهمة: "+goal);remember("me","مهمة: "+goal);
  const body=addBot();
  body.innerHTML='<span class="typing"><i></i><i></i><i></i></span>';
  try{
    const d=await post("/api/mission/plan",{goal});
    body.innerHTML="";
    missionCard(body,goal,d);
  }catch(e){body.innerHTML=md("حصلت مشكلة: "+e.message);}
  scrollChat();
};

/* voice input */
const SR=window.SpeechRecognition||window.webkitSpeechRecognition;
$("#mic-btn").onclick=()=>{
  if(!SR){toast("المتصفح ده لا يدعم الإدخال الصوتي — جرّب كروم أو إيدج");return;}
  const rec=new SR();rec.lang="ar-EG";rec.interimResults=true;
  const btn=$("#mic-btn");btn.classList.add("rec");
  input.placeholder="بيسمعك… اتكلم";
  rec.onresult=e=>{
    const t=[...e.results].map(r=>r[0].transcript).join("");
    input.value=t;
    if(e.results[e.results.length-1].isFinal)send();
  };
  rec.onerror=e=>toast("خطأ صوت: "+e.error);
  rec.onend=()=>{btn.classList.remove("rec");
    input.placeholder="اكتب أو اتكلم… مثال: فكّرني بعد ساعة أكلم المهندس";};
  rec.start();
};

/* ---------- approvals screen ---------- */
async function refreshBadge(){
  if(DEMO){setBadge(2);return;}
  try{const d=await api("/api/approvals");setBadge((d.pending||[]).length);}
  catch(e){}
}
async function loadApprovals(){
  const box=$("#approvals-body");
  box.innerHTML='<div class="empty"><span class="spin"></span></div>';
  let items;
  if(DEMO)items=DEMO_APPROVALS;
  else{
    try{items=(await api("/api/approvals")).pending||[];}
    catch(e){box.innerHTML='<div class="empty">'+esc(e.message)+"</div>";return;}
  }
  setBadge(items.length);
  if(!items.length){
    box.innerHTML='<div class="empty"><div class="mark">'+I.check+"</div>"
      +"مفيش موافقات مستنية.<br>أي خطوة حساسة هتظهر هنا قبل ما تتنفذ.</div>";
    return;
  }
  box.innerHTML='<div class="sec-title">مستنية قرارك ('+items.length+")"
    +'<button class="btn primary small" id="approve-all">وافق على الكل</button></div>'
    +'<div id="appr-list"></div>';
  const list=box.querySelector("#appr-list");
  items.forEach(it=>approvalCard(list,it,()=>loadApprovals()));
  box.querySelector("#approve-all").onclick=async e=>{
    e.target.disabled=true;
    if(DEMO){DEMO_APPROVALS.length=0;loadApprovals();toast("اتنفذت كل الخطوات");return;}
    try{
      const d=await post("/api/approve/batch",
        {ids:items.map(i=>i.id),approved:true});
      toast(d.reply||"اتنفذت كل الخطوات");loadApprovals();
    }catch(err){toast(err.message);e.target.disabled=false;}
  };
}

/* ---------- self-check wiring (status screen) ---------- */
function wireSelfCheck(box){
  const root=box||document;
  const btn=root.querySelector?root.querySelector("#selfcheck-go"):null;
  const out=root.querySelector?root.querySelector("#selfcheck-box"):null;
  const pth=root.querySelector?root.querySelector("#selfcheck-path"):null;
  const copy=root.querySelector?root.querySelector("#selfcheck-copy"):null;
  if(copy)copy.onclick=()=>{const t=(out&&out.textContent)||"";
    if(navigator.clipboard)navigator.clipboard.writeText(t);
    toast("اتنسخ — ابعته زي ما هو");};
  if(!btn||!out)return;
  btn.onclick=async()=>{
    out.textContent="بنفحص… (بيقفل المحرك ويرجّعه، خد شوية ثواني)";
    try{
      const r=await fetch("/api/selfcheck",{method:"POST",credentials:"same-origin",
        headers:{"Content-Type":"application/json"},body:"{}"});
      const d=await r.json().catch(()=>({}));
      out.textContent=d.text||d.error||"(مفيش تقرير)";
      if(pth&&d.path)pth.textContent=d.path;
    }catch(e){out.textContent="الفحص فشل: "+e.message;}
  };
}

/* ---------- status screen ---------- */
const CAP_AR={browser:"المتصفح",email:"البريد",calendar:"التقويم",
  whatsapp:"واتساب",voice:"الصوت",vision:"الرؤية",code:"تنفيذ الكود",
  files:"الملفات",web:"بحث الويب",telegram:"تيليجرام",
  memory_search:"بحث الذاكرة",semantic_memory:"الذاكرة الدلالية",
  durable_notifications:"تنبيهات دائمة",python_execution:"تنفيذ الكود",
  private_network_access:"الوصول للشبكة الخاصة",workspace_dirs:"مجلدات الشغل",
  tts:"الصوت",agents:"الوكلاء الفرعيون",browser_tools:"أدوات المتصفح"};
async function loadStatus(){
  const box=$("#status-body");
  box.innerHTML='<div class="empty"><span class="spin"></span></div>';
  let st,health,jobs,tools,attempts,cap;
  if(DEMO){({st,health,jobs,tools}=DEMO_STATUS);attempts={attempts:[]};cap={};}
  else{
    try{
      [st,health,jobs,tools,attempts,cap]=await Promise.all([
        api("/api/status"),api("/api/health"),
        api("/api/jobs").catch(()=>({jobs:[]})),
        api("/api/tools").catch(()=>({tools:{}})),
        api("/api/routes/attempts?limit=8").catch(()=>({attempts:[]})),
        api("/api/memory/capacity").catch(()=>({}))]);
    }catch(e){box.innerHTML='<div class="empty">'+esc(e.message)+"</div>";return;}
  }
  const toolCount=Array.isArray(tools.tools)?tools.tools.length
    :Object.keys(tools.tools||{}).length;
  const caps=st.capabilities||health.capabilities||{};
  const providers=st.providers||health.provider||{};
  // القيمة بتتحول جملة عربية قصيرة. ممنوع JSON خام أو مسار مطلق في واجهة إنسان.
  const CAP_WORD={not_installed:"مش مركّب",not_configured:"مش متضبط",
    not_connected:"مش متصل",disabled:"مقفول",enabled:"مفتوح",
    local_sqlite:"محلي على الجهاز",hybrid_fts_plus_embeddings:"نص + متجهات",
    hybrid_fts5_plus_embeddings:"نص + متجهات",sqlite_outbox_with_ack:"صندوق دائم مع تأكيد",
    "hash-fallback":"بديل بسيط (المحرك مقفول)",
    sqlite_outbox_with_ack:"صندوق دائم مع تأكيد",ready:"جاهز"};
  const capPhrase=(k,v)=>{
    if(k==="tts"&&v&&typeof v==="object"){
      const bits=[];
      bits.push(v.browser_speech?"صوت المتصفح شغال":"صوت المتصفح مش شغال");
      bits.push(v.piper?"Piper مركّب":"Piper مش مركّب");
      return bits.join(" · ");
    }
    if(k==="workspace_dirs")return "مجلدات الشغل جوّه مجلد البرنامج";
    if(typeof v==="boolean")return v?"مفتوح":"مقفول";
    if(v&&typeof v==="object")return "متضبط";
    const word=CAP_WORD[String(v)];
    return word||String(v).replace(/_/g," ");
  };
  const capRows=Object.entries(caps).map(([k,v])=>
    '<div class="set-row"><div class="tx"><b>'+esc(CAP_AR[k]||k)+'</b>'
    +'<span class="kx">'+esc(capPhrase(k,v))+"</span></div></div>").join("");
  const provRows=Object.entries(providers).map(([k,v])=>
    '<div class="set-row"><div class="tx"><b dir="ltr">'+esc(k)+'</b>'
    +'<span class="kx">'
    +esc(v.state==="healthy"?"سليم":v.state==="cooldown"?"في تهدئة":"لسه ما اتجربش")
    +(v.consecutive_failures?" · "+v.consecutive_failures+" فشل متتالي":"")
    +"</span></div></div>").join("");
  const atRows=(attempts.attempts||[]).map(a=>
    '<div class="set-row"><div class="tx"><b dir="ltr">'+esc(a.provider||"")
    +' · '+esc(a.model||"")+'</b>'
    +'<span class="kx">'+(a.ok?"ردّ":"فشل")
    +(a.code?" ("+esc(String(a.code))+")":"")+' · '+Number(a.latency_ms||0)+' مللي'
    +(a.key_id&&a.key_id!=="none"?" · مفتاح "+esc(a.key_id):" · بلا مفتاح")
    +"</span></div></div>").join("");
  const jobRows=(jobs.jobs||[]).map(j=>
    '<div class="set-row"><div class="tx"><b>'+esc(j.name||j.prompt||"مهمة")+'</b>'
    +'<span class="kx">'+esc(j.cron||"")+(j.enabled?"":" · موقوفة")+"</span></div></div>").join("");
  const fmtBytes=n=>{
    n=Number(n||0);
    if(n<1024)return n+" بايت";
    if(n<1024*1024)return Math.round(n/1024)+" كيلو";
    return (Math.round(n/1048576*10)/10)+" ميجا";
  };
  const ident=st.identity||{};
  const res=st.resources||{};
  const roleWord={owner:"مالك",trusted:"موثوق",readonly:"قراءة فقط"};
  const viaWord={session:"جلسة متصفح",device:"جهاز مقترن",wizard:"معالج أول تشغيل",cli:"أمر مباشر"};
  const idRows='<div class="sec-title">الهوية</div><div class="kv">'
    +'<div class="set-row"><div class="tx"><b>الاسم</b><span class="kx">'
    +esc(ident.name||"وكيلي")+"</span></div></div>"
    +'<div class="set-row"><div class="tx"><b>الإصدار</b><span class="kx">'
    +esc(ident.version||VERSION)+"</span></div></div>"
    +'<div class="set-row"><div class="tx"><b>الدور</b><span class="kx">'
    +esc(roleWord[ident.role]||"محدود")+"</span></div></div>"
    +'<div class="set-row"><div class="tx"><b>طريقة الدخول</b><span class="kx">'
    +esc(viaWord[ident.via]||"جلسة")+"</span></div></div></div>";
  const resRows='<div class="sec-title">الموارد</div><div class="kv">'
    +'<div class="set-row"><div class="tx"><b>حقائق محفوظة</b><span class="kx">'
    +esc(res.facts==null?"مش معروف":res.facts)+"</span></div></div>"
    +'<div class="set-row"><div class="tx"><b>حقائق مؤرشفة</b><span class="kx">'
    +esc(res.archived==null?0:res.archived)+"</span></div></div>"
    +'<div class="set-row"><div class="tx"><b>حجم الذاكرة</b><span class="kx">'
    +esc(fmtBytes(res.memory_bytes))+"</span></div></div>"
    +'<div class="set-row"><div class="tx"><b>أجهزة مقترنة</b><span class="kx">'
    +esc(res.devices==null?(st.devices??"—"):res.devices)+"</span></div></div>"
    +'<div class="set-row"><div class="tx"><b>مجلدات الشغل</b><span class="kx">'
    +"جوّه مجلد البرنامج</span></div></div></div>";
  const skillList=st.skills||[];
  const skillRows='<div class="sec-title">المهارات ('+skillList.length+")</div>"
    +(skillList.length?'<div class="kv">'+skillList.map(s=>
      '<div class="set-row"><div class="tx"><b bdi dir="ltr">'+esc(s.name||"")
      +'</b><span class="kx">'+esc(s.description||"بلا وصف")+"</span></div></div>").join("")
      +"</div>":'<div class="kv"><div class="row"><span class="k">مفيش مهارات محمّلة</span></div></div>');
  box.innerHTML=
    '<div class="sec-title">فحص الجهاز</div><div class="kv" id="status-selfcheck">'
    +'<div class="set-row"><div class="tx"><b>اختبر الحالات الصعبة</b><span>'
    +"محلي بدون نت، المحرك مقفول، مفيش مفتاح، انقطاع في النص — كل واحدة PASS "
    +"أو FAIL أو COULD-NOT-RUN بسببها</span></div>"
    +'<div class="field"><button class="btn primary small" id="selfcheck-go">افحص</button></div></div>'
    +'<pre id="selfcheck-box" class="sc-pre" dir="ltr"></pre>'
    +'<div class="set-row"><div class="tx"><span id="selfcheck-path"></span></div>'
    +'<div class="field"><button class="btn small" id="selfcheck-copy">انسخ التقرير</button></div></div>'
    +"</div>"
    +'<div class="sec-title">الوصول من بره</div>'
    +'<div class="kv" id="remote-box"><div class="set-row"><div class="tx">'
    +"<span>بنفحص النفق…</span></div></div></div>"
    +idRows
    +resRows
    +skillRows
    +'<div class="grid">'
    +card(I.cpu,"المزوّد الحالي",st.provider||"—","آخر مزوّد رد عليك")
    +card(I.layers,"الأدوات المتاحة",toolCount,"أداة يقدر الوكيل يستخدمها")
    +card(I.phone,"الأجهزة المقترنة",st.devices??"—","جهاز يقدر يكلم الوكيل")
    +card(I.pulse,"الإصدار",VERSION,"وكيل عمرو الشخصي")
    +"</div>"
    +(provRows?'<div class="sec-title">المزوّدون</div><div class="kv">'+provRows+"</div>":"")
    +'<div class="sec-title">آخر محاولات الراوتر</div>'
    +(atRows?'<div class="kv">'+atRows+"</div>"
      :'<div class="kv"><div class="row"><span class="k">مفيش محاولات مسجلة لسه</span></div></div>')
    +(capRows?'<div class="sec-title">القدرات</div><div class="kv">'+capRows+"</div>":"")
    +'<div class="sec-title">المهام المجدولة</div>'
    +(jobRows?'<div class="kv">'+jobRows+"</div>"
      :'<div class="kv"><div class="row"><span class="k">مفيش مهام مجدولة لسه</span></div></div>')
    +'<div class="sec-title">فحص عميق'
    +'<button class="btn small" id="doctor-btn">شغّل الفحص</button></div>'
    +'<div id="doctor-out"><div class="kv"><div class="row">'
    +'<span class="k">بيفحص قواعد البيانات والمساحة والمزوّدين</span></div></div></div>';
  // بعد آخر بناء للصفحة: غير كده التحميل بيتكتب فوقه البناء ويرجع للعنوان المؤقت
  wireSelfCheck(box);
  loadRemoteSettings(box);
  box.querySelector("#doctor-btn").onclick=async e=>{
    const out=box.querySelector("#doctor-out");
    e.target.disabled=true;
    out.innerHTML='<div class="kv"><div class="row"><span class="k">'
      +'<span class="spin"></span> بيفحص…</span></div></div>';
    try{
      const d=DEMO?DEMO_DOCTOR:await api("/api/doctor");
      const rows=Object.entries(d).filter(([k])=>k!=="version").map(([k,v])=>
        '<div class="row"><span class="k mono">'+esc(k)+'</span><span class="v mono">'
        +esc(typeof v==="object"?JSON.stringify(v).slice(0,160):v)+"</span></div>").join("");
      out.innerHTML='<div class="kv">'+rows+"</div>";
    }catch(err){out.innerHTML='<div class="kv"><div class="row"><span class="k">'
      +esc(err.message)+"</span></div></div>";}
    e.target.disabled=false;
  };
  function card(icon,k,v,s){
    return '<div class="card"><div class="k">'+icon+esc(k)
      +'</div><div class="v">'+esc(v)+'</div><div class="s">'+esc(s)+"</div></div>";
  }
}

/* ---------- settings screen ---------- */
/* ---------- مفاتيح المزودين: مخزن مشفّر على الجهاز ---------- */
let KEYS={items:[],providers:[],store:{}};
const KEY_DOT={ok:"",untested:"idle",invalid:"off",quota:"warn",unreachable:"warn"};
function keyRow(it){
  const cls=KEY_DOT[it.status]||"idle";
  const last=it.last_check?(" · آخر فحص: "+fmtTime(it.last_check)):"";
  const won=it.last_success?(" · آخر نجاح: "+fmtTime(it.last_success)):"";
  return '<div class="set-row" data-row="'+esc(it.id)+'"><div class="tx">'
    +'<b><span class="dot '+cls+'"></span> '+esc(it.provider)
    +(it.label?" · "+esc(it.label):"")+'</b>'
    +'<span class="kx kxl">'+esc(it.masked)+'</span>'
    +'<span class="kx">'+esc(it.status_label||"")+last+won
    +(it.last_error?" · "+esc(it.last_error):"")+'</span></div>'
    +'<div class="field" data-act="'+esc(it.id)+'">'
    +'<button class="btn small" data-kcheck="'+esc(it.id)+'">افحص</button>'
    +'<button class="btn ghost small" data-kreplace="'+esc(it.id)+'">استبدل</button>'
    +'<button class="btn danger small" data-kdel="'+esc(it.id)+'">احذف</button>'
    +'</div></div>';
}
async function keysRefresh(){
  try{ KEYS=await api("/api/settings/keys"); }
  catch(e){ KEYS={items:[],providers:[],
    store:{protector_line:"تعذر قراءة المخزن: "+e.message,path:""}}; }
  keysPaint();
}
function keysPaint(){
  const box=$("#keys-box"); if(!box)return;
  const s=KEYS.store||{};
  let html='<div class="set-row"><div class="tx"><b>المخزن</b>'
    +'<span>'+esc(s.protector_line||"")+'</span>'
    +'<span class="kx kxl" title="'+esc(s.path||"")+'">'+esc(s.path_short||s.path||"")+'</span></div></div>';
  const items=KEYS.items||[];
  html+=items.length?items.map(keyRow).join("")
    :'<div class="set-row"><div class="tx"><span>مفيش مفاتيح مخزّنة لسه.</span></div></div>';
  const stored=new Set(items.map(i=>String(i.provider).toLowerCase()));
  const avail=(KEYS.providers||[]).filter(p=>!stored.has(String(p.name).toLowerCase()));
  html+='<div class="set-row"><div class="tx"><b>ضيف مفتاح</b>'
    +'<span>بيتخزن مشفّر جوّه مجلد البرنامج، وما بيرجعش للشاشة تاني</span></div>'
    +'<div class="field">'
    +(avail.length?'<select id="key-provider">'
      +avail.map(p=>'<option value="'+esc(p.name)+'">'+esc(p.name)+'</option>').join("")
      +"</select>":'<span>كل المزودين عندهم مفاتيح</span>')
    +'<input id="key-value" type="password" dir="ltr" '
    +'placeholder="المفتاح" autocomplete="off" spellcheck="false">'
    +'<button class="btn primary small" id="key-save">خزّن</button></div></div>';
  box.innerHTML=html;
  const save=$("#key-save");
  if(save)save.onclick=async()=>{
    const p=$("#key-provider"), v=$("#key-value");
    if(!p||!v||!v.value.trim()){toast("الصق المفتاح الأول");return;}
    save.disabled=true;
    try{
      const r=await post("/api/settings/keys",{action:"add",provider:p.value,key:v.value});
      toast(r.message||"اتخزن"); await keysRefresh();
    }catch(e){toast(e.message);save.disabled=false;}
  };
  box.querySelectorAll("[data-kcheck]").forEach(b=>{
    b.onclick=async()=>{
      b.disabled=true;
      try{ const r=await post("/api/settings/keys",{action:"check",id:b.dataset.kcheck});
        toast(r.message||"اتفحص"); await keysRefresh(); }
      catch(e){toast(e.message);b.disabled=false;}
    };
  });
  box.querySelectorAll("[data-kreplace]").forEach(b=>{
    b.onclick=()=>{
      const id=b.dataset.kreplace;
      const row=box.querySelector('[data-row="'+id+'"]'); if(!row)return;
      const field=row.querySelector('[data-act="'+id+'"]'); if(!field)return;
      field.innerHTML='<input type="password" dir="ltr" id="kr-in" '
        +'autocomplete="off" placeholder="المفتاح الجديد">'
        +'<button class="btn primary small" id="kr-go">خزّن</button>'
        +'<button class="btn ghost small" id="kr-no">إلغاء</button>';
      $("#kr-no").onclick=()=>keysPaint();
      $("#kr-go").onclick=async()=>{
        const v=$("#kr-in"); if(!v||!v.value.trim()){toast("الصق المفتاح");return;}
        const it=(KEYS.items||[]).find(x=>x.id===id);
        try{ await post("/api/settings/keys",{action:"add",
            provider:it?it.provider:"",key:v.value,label:it?it.label:""});
          toast("المفتاح اتبدّل في مكانه"); await keysRefresh(); }
        catch(e){toast(e.message);}
      };
    };
  });
  box.querySelectorAll("[data-kdel]").forEach(b=>{
    b.onclick=()=>{
      const id=b.dataset.kdel;
      const row=box.querySelector('[data-row="'+id+'"]'); if(!row)return;
      const field=row.querySelector('[data-act="'+id+'"]'); if(!field)return;
      field.innerHTML='<span>تأكيد الحذف؟</span>'
        +'<button class="btn danger small" id="kd-yes">أيوه</button>'
        +'<button class="btn ghost small" id="kd-no">لأ</button>';
      $("#kd-no").onclick=()=>keysPaint();
      $("#kd-yes").onclick=async()=>{
        try{ await post("/api/settings/keys",{action:"delete",id:id,confirm:true});
          toast("المفتاح اتحذف من الجهاز"); await keysRefresh(); }
        catch(e){toast(e.message);}
      };
    };
  });
}
/* ---------- مين ينفّذ الأداة لما الوكيل المحلي مش موجود ---------- */
async function renderExec(){
  const box=$("#exec-box"); if(!box)return;
  let d;
  try{ d=await api("/api/settings/tool-exec"); }
  catch(e){ box.innerHTML='<div class="set-row"><div class="tx"><span>'
      +esc(e.message)+'</span></div></div>'; return; }
  const seg='<div class="seg" id="exec-seg">'
    +(d.options||[]).map(o=>'<button data-exec="'+esc(o.id)+'" class="'
      +(o.id===d.value?"on":"")+'">'+esc(o.label)+'</button>').join("")+"</div>";
  const cur=(d.options||[]).find(o=>o.id===d.value)||{};
  const warn=(d.value==="local"&&!d.engine_running)
    ?'<span class="kx">لو المحرك مقفول، الأدوات مش هتتنفذ خالص — '
     +'شغّله من «الحالة» أو اختار «اللي متاح»</span>':"";
  box.innerHTML='<div class="set-row"><div class="tx"><b>لما الوكيل المحلي مش موجود</b>'
    +'<span class="kx">'+esc(d.engine_line||"")+'</span>'
    +'<span class="kx">'+esc(cur.note||"")+'</span>'+warn+'</div>'+seg+'</div>';
  box.querySelectorAll("[data-exec]").forEach(b=>{
    b.onclick=async()=>{
      try{
        const r=await post("/api/settings/tool-exec",{value:b.dataset.exec});
        toast(r.message||"اتحفظ"); renderExec();
      }catch(e){toast(e.message);}
    };
  });
}
function renderKeys(){ keysRefresh(); }
function renderSettings(){
  const box=$("#settings-body");
  if(!box)return;
  const seg=(name,opts,val)=>'<div class="seg" data-seg="'+name+'">'
    +opts.map(([v,l])=>'<button data-v="'+v+'" class="'+(v===val?"on":"")+'">'
      +l+"</button>").join("")+"</div>";
  box.innerHTML=
    '<div class="sec-title">المظهر</div><div class="kv">'
    +row("الوضع","داكن أو فاتح أو حسب جهازك",seg("theme",
      [["dark","داكن"],["light","فاتح"],["auto","تلقائي"]],prefs.theme))
    +row("حجم الخط","بيتطبق على الواجهة كلها",
      '<input type="range" id="fs-range" min="14" max="19" step="1" value="'+prefs.fs+'">')
    +"</div>"
    +'<div class="sec-title">الجهاز والاقتران</div><div class="kv">'
    +row("حالة الاقتران",AUTH.authenticated
        ?"الجهاز ده مقترن بجلسة آمنة (الدور: "+(AUTH.role||"trusted")+")"
        :"مش مقترن — اكتب كود الاقتران اللي ظاهر على الكمبيوتر",
      AUTH.authenticated?'<button class="btn danger small" id="unpair">تسجيل الخروج</button>':"")
    +'<div class="set-row"><div class="tx"><b>اقتران جهاز جديد</b>'
    +"<span>اكتب الكود اللي ظاهر على الكمبيوتر</span></div>"
    +'<div class="field"><input type="tel" inputmode="numeric" class="code-in" '
    +'id="set-pair-code" maxlength="6" placeholder="••••••">'
    +'<button class="btn primary small" id="set-pair-go">اقترن</button></div></div>'
    +'<div class="set-row" id="qr-row"><div class="tx"><b>امسح الكود بالموبايل</b>'
    +'<span id="qr-msg">بنجهّز كود وQR…</span></div>'
    +'<div class="field"><button class="btn small" id="qr-new">كود جديد</button></div>'
    +'<div class="qr-box" id="qr-box"></div></div>'
    +"</div>"
    +'<div class="sec-title">الموديلات المحلية</div>'
    +'<div class="kv" id="models-box"><div class="set-row"><div class="tx">'
    +"<span>بنفحص الموديلات…</span></div></div></div>"
    +'<div class="sec-title">قياس السرعة</div>'
    +'<div class="kv" id="bench-box"><div class="set-row"><div class="tx">'
    +"<span>بنقرا آخر قياس…</span></div></div></div>"
    +'<div class="sec-title">تنفيذ الأدوات</div>'
    +'<div class="kv" id="exec-box"><div class="set-row"><div class="tx">'
    +"<span>بنقرا الإعداد…</span></div></div></div>"
    +'<div class="sec-title">مفاتيح المزودين</div>'
    +'<div class="kv" id="keys-box"><div class="set-row"><div class="tx">'
    +"<span>بنقرا المخزن…</span></div></div></div>"
    +'<div class="sec-title">الموبايل على الشبكة المحلية</div>'
    +'<div class="kv" id="lan-box"><div class="set-row"><div class="tx">'
    +"<span>بنفحص حالة الشبكة…</span></div></div></div>"
    +'<div class="sec-title">تطوير النفس</div>'
    +'<div class="kv" id="selfdev-box"><div class="set-row"><div class="tx">'
    +"<span>بنقرا السجل…</span></div></div></div>"
    +'<div class="sec-title">التنبيهات والمحادثة</div><div class="kv">'
    +row("تنبيهات داخل التطبيق","التذكيرات والنتائج تظهر في المحادثة",
      '<label class="switch"><input type="checkbox" id="notify-sw"'
      +(prefs.notify?" checked":"")+'><i></i></label>')
    +row("سجل المحادثة","محفوظ على الجهاز ده بس ("+history.length+" رسالة)",
      '<button class="btn danger small" id="clear-history">مسح السجل</button>')
    +"</div>"
    +'<div class="sec-title">عن الوكيل</div><div class="kv">'
    +'<div class="row"><span class="k">الإصدار</span><span class="v" dir="ltr">'
    +VERSION+"</span></div>"
    +'<div class="row"><span class="k">التشغيل</span><span class="v">محلي على جهازك</span></div>'
    +'<div class="row"><span class="k">قاعدة الأمان</span>'
    +'<span class="v">مفيش تنفيذ حساس من غير موافقتك</span></div>'
    +"</div>";
  wireSelfCheck(null);
  renderExec();
  renderKeys();
  const scCopy=$("#selfcheck-copy");
  if(scCopy)scCopy.onclick=()=>{
    const t=($("#selfcheck-box")||{}).textContent||"";
    if(navigator.clipboard)navigator.clipboard.writeText(t);
    toast("اتنسخ — ابعته زي ما هو");
  };
  const scBtn=$("#selfcheck-go");
  if(scBtn)scBtn.onclick=async()=>{
    const out=$("#selfcheck-box");
    if(!out)return;
    out.textContent="بنفحص… (بيقفل المحرك ويرجّعه، خد شوية ثواني)";
    try{
      const r=await fetch("/api/selfcheck",{method:"POST",credentials:"same-origin",
        headers:{"Content-Type":"application/json"},body:"{}"});
      const d=await r.json().catch(()=>({}));
      out.textContent=d.text||d.error||"(مفيش تقرير)";
      const pth=$("#selfcheck-path"); if(pth&&d.path)pth.textContent=d.path;
    }catch(e){out.textContent="الفحص فشل: "+e.message;}
  };
  function row(t,s,ctrl){
    return '<div class="set-row"><div class="tx"><b>'+t+"</b><span>"+s
      +"</span></div>"+ctrl+"</div>";
  }
  box.querySelectorAll("[data-seg]").forEach(segEl=>{
    segEl.querySelectorAll("button").forEach(b=>b.onclick=()=>{
      prefs[segEl.dataset.seg]=b.dataset.v;savePrefs();applyTheme();renderSettings();
    });
  });
  box.querySelector("#fs-range").oninput=e=>{
    prefs.fs=+e.target.value;savePrefs();
    document.documentElement.style.setProperty("--fs",prefs.fs+"px");
  };
  box.querySelector("#notify-sw").onchange=e=>{
    prefs.notify=e.target.checked;savePrefs();
    toast(prefs.notify?"التنبيهات شغالة":"التنبيهات وقفت");
  };
  const unpair=box.querySelector("#unpair");
  if(unpair)unpair.onclick=async()=>{
    try{await post("/api/logout",{});}catch(e){}
    AUTH={authenticated:false,role:null};
    toast("اتسجل الخروج واتلغت الجلسة");renderSettings();checkConn();
    $("#pair-overlay").classList.add("on");
  };
  box.querySelector("#set-pair-go").onclick=()=>
    pair(box.querySelector("#set-pair-code").value.trim());
  /* QR الربط: نفس الكود ونفس العنوان اللي في logs/pair.txt — من نفس النداء */
  const loadQr=async(force)=>{
    const qb=box.querySelector("#qr-box"), qm=box.querySelector("#qr-msg");
    if(!qb||!qm)return;
    try{
      const d=await post("/api/pair/qr",{new:!!force});
      if(d.svg){
        qb.innerHTML=d.svg;
        qm.innerHTML='امسحه بكاميرا الموبايل — العنوان '
          +'<b class="mono" dir="ltr">'+esc(d.host)+'</b> والكود '
          +'<b class="mono" dir="ltr">'+esc(d.code)+'</b>'
          +(d.warning?'<br><span class="warn-line">'+esc(d.warning)+"</span>":"");
      }else{
        qb.innerHTML="";
        qm.textContent=d.warning||"مفيش عنوان شبكة — الموبايل مش هيوصل";
      }
    }catch(e){ qm.textContent=e.message; }
  };
  loadQr(false);
  const qrNew=box.querySelector("#qr-new");
  if(qrNew)qrNew.onclick=()=>loadQr(true);
  box.querySelector("#clear-history").onclick=()=>{
    history=[];localStorage.removeItem("agent_history");
    chatEl.innerHTML="";welcome();renderSettings();toast("اتمسح سجل المحادثة");
  };
  loadBenchSettings(box);
  loadLanSettings(box);
  loadModelsSettings(box);
  loadRemoteSettings(box);
  loadSelfDevSettings(box);
}


function engineRow(d){
  const e=d.engine||{};
  const where=e.models_dir||d.models_dir||"";
  if(!e.binary)return '<div class="set-row"><div class="tx"><b>المحرك</b><span>'
    +"مفيش محرك في مجلد التطبيق بعد — التنزيل بيحصل من هنا، والنافذة بتفضل شغالة."
    +"</span></div><div class=\"field\">"
    +'<button class="btn primary small" id="engine-get">نزّل المحرك</button>'
    +"</div></div>";
  const inst=d.install||{};
  const prog=(inst.phase==="downloading"||inst.phase==="extracting")
    ? '<div class="set-row"><div class="tx"><span id="eng-prog">'
      +esc(inst.message||"بننزّل المحرك…")+' — '+Number(inst.percent||0)+'%'
      +(inst.resumable===false?" · السيرفر مش بيدعم الاستكمال":" · لو النت قطع هيكمّل")
      +"</span></div></div>"
    : (inst.phase==="failed"
      ? '<div class="set-row"><div class="tx"><span>'+esc(inst.message||"فشل التنزيل")
        +" — جرّب تاني، هيكمّل من اللي اتنزّل.</span></div></div>" : "");
  const engLog=(d.engine&&d.engine.log)
    ?'<span class="kx kxl" title="'+esc(d.engine.log)+'">'
      +esc(String(d.engine.log).split(/[\\/]/).slice(-2).join("/"))+'</span>':"";
  const engRestart=(d.engine&&Number(d.engine.restarts||0)>0)
    ?'<span class="kx">'+(d.engine.gave_up
        ?'المحرك مات مرتين — وقفنا المحاولة، والسجل بيقول السبب'
        :'اتعاد تشغيله مرة بعد ما وقف')+'</span>':"";
  return '<div class="set-row"><div class="tx"><b>المحرك</b><span>'
    +esc(e.bundled?"جوّه مجلد التطبيق":"من الجهاز")+' · '
    +(e.running?"شغال"+(e.version?" · "+esc(String(e.version)):""):"مقفول")
    +' · الموديلات في <span dir="ltr">'+esc(where)+"</span></span>"
    +engLog+engRestart+'</div></div>'
    +prog;
}

async function loadSelfDevSettings(box){
  const el=box.querySelector("#selfdev-box"); if(!el)return;
  let d;
  try{d=await post("/api/selfdev/history",{limit:10});}
  catch(e){el.innerHTML='<div class="set-row"><div class="tx"><b>تطوير النفس</b>'
    +"<span>السجل للمالك بس.</span></div></div>";return;}
  const rows=(d.changes||[]);
  if(!rows.length){
    el.innerHTML='<div class="set-row"><div class="tx"><span>'
      +"مفيش اقتراحات لسه. الوكيل بيقترح تغييرات على مهاراته وإعداده، ومفيش "
      +"تغيير بيوصل من غير موافقتك.</span></div></div>";
    return;
  }
  const label={proposed:"مقترح",awaiting_approval:"مستني موافقتك",
    applied:"اتنفذ",reverted:"اترفض/اترجّع",refused:"مرفوض"};
  el.innerHTML=rows.map(c=>{
    const st=label[c.status]||c.status;
    const diff=(c.diff||"").slice(0,1200);
    return '<div class="set-row"><div class="tx"><b>'+esc(c.kind)+' — '+esc(st)
      +'</b><span>'+esc((c.note||"").slice(0,200))+'</span></div><div class="field">'
      +(c.status==="proposed"?'<button class="btn primary small" data-sd-apply="'+esc(c.id)+'">طبّق</button>'
        +'<button class="btn small" data-sd-reject="'+esc(c.id)+'">ارفض</button>':"")
      +(c.status==="applied"?'<button class="btn small" data-sd-undo="'+esc(c.id)+'">رجّع</button>':"")
      +"</div></div>"
      +((diff&&c.status!=="refused"&&c.status!=="rejected"
          &&diff.indexOf("(مفيش تغيير")!==0)?'<pre class="sc-pre" dir="ltr">'+esc(diff)+"</pre>":"");
  }).join("");
  const finish=async(out)=>{
    if(out&&out.code==="needs_approval"&&out.approval_id){
      const ok=await post("/api/approve",{id:out.approval_id,approved:true});
      toast(ok.reply||"اتنفذ بعد موافقتك");
    } else { toast(out&&out.reason?out.reason:"اتعمل"); }
    loadSelfDevSettings(box);
  };
  el.querySelectorAll("[data-sd-apply]").forEach(b=>b.onclick=async()=>{
    try{finish(await post("/api/selfdev/apply",{change_id:b.dataset.sdApply}));}
    catch(e){toast(e.message);}});
  el.querySelectorAll("[data-sd-reject]").forEach(b=>b.onclick=async()=>{
    try{const r=await post("/api/selfdev/reject",
      {change_id:b.dataset.sdReject, reason:"مش عايزه"});
      toast(r.note||r.reason||"اترفض");}catch(e){toast(e.message);}
    loadSelfDevSettings(box);});
  el.querySelectorAll("[data-sd-undo]").forEach(b=>b.onclick=async()=>{
    try{finish(await post("/api/selfdev/undo",{change_id:b.dataset.sdUndo}));}
    catch(e){toast(e.message);}});
}

async function loadRemoteSettings(box){
  const el=box.querySelector("#remote-box"); if(!el)return;
  let d;
  try{d=await api("/api/settings/remote");}
  catch(e){el.innerHTML='<div class="set-row"><div class="tx"><b>النفق</b>'
    +"<span>الإعداد ده للمالك بس.</span></div></div>";return;}
  if(!d.available){
    el.innerHTML='<div class="set-row"><div class="tx"><b>مفيش نفق</b><span>'
      +"عميل النفق مش في مجلد التطبيق — الوصول من بره مش متاح.</span></div></div>";
    return;
  }
  const label=d.stable?"عنوان ثابت (نفق باسم)"
    :"عنوان مؤقت — بيتغيّر مع كل تشغيل. العنوان الثابت محتاج نطاق مفعّل، "
     +"والنطاق المسجّل (amrahmed.eu.org) لسه مش مفعّل في DNS.";
  el.innerHTML='<div class="set-row"><div class="tx"><b>'
    +(d.url?esc(d.url):"مفيش عنوان دلوقتي")+'</b><span>'+esc(label)
    +(d.running?"":" · النفق مش شغال")+'</span></div>'
    +(d.url?'<div class="field"><button class="btn small" id="copy-remote">انسخ</button></div>':"")
    +"</div>"
    +'<div class="set-row"><div class="tx"><b>نفق ثابت (لما النطاق يشتغل)</b><span>'
    +"حط التوكن واسم النطاق هنا مرة واحدة، وأول تشغيل بعد كده بيفتح الثابت "
    +"بدل المؤقت — من غير بناء جديد.</span></div></div>"
    +'<div class="set-row"><div class="field">'
    +'<input type="password" id="tunnel-token" placeholder="tunnel token" dir="ltr">'
    +'<input type="text" id="tunnel-host" placeholder="wakil.example.com" dir="ltr">'
    +'<button class="btn small" id="tunnel-save">احفظ</button></div></div>';
  const save=el.querySelector("#tunnel-save");
  if(save)save.onclick=async()=>{
    try{const r=await post("/api/settings/remote",{action:"save",
      token:($("#tunnel-token")||{}).value||"",
      hostname:($("#tunnel-host")||{}).value||""});
      toast(r.message||r.reason||"اتحفظ");}catch(e){toast(e.message);}
    loadRemoteSettings(box);};
  const btn=el.querySelector("#copy-remote");
  if(btn)btn.onclick=()=>{navigator.clipboard&&navigator.clipboard.writeText(d.url);
    toast("اتنسخ");};
}

/* Operations screen: live stream from the on-disk log, no secrets. */
let opsTimer=null, opsSeq=0, opsRows=[];
function opsRender(){
  const list=$("#ops-list"); if(!list)return;
  if(!opsRows.length){ list.innerHTML='<div class="ops-empty">مفيش عمليات لسه.</div>'; return; }
  list.innerHTML=opsRows.map(e=>{
    const extra=Object.keys(e).filter(k=>!["seq","at","level","kind","message"].includes(k))
      .map(k=>k+"="+e[k]).join(" · ");
    return '<div class="ops-row '+esc(e.level)+'"><span class="t">'+esc((e.at||"").slice(11))+
      '</span><span class="k">'+esc(e.kind)+'</span><span class="m">'+esc(e.message)+
      (extra?' <span class="x">'+esc(extra)+'</span>':'')+'</span>'+
      '<span class="x">#'+esc(e.seq)+'</span></div>';
  }).join("");
  const f=$("#ops-foot");
  if(f) f.textContent=(opsRows.length)+" حدث معروض · آخر رقم "+opsSeq;
}
async function opsLoad(){
  const q=($("#ops-q")||{}).value||"", lv=($("#ops-level")||{}).value||"";
  try{
    const d=await api("/api/ops?since=0&limit=300&level="+encodeURIComponent(lv)+
      "&q="+encodeURIComponent(q));
    opsRows=(d&&d.events)||[]; opsSeq=(d&&d.count)||0;
  }catch(e){ opsRows=[]; }
  opsRender();
}
function opsStart(){
  if(opsTimer)return;
  opsLoad();
  opsTimer=setInterval(async()=>{
    if(!document.getElementById("screen-ops")||!document.getElementById("screen-ops").classList.contains("on"))return;
    const q=($("#ops-q")||{}).value||"", lv=($("#ops-level")||{}).value||"";
    try{
      const d=await api("/api/ops?since="+opsSeq+"&limit=300&level="+encodeURIComponent(lv)+
        "&q="+encodeURIComponent(q));
      if(d&&d.events&&d.events.length){
        opsRows=opsRows.concat(d.events).slice(-500);
        opsSeq=d.count; opsRender();
      }
    }catch(e){}
  }, 1000);
  const c=$("#ops-copy"); if(c)c.onclick=()=>{
    const txt=opsRows.map(e=>e.at+" "+e.level+" "+e.kind+" "+e.message).join("\n");
    navigator.clipboard&&navigator.clipboard.writeText(txt); toast("اتنسخ");};
  const f=$("#ops-folder"); if(f)f.onclick=async()=>{
    try{const r=await post("/api/ops/open",{}); toast(r.message||"اتفتح");}catch(e){toast(e.message);}};
  const q=$("#ops-q"); if(q)q.oninput=()=>opsLoad();
  const lv=$("#ops-level"); if(lv)lv.onchange=()=>opsLoad();
}
/* Local models (v1.0.6): catalog + one-click pull + primary switch */
async function loadModelsSettings(box){
  const el=box.querySelector("#models-box"); if(!el)return;
  let d;
  try{d=await api("/api/settings/models");}
  catch(e){el.innerHTML='<div class="set-row"><div class="tx"><b>الموديلات</b>'
    +"<span>الإعداد ده للمالك بس.</span></div></div>";return;}
  // المحرك بقى جوّه الحزمة (llama.cpp): مفيش حزمة يتنزّلها ومفيش زرار تنزيل.
  const packRow = '';
  const engineLine = (d.engine && !d.engine.binary)
    ? '<div class="set-row"><div class="tx"><b>محرك الموديلات مش مقروء</b>'
      +'<span>الملف جوّه مجلد البرنامج بس مش اتقرا. إعادة تركيب النسخة بترجّعه — '
      +'مفيش تنزيل ولا إعداد مطلوب منك.</span></div></div>'
    : '';
  // اللي متثبت فعلاً على الجهاز: من مجلد الموديلات نفسه، فوق الكتالوج.
  const det=d.installed_detail||{models:[],unmapped:[],loose:[],path:d.models_dir||""};
  const fmtSize=b=>{const n=Number(b||0);
    if(n>=1073741824)return (n/1073741824).toFixed(1)+" جيجا";
    if(n>=1048576)return Math.round(n/1048576)+" ميجا";
    if(n>=1024)return Math.max(1,Math.round(n/1024))+" كيلو";
    return n+" بايت";};
  // الموديل الافتراضي أول حاجة: متثبّت ومتحقَّق، ولا بينزل، ولا فشل بسبب.
  const dflt=(d.catalog||[]).find(m=>m.role==="default")||{};
  const pull=d.pull||{};
  let banner="";
  if(dflt.installed){
    banner='<div class="set-row"><div class="tx"><b>الموديل الافتراضي: متثبّت</b>'
      +'<span class="kx">'+esc(dflt.name||"")+'</span>'
      +'<span class="kx">'+esc((d.verified&&d.verified.message)||"")+'</span></div></div>';
  } else if(pull.running){
    banner='<div class="set-row"><div class="tx"><b>بننزّل الموديل الافتراضي</b>'
      +'<span class="kx">'+esc(dflt.name||"")+'</span>'
      +'<span class="kx">'+esc(pull.message||"")+'</span>'
      +'<span class="kx">'+Number(pull.percent||0)+'%</span></div></div>';
  } else if(pull.done && pull.ok===false){
    banner='<div class="set-row"><div class="tx"><b>تنزيل الموديل الافتراضي فشل</b>'
      +'<span class="kx">'+esc(dflt.name||"")+'</span>'
      +'<span class="kx">'+esc(pull.message||"")+'</span></div>'
      +'<div class="field"><button class="btn primary small" id="dl-default">جرّب تاني</button></div></div>';
  } else {
    banner='<div class="set-row"><div class="tx"><b>الموديل الافتراضي مش متثبّت</b>'
      +'<span class="kx">'+esc(dflt.name||"")+' — بيتنزّل من جوه النافذة، من غير أي أوامر</span></div>'
      +'<div class="field"><button class="btn primary small" id="dl-default">نزّله دلوقتي</button></div></div>';
  }
  // المحرك المدمج: الموديل بتاعه وحالة تنزيله — سطر واحد بالعربي، وزرار واحد.
  const gg=d.gguf||null;
  if(gg&&gg.error){
    // الخطأ بيتعرض — زرار مخفي مش رسالة خطأ.
    banner='<div class="set-row" id="gguf-row"><div class="tx"><b>موديل المحرك المدمج</b>'
      +'<span class="kx">'+esc(gg.error_text||gg.error)+'</span></div>'
      +'<div class="field"><button class="btn small" id="gguf-retry">إعادة المحاولة</button></div></div>'
      +banner;
  }else if(gg){
    const pick=(gg.models||[]).find(m=>m.key===gg.default)||{};
    const p=gg.progress||{};
    if(gg.installed){
      banner='<div class="set-row"><div class="tx"><b>موديل المحرك المدمج: متثبّت ومتحقَّق</b>'
        +'<span class="kx">'+esc(pick.label||"")+'</span></div></div>'+banner;
    }else{
      const line=(p.state==="downloading"||p.state==="error")
        ?esc(p.text||"") :esc(gg.empty_note||gg.reason||"بيتنزّل جوّه التطبيق ويتحقق من بصمته");
      banner='<div class="set-row" id="gguf-row"><div class="tx"><b>موديل المحرك المدمج</b>'
        +'<span class="kx">'+esc(pick.label||"")+'</span>'
        +'<span class="kx" id="gguf-line">'+line+'</span>'
        +((gg.placement)?'<span class="kx">التوزيع: '+esc(String(gg.placement.ngl))+' طبقة على الكارت، سياق '
          +esc(String(gg.placement.ctx))+'، كاش '+esc(String(gg.placement.kv_type))+'</span>':'')+'</div>'
        +'<div class="field"><button class="btn primary small" id="gguf-get">نزّله دلوقتي</button></div></div>'
        +banner;
    }
  }
  let inst=banner+'<div class="sec-title">المثبّت على جهازك</div>';
  inst+='<div class="set-row"><div class="tx"><span class="kx kxl" title="'
    +esc(det.path||"")+'">'+esc(det.path_short||det.path||"")+'</span></div></div>';
  if((det.models||[]).length){
    inst+=det.models.map(m=>'<div class="set-row"><div class="tx"><b>'+esc(m.name)+'</b>'
      +'<span class="kx">'+(m.missing
        ?('مفيش ملفات على القرص — المتوقع '+esc(fmtSize(m.declared_bytes)))
        :('الحجم على القرص: '+esc(fmtSize(m.size_bytes))))+'</span>'
      +'<span class="kx">'+esc(m.state||"")+(m.files?(' · '+m.files+' ملف'):"")
      +(m.missing?(' · '+m.missing+' طبقة مش موجودة'):"")+'</span></div>'
      +(d.probe_enabled?'<div class="field"><button class="btn small" data-probe="'
        +esc(m.name)+'">افحص</button></div>':"")
      +'</div>').join("");
  } else if(!(det.unmapped||[]).length && !(det.loose||[]).length){
    inst+='<div class="set-row"><div class="tx"><span>مفيش أي ملف موديل في المجلد ده.</span></div></div>';
  }
  if((det.unmapped||[]).length){
    inst+='<div class="sec-title">ملفات في المجلد بلا تعريف</div>'
      +det.unmapped.map(u=>'<div class="set-row"><div class="tx"><b class="kxl">'
        +esc(u.name)+'</b><span class="kx">'+esc(fmtSize(u.size_bytes))
        +' · مش مربوطة بأي موديل معروف</span></div></div>').join("");
  }
  if((det.loose||[]).length){
    inst+='<div class="sec-title">ملفات محطوطة في المجلد</div>'
      +det.loose.map(u=>'<div class="set-row"><div class="tx"><b class="kxl">'
        +esc(u.name)+'</b><span class="kx">'+esc(fmtSize(u.size_bytes))
        +' · '+(u.gguf&&u.gguf.ok?'ملف GGUF محطوط في المجلد':'ملف عادي مش مسجل في المحرك')+'</span>'
        +(u.gguf_line?'<span class="kx">'+esc(u.gguf_line)+'</span>':"")
        +'</div></div>').join("");
  }
  const cleanRow='<div class="sec-title">تنضيف الموديلات القديمة</div>'
    +'<div class="set-row"><div class="tx"><b>نضّف اللي مش محتاجه</b>'
    +'<span class="kx">بندوّر على الموديلات على كل الأقراص، ونعرضها الأول — '
    +'مفيش حاجة بتتحذف غير لما توافق.</span></div>'
    +'<div class="field"><button class="btn small" id="clean-scan">اعرض الموديلات</button></div></div>'
    +'<div id="clean-panel"></div>';
  el.innerHTML=engineLine+inst+packRow+cleanRow+'<div class="sec-title">النزّل من الكتالوج</div>'
    +'<div class="set-row"><div class="tx"><b>جهازك</b><span>'
    +esc(String(d.hardware_ar||"").replace(/^جهازك:\s*/,""))+'</span></div></div>'
    +d.catalog.map(m=>'<div class="set-row"><div class="tx"><b>'+esc(m.label_ar)
      +'</b><span class="kx">'+esc(m.note_ar)+'</span>'
      +'<span class="kx">الحجم: '+esc(String(m.size_gb))+' جيجا</span>'
      +'<span class="kx">'+esc(m.ram_ar)+'</span>'
      +'<span class="kx">'
      +(m.is_primary?'<b>الأساسي دلوقتي</b>':m.installed?'موجود على الجهاز':'لسه مش متنزّل')
      +'</span></div><div class="field">'
      +(m.installed?"":'<button class="btn small" data-pull="'+esc(m.name)+'">نزّل</button>')
      +(m.primary&&!m.is_primary&&m.installed?'<button class="btn primary small" data-primary="'
        +esc(m.name)+'">خلّيه الأساسي</button>':"")
      +"</div></div>").join("")
    +(d.probe?'<div class="set-row"><div class="tx"><b>فحص الموديل</b>'
      +'<span class="kx">'+esc(d.probe.model||"")+' — '+esc(d.probe.verdict||"")+'</span>'
      +'<span class="kx">'+(d.probe.tools_ok?"نادى الأداة: "+esc(d.probe.tool_name||"")
        :"ما ناداش أداة")+'</span>'
      +'<span class="kx">آخر فحص: '+fmtTime(d.probe.at||0)+'</span></div></div>':"")
    +(d.probe_enabled?'<div class="set-row"><div class="tx"><b>افحص الموديل</b>'
      +'<span>سؤال عادي وسؤال بأداة، والنتيجة تتكتب هنا</span></div>'
      +'<div class="field"><button class="btn small" id="probe-go">افحص</button></div></div>':"")
    +'<div class="set-row"><div class="tx"><span id="pull-msg">'
    +esc((d.pull&&d.pull.message)||"")+"</span></div></div>";
  const cleanBtn=$("#clean-scan");
  const cleanRender=(panel,r,result)=>{
    const items=(r&&r.items)||[];
    if(!items.length){
      panel.innerHTML='<div class="clean"><div class="crow">مفيش موديلات قديمة.</div>'
        +(result?'<div class="kx">'+esc(result)+'</div>':'')+'</div>';
      return;
    }
    panel.innerHTML='<div class="clean"><div class="tot">'+hind(items.length)
      +' موديل · هيتحرر '+esc(String(r.total_text))+'</div>'
      +items.map((it)=>'<label class="crow"><input type="checkbox" data-p="'+esc(it.path)+'"'
        +(it.selectable===false?' disabled':'')+'>'
        +'<span class="nm">'+esc(it.name)+'<br><span class="tag'+(it.partial?" part":"")+'">'
        +esc(it.kind_text||"")+'</span> <span class="tag">'+esc(it.source_text||"")+'</span>'
        +(it.in_use?' <span class="tag busy">مستخدم دلوقتي</span>':'')
        +'<br><span class="kx">'+esc(it.path)+'</span>'
        +'<br><span class="kx">آخر استخدام: '+esc(it.when||"")+'</span></span>'
        +'<span class="sz">'+esc(it.size_text||"")+'</span></label>').join("")
      +'<div class="tot">اكتب السطر ده عشان الحذف يتم: <b dir="auto">'+esc(r.confirm_line)+'</b></div>'
      +'<input type="text" id="clean-confirm" placeholder="اكتب السطر هنا">'
      +'<div class="field clean-go"><button class="btn danger small" id="clean-go" disabled>احذف المحدد</button></div>'
      +(result?'<div class="kx" id="clean-res">'+esc(result)+'</div>':'<div class="kx" id="clean-res"></div>')
      +'</div>';
    const go=$("#clean-go"), cinput=$("#clean-confirm");
    const sync=()=>{ if(go) go.disabled=((cinput&&cinput.value||"").trim()!==String(r.confirm_line||"").trim()); };
    if(cinput)cinput.oninput=sync;
    sync();
    go.onclick=async()=>{
      if(go.disabled)return;
      const paths=[...panel.querySelectorAll("input[data-p]:checked")].map(x=>x.dataset.p);
      const res=$("#clean-res");
      if(!paths.length){res.textContent="اختار موديل واحد على الأقل.";return;}
      go.disabled=true;
      try{
        const out=await post("/api/models/cleanup",{paths:paths,confirm:(cinput&&cinput.value||"")});
        // بعد الحذف: القايمة بتتعاد من السيرفر، واللي اتمسح ما يفضلش معروض.
        let again=null;
        try{ again=await api("/api/models/cleanup/scan"); }catch(e){ again=null; }
        if(again&&again.ok)cleanRender(panel,again,(out&&out.reply)||"خلص");
        else{res.textContent=(out&&out.reply)||"خلص";go.disabled=false;}
      }catch(e){res.textContent=e.message;go.disabled=false;}
    };
  };
  if(cleanBtn)cleanBtn.onclick=async()=>{
    const panel=$("#clean-panel");
    cleanBtn.disabled=true;
    panel.innerHTML='<div class="clean"><div class="crow">بندوّر على الموديلات…</div></div>';
    try{
      const r=await api("/api/models/cleanup/scan");
      if(!r||!r.ok)throw new Error((r&&r.error)||"مش قادر أقرأ الموديلات");
      cleanRender(panel,r,"");
    }catch(e){panel.innerHTML='<div class="clean"><div class="crow">'+esc(e.message)+'</div></div>';}
    cleanBtn.disabled=false;
  };
  const ggRetry=$("#gguf-retry");
  if(ggRetry)ggRetry.onclick=()=>{ggRetry.disabled=true;loadModelsSettings(box);};
  const ggBtn=$("#gguf-get");
  if(ggBtn)ggBtn.onclick=async()=>{
    ggBtn.disabled=true;
    try{ await post("/api/engine/model/download",{}); }catch(e){ toast(e.message); ggBtn.disabled=false; return; }
    const line=$("#gguf-line");
    const tick=async()=>{
      let r; try{ r=await api("/api/engine/model/progress"); }catch(e){ return; }
      const p=(r&&r.progress)||{};
      if(line)line.textContent=p.text||"";
      if(p.state==="downloading"){ setTimeout(tick,1000); }
      else if(p.state==="done"){ if(line)line.textContent=p.text||"خلص"; await loadModelsSettings(box); }
      else if(ggBtn){ ggBtn.disabled=false; }
    };
    setTimeout(tick,800);
  };
  const dl=$("#dl-default");
  if(dl)dl.onclick=async()=>{
    dl.disabled=true;
    try{ const r=await post("/api/settings/models/pull",{model:(dflt.name||"")});
      toast(r.message||"بدأ التنزيل"); }catch(e){toast(e.message);}
    setTimeout(()=>loadModelsSettings(box),3000);
  };
  el.querySelectorAll("[data-probe]").forEach(b=>b.onclick=async()=>{
    b.disabled=true; toast("بنفحص الموديل… سؤال عادي وسؤال بأداة");
    try{ const r=await post("/api/settings/models/probe",{model:b.dataset.probe});
      toast((r.probe&&r.probe.verdict)||"خلص الفحص"); await loadModelsSettings(box); }
    catch(e){toast(e.message);b.disabled=false;}
  });
  el.querySelectorAll("[data-pull]").forEach(b=>b.onclick=async()=>{
    try{const r=await post("/api/settings/models/pull",{model:b.dataset.pull});
      toast(r.message||"بدأ التنزيل");}catch(err){toast(err.message);}
    setTimeout(()=>loadModelsSettings(box),4000);});
  const packGo=el.querySelector("#pack-go"), packScan=el.querySelector("#pack-scan");
  if(packGo) packGo.onclick=async()=>{
    const path=((el.querySelector("#pack-path")||{}).value||"").trim();
    packGo.disabled=true; toast("بنركّب الحزمة…");
    try{ const r=await post("/api/settings/engine-pack",{path});
      toast(r.message||"تم"); }catch(e){ toast(e.message); }
    packGo.disabled=false; setTimeout(()=>renderSettings(),700);
  };
  if(packScan) packScan.onclick=async()=>{
    packScan.disabled=true;
    try{ const r=await post("/api/settings/engine-pack",{});
      toast(r.message||"تم"); }catch(e){ toast(e.message); }
    packScan.disabled=false; setTimeout(()=>renderSettings(),700);
  };
  const getBtn=el.querySelector("#engine-get");
  if(getBtn)getBtn.onclick=async()=>{
    try{const r=await post("/api/settings/engine",{});
      toast(r.message||"بدأ تنزيل المحرك في الخلفية");}catch(err){toast(err.message);}
    setTimeout(()=>loadModelsSettings(box),1500);};
  el.querySelectorAll("[data-primary]").forEach(b=>b.onclick=async()=>{
    try{const r=await post("/api/settings/models/primary",{model:b.dataset.primary});
      toast(r.message||"اتبدّل الموديل");}catch(err){toast(err.message);}
    renderSettings();});
  loadModelsFolder(el, d);
  loadUpdateRow(el);
}

/* مكان واحد بيقول اللي ناقص، وبزرار واحد يصلّحه — بيدخل ويطلع بفيد، مش بيلمع */
const healthCards={};
function healthCard(key){
  let card=healthCards[key];
  if(card && document.body.contains(card)) return card;
  card=document.createElement("div");
  card.className="notice enter";
  card.dataset.key=key;
  requestAnimationFrame(()=>card.classList.remove("enter"));
  healthCards[key]=card;
  return card;
}
async function checkHealth(){
  const host=document.getElementById("health-box"); if(!host) return;
  // a quiet line inside the existing cards while we ask; nothing disappears
  Object.values(healthCards).forEach(c=>{
    if(document.body.contains(c) && !c.querySelector(".prog")){
      const p=document.createElement("span"); p.className="prog";
      p.innerHTML="<i></i>"; c.appendChild(p);
    }
  });
  let d;
  try{ d=await api("/api/selfheal"); }
  catch(e){ Object.values(healthCards).forEach(c=>{const p=c.querySelector(".prog"); if(p)p.remove();}); return; }
  const bad=((d&&d.items)||[]).filter(i=>!i.ok);
  const seen={};
  bad.forEach((i,idx)=>{
    seen[i.key]=true;
    const card=healthCard(i.key);
    const text='<b>'+esc(i.title_ar)+'</b> '+esc(i.detail_ar||"");
    const want=text+(i.fix?' <button class="btn small" data-fix="'+esc(i.key)+'">'
      +esc(i.fix_label_ar||"أصلح")+'</button>':"");
    const current=card.querySelector(".body");
    if(!current){
      card.innerHTML='<span class="body">'+want+'</span>';
      const b=card.querySelector("[data-fix]");
      if(b) b.onclick=async()=>{
        b.disabled=true; toast("بنصلّح…");
        try{ const r=await post("/api/selfheal/fix",{key:i.key}); toast(r.message||"تم"); }
        catch(e){ toast(e.message); }
        checkHealth();
      };
      host.appendChild(card);
    } else if(current.innerHTML!==want){
      // only the words change; the element itself stays put
      current.innerHTML=want;
      const b=card.querySelector("[data-fix]");
      if(b) b.onclick=async()=>{
        b.disabled=true; toast("بنصلّح…");
        try{ const r=await post("/api/selfheal/fix",{key:i.key}); toast(r.message||"تم"); }
        catch(e){ toast(e.message); }
        checkHealth();
      };
    }
    const p=card.querySelector(".prog"); if(p) p.remove();
    card.style.order=String(idx);
  });
  Object.keys(healthCards).forEach(key=>{
    const card=healthCards[key];
    if(seen[key] || !document.body.contains(card)) return;
    const p=card.querySelector(".prog"); if(p) p.remove();
    card.classList.add("leave");
    setTimeout(()=>{ if(card.parentNode) card.parentNode.removeChild(card); delete healthCards[key]; }, 300);
  });
}

/* أول ما يفتح: لو مفيش موديل على الجهاز، بنقولها بدل ما نسكت */
async function checkModelNotice(host){
  let d;
  try{ d = await api("/api/settings/models"); }catch(e){ return; }
  if(!d || !d.needs_model) return;
  const box=document.createElement("div"); box.className="notice";
  box.innerHTML='<b>مفيش موديل محلي على الجهاز.</b> الشات المحلي مش هيشتغل لحد ما ينزل موديل — '
    +'تقدر تحدد مكان موديل عندك، أو تنزّله من الإعدادات. '
    +'<button class="btn small" id="go-models">مكان الموديلات</button>';
  host.appendChild(box);
  const go=box.querySelector("#go-models");
  if(go) go.onclick=()=>renderSettings();
}

/* مكان الموديلات: بنقول الحقيقة، وبنخلي المكان قابل للتغيير */
async function loadModelsFolder(el, d){
  const inv = (d && d.inventory) || {blob_files:0, bytes:0, models:[]};
  const here = (d && d.models_dir) || "";
  const state = inv.blob_files
    ? ('فيه ' + inv.blob_files + ' ملف موديل — ' + (inv.bytes/1073741824).toFixed(1)
       + ' جيجا' + (inv.models.length ? ' — ' + esc(inv.models.join('، ')) : ''))
    : 'مفيش أي ملف موديل في المجلد ده.';
  const row=document.createElement("div"); row.className="set-row";
  /* المسار الخام ممنوع في وش المستخدم (قرار أمرو): بنقول مكانه بالكلام،
     والمسار الحقيقي في شاشة العمليات بس. الخانة بقت اختيارية للمستخدم
     اللي عايز يحدد مجلد بنفسه — مش لعرض مسار. */
  row.innerHTML='<div class="tx"><b>مجلد الموديلات</b>'
    +'<span>'+state+'</span>'
    +(d&&d.inside_app?'<span class="hint">المكان: جوّه مجلد البرنامج.</span>'
      :'<span class="hint">المكان: بره مجلد البرنامج.</span>')+'</div>'
    +'<div class="field">'
    +'<input type="text" id="models-path" dir="ltr" placeholder="اكتب مسار مجلد لو حابب تحدده بنفسك" value="">'
    +'<button class="btn small" id="models-use">استخدم المجلد ده</button>'
    +'<button class="btn small" id="models-app">انقلها جوّه البرنامج</button>'
    +'<button class="btn ghost small" id="models-scan">دوّر على موديل على الجهاز</button>'
    +'</div><div id="models-scan-out" class="hint"></div>';
  el.appendChild(row);
  const out = row.querySelector("#models-scan-out");
  const refresh = () => { setTimeout(()=>renderSettings(), 800); };
  const use = row.querySelector("#models-use");
  if(use) use.onclick = async () => {
    const path = (row.querySelector("#models-path")||{}).value||"";
    if(!path){ toast("اكتب مسار المجلد في الخانة الأول، أو استخدم «انقلها جوّه البرنامج»"); return; }
    use.disabled = true;
    try{ const r = await post("/api/settings/models-dir", {path});
      toast(r.message || "اتغيّر المكان"); }catch(e){ toast(e.message); }
    use.disabled = false; refresh();
  };
  const app = row.querySelector("#models-app");
  if(app) app.onclick = async () => {
    app.disabled = true; toast("بننقل الموديلات جوّه البرنامج…");
    try{ const r = await post("/api/settings/models/move-into-app", {});
      toast(r.message || "اتنقلت"); }catch(e){ toast(e.message); }
    app.disabled = false; refresh();
  };
  const scanBtn = row.querySelector("#models-scan");
  if(scanBtn) scanBtn.onclick = async () => {
    scanBtn.disabled = true; out.textContent = "بندوّر…";
    let r;
    try{ r = await post("/api/settings/models/scan", {}); }
    catch(e){ out.textContent = e.message; scanBtn.disabled=false; return; }
    scanBtn.disabled = false;
    if(!r.found || !r.found.length){
      out.textContent = "مفيش موديل في أي مكان من الأماكن المعتادة على الجهاز.";
      return;
    }
    out.innerHTML = r.found.map(h => '<div class="set-row"><div class="tx">'
      + '<span dir="ltr">'+esc(h.path)+'</span><span>'+h.blob_files+' ملف — '
      + (h.bytes/1073741824).toFixed(1) + ' جيجا'
      + (h.models && h.models.length ? ' — ' + esc(h.models.join('، ')) : '')
      + '</span></div><div class="field"><button class="btn small" data-use="'
      + esc(h.path) + '">استخدمه</button></div></div>').join("");
    out.querySelectorAll("[data-use]").forEach(b => b.onclick = async () => {
      b.disabled = true;
      try{ const r2 = await post("/api/settings/models-dir", {path: b.dataset.use});
        toast(r2.message || "اتغيّر المكان"); }catch(e){ toast(e.message); }
      refresh();
    });
  };
}

/* التحديث من المستودع: فحص، وبعدين تركيب مكانه من غير تثبيت جديد */
async function loadUpdateRow(el){
  let d;
  try{d=await api("/api/update");}catch(e){return;}
  const row=document.createElement("div"); row.className="set-row";
  const cfgTxt=d.configured?("المستودع: "+esc(d.feed||""))
    :"مفيش مستودع تحديث متظبّط في config.toml — التحديث مقفول لحد ما يتحدد.";
  row.innerHTML='<div class="tx"><b>تحديث البرنامج</b><span>النسخة الحالية '
    +esc(d.current||"")+'</span><span>'+cfgTxt+'</span>'
    +'<span id="upd-msg"></span></div><div class="field">'
    +(d.configured?'<button class="btn small" id="upd-check">افحص</button>':"")
    +(d.staged&&d.staged.length?'<span class="hint">مستني تركيب: '
      +esc(d.staged.join("، "))+'</span>':"")+'</div>';
  el.appendChild(row);
  const chk=row.querySelector("#upd-check");
  if(chk)chk.onclick=async()=>{
    const msg=row.querySelector("#upd-msg"); msg.textContent="بنفحص…";
    let r;
    try{r=await post("/api/update",{action:"check"});}catch(e){msg.textContent=e.message;return;}
    msg.textContent=r.message||"";
    if(!r.update_available)return;
    const go=document.createElement("button"); go.className="btn primary small";
    go.textContent="نزّل وحدّث لـ"+r.latest;
    go.onclick=async()=>{
      go.disabled=true; msg.textContent="بننزّل التحديث ونتأكد منه…";
      try{const a=await post("/api/update",{action:"apply"});
        msg.textContent=a.message||"التحديث جاهز";}catch(e){msg.textContent=e.message;go.disabled=false;}
    };
    row.querySelector(".field").appendChild(go);
  };
}

/* «اختبر السرعة»: llama-bench جوّه الحزمة، على الموديل اللي البرنامج نزّله.
   النتيجة بتتحفظ وبتُستخدم في اختيار عدد الطبقات على الكارت بعدها. */
async function loadBenchSettings(box){
  const el=box.querySelector("#bench-box"); if(!el)return;
  let d;
  try{ d=await api("/api/engine/bench"); }
  catch(e){
    el.innerHTML='<div class="set-row"><div class="tx"><span>'+esc(e.message)+"</span></div></div>";
    return;
  }
  const st=d.state||{}, saved=d.saved||null, rows=(saved&&saved.results)||[];
  const running=st.state==="running";
  const gpuLine=saved
    ? (saved.gpu?("كارت: "+esc(saved.gpu)):"مفيش كارت — كله على المعالج")
    : "";
  let html='<div class="set-row"><div class="tx"><b>اختبر السرعة على جهازك</b>'
    +"<span>"+(saved
        ? ("آخر قياس: "+esc(saved.at||"")+(gpuLine?" · "+gpuLine:""))
        : "لسه مفيش قياس. الزرار بيشغّل llama-bench على الموديل اللي نزّلته.")
    +"</span></div>"
    +'<div class="field"><button class="btn primary small" id="bench-go"'
    +(running?" disabled":"")+">"+(running?"بيقيس…":"اختبر السرعة")+"</button></div></div>";
  if(rows.length){
    html+='<div class="set-row"><div class="tx"><table class="bench-t"><thead><tr>'
      +"<th>الإعداد</th><th>توليد ت/ث</th><th>قراءة ت/ث</th><th>الطبقات على الكارت</th>"
      +"</tr></thead><tbody>"
      +rows.map(r=>"<tr><td>"+esc(r.label||r.key)+"</td><td>"+(r.tg||"—")
        +"</td><td>"+(r.pp||"—")+"</td><td>"
        +(r.ngl===null||r.ngl===undefined?"—":r.ngl)+"</td></tr>").join("")
      +"</tbody></table></div></div>";
    if(saved.best)
      html+='<div class="set-row"><div class="tx"><b>التوصية</b><span>'
        +esc(saved.best.label||"")+" — "+saved.best.tg+" توكن/ث. "
        +(saved.best.note?esc(saved.best.note):"")+"</span></div></div>";
  }
  if(st.state==="error")
    html+='<div class="set-row"><div class="tx"><span class="warn-line">'
      +esc(st.error||"")+"</span></div></div>";
  el.innerHTML=html;
  const go=el.querySelector("#bench-go");
  if(go)go.onclick=async()=>{
    go.disabled=true; go.textContent="بيقيس…";
    try{ await post("/api/engine/bench",{}); toast("القياس بدأ — هيتحدّث لوحده"); }
    catch(e){ toast(e.message); }
    setTimeout(()=>loadBenchSettings(box), 3000);
  };
  if(running) setTimeout(()=>loadBenchSettings(box), 4000);
}

/* LAN phone access (v1.0.6): toggle + exact URL + pairing code, one place */
async function loadLanSettings(box){
  const lan=box.querySelector("#lan-box");
  if(!lan)return;
  let d;
  try{d=await api("/api/settings/lan");}
  catch(e){
    lan.innerHTML='<div class="set-row"><div class="tx"><b>السماح للموبايل '
      +"على الشبكة المحلية</b><span>الإعداد ده للمالك بس — اقترن كمالك "
      +"من الكمبيوتر الأول.</span></div></div>";
    return;
  }
  const url=d.lan_url||"";
  lan.innerHTML=
    '<div class="set-row"><div class="tx"><b>السماح للموبايل على الشبكة '
    +"المحلية</b><span>"
    +(d.active?"مفتوح دلوقتي على شبكة البيت — الموبايل يقدر يوصل."
      :d.enabled?"محفوظ ومفعّل، بس محتاج إعادة تشغيل الوكيل عشان يشتغل."
      :"مقفول — الوكيل شغال على الكمبيوتر ده بس والموبايل مش هيوصل.")
    +'</span></div><label class="switch"><input type="checkbox" id="lan-sw"'
    +(d.enabled?" checked":"")+'><i></i></label></div>'
    +'<div class="set-row"><div class="tx"><b>تحذير أمان</b><span>'
    +"التفعيل بيفتح HTTP غير مشفر على شبكة البيت (insecure_lan): أي جهاز "
    +"على نفس الشبكة يقدر يحاول يوصل، والاقتران هو الحماية. الأأمن "
    +"Tailscale أو TLS. ما تفتحش المنفذ على الإنترنت مباشرة أبداً.</span>"
    +"</div></div>"
    +(url?'<div class="set-row"><div class="tx"><b>العنوان اللي تكتبه في '
      +'الموبايل</b><span class="mono" dir="ltr">'+esc(url)+"</span></div>"
      +'<button class="btn small" id="lan-copy">انسخ العنوان</button></div>'
      :'<div class="set-row"><div class="tx"><span>مش قادر أحدد عنوان '
      +"الشبكة المحلية تلقائياً — اتأكد إن الكمبيوتر واصل بـWi-Fi البيت."
      +"</span></div></div>")
    +'<div class="set-row"><div class="tx"><b>الوصول من أي مكان — Tailscale</b><span>'
    +(d.tailscale_url?('عنوان Tailscale بتاع الكمبيوتر ده: <span class="mono" dir="ltr">'
        +esc(d.tailscale_url)+"</span> — اكتبه في تطبيق الموبايل مع كود الاقتران "
        +"وهيوصل من أي شبكة، من غير فتح منفذ على الإنترنت.")
      :"Tailscale لسه مش شغال على الكمبيوتر ده. الخطوات: ١) ثبّت Tailscale على "
        +"الكمبيوتر والموبايل ٢) سجّل دخول بنفس الإيميل على الجهازين ٣) فعّل مفتاح "
        +"الشبكة المحلية فوق وأعد تشغيل الوكيل ٤) ارجع هنا هتلاقي العنوان جاهزاً للنسخ.")
    +'</span></div>'
    +(d.tailscale_url?'<button class="btn small" id="ts-copy">انسخ عنوان Tailscale</button>':"")
    +"</div>"
    +'<div class="set-row"><div class="tx"><b>كود اقتران الموبايل</b>'
    +'<span id="lan-code">اعمل كود جديد واكتبه في التطبيق (صالح ١٠ دقايق)'
    +'</span></div><button class="btn primary small" id="lan-pair">'
    +"اعمل كود جديد</button></div>"
    +(d.restart_required?'<div class="set-row"><div class="tx"><b>محتاج '
      +"إعادة تشغيل</b><span>اقفل نافذة الوكيل السودا وشغّل "
      +"Start-Agent.bat من جديد، ولو ويندوز سأل عن الفايروول اضغط Allow."
      +"</span></div></div>":"");
  lan.querySelector("#lan-sw").onchange=async e=>{
    const on=e.target.checked;
    if(on&&!confirm("تفعيل الشبكة المحلية بيفتح HTTP غير مشفر على شبكة "
        +"البيت. أي جهاز على نفس الشبكة يقدر يحاول يوصل للوكيل، "
        +"والاقتران هو الحماية. متأكد؟")){
      e.target.checked=false;return;
    }
    try{
      const r=await post("/api/settings/lan",{enabled:on,confirm:on});
      toast(r.message||"اتحفظ الإعداد");
    }catch(err){toast(err.message);}
    renderSettings();
  };
  const tscopy=lan.querySelector("#ts-copy");
  if(tscopy)tscopy.onclick=async()=>{
    try{await navigator.clipboard.writeText(d.tailscale_url);toast("اتنسخ عنوان Tailscale");}
    catch(e){toast(d.tailscale_url);}
  };
  const copy=lan.querySelector("#lan-copy");
  if(copy)copy.onclick=async()=>{
    try{await navigator.clipboard.writeText(url);toast("اتنسخ العنوان");}
    catch(e){toast(url);}
  };
  lan.querySelector("#lan-pair").onclick=async()=>{
    try{
      const r=await post("/api/settings/pairing-code",{});
      lan.querySelector("#lan-code").innerHTML=
        'الكود: <b class="mono" dir="ltr">'+esc(r.code)+"</b> — صالح ١٠ دقايق"
        +(r.warning?"<br>"+esc(r.warning):"");
    }catch(err){toast(err.message);}
  };
}

/* ---------- pairing / connection ---------- */
async function pair(code){
  if(!code){toast("اكتب كود الاقتران الأول");return;}
  try{
    const r=await fetch("/api/pair",{method:"POST",credentials:"same-origin",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify({code,web:true,name:navigator.userAgent.slice(0,40)})});
    const d=await r.json().catch(()=>({}));
    if(!r.ok||!d.ok)throw new Error(d.error||"كود اقتران غلط أو منتهي");
    AUTH={authenticated:true,role:d.role||"trusted"};
    $("#pair-overlay").classList.remove("on");
    toast("اتقترن الجهاز بالوكيل");
    checkConn();refreshBadge();renderSettings();
  }catch(e){toast(e.message);}
}
$("#pair-go").onclick=()=>pair($("#pair-code").value.trim());
$("#pair-code").addEventListener("keydown",e=>{
  if(e.key==="Enter")pair(e.target.value.trim());});
async function checkConn(){
  const dot=$("#conn-dot"),txt=$("#conn-text");
  if(DEMO){dot.classList.remove("off");txt.textContent="متصل · محلي";
    $("#pair-state").textContent="الجهاز مقترن";return;}
  try{
    const d=await api("/api/status");
    AUTH={authenticated:true,role:d.role||AUTH.role};
    dot.classList.remove("off");
    txt.textContent="متصل"+(d.provider?" · "+d.provider:"");
    $("#pair-state").textContent="الجهاز مقترن";
  }catch(e){
    dot.classList.add("off");txt.textContent="مش متصل";
  }
}

/* notifications polling */
setInterval(async()=>{
  if(DEMO||!prefs.notify||document.hidden)return;
  try{
    const d=await api("/api/notifications");
    const items=d.notifications||[];
    items.forEach(n=>{botText(n.text);remember("bot",n.text);});
    if(items.length){
      toast("وصل تنبيه جديد");
      await post("/api/notifications/ack",{ids:items.map(n=>n.id)});
    }
  }catch(e){}
},30000);
setInterval(refreshBadge,45000);

/* ---------- demo seed (?demo=1 — preview/screenshots only) ---------- */
const DEMO_APPROVALS=[
  {id:7,tool:"send_email",created_at:Date.now()/1000-420,
   args:{to:"engineer@example.com",subject:"مخططات الدور الأرضي",
         body:"مرفق أحدث نسخة من المخططات للمراجعة."}},
  {id:8,tool:"delete_file",created_at:Date.now()/1000-1500,
   args:{path:"workspace/old-draft.dwg"}},
];
const DEMO_STATUS={
  st:{provider:"ollama",devices:2,
      providers:{ollama:{state:"healthy",consecutive_failures:0},
                 cloud:{state:"unknown",consecutive_failures:0}},
      capabilities:{browser:"package_installed_browser_unverified",
        email:"credentials_present",calendar:"local_sqlite",
        whatsapp:"bridge_ready",voice:"local",vision:"ollama"}},
  health:{version:VERSION},
  jobs:{jobs:[{name:"ملخص الصباح",cron:"0 8 * * *",enabled:1},
              {name:"نسخة احتياطية أسبوعية",cron:"0 2 * * 5",enabled:1}]},
  tools:{tools:Object.fromEntries(Array.from({length:34},(_,i)=>["tool_"+i,{}]))},
};
const DEMO_DOCTOR={python:"3.12",os:"Windows 11",db_memory:"ok",
  db_actions:"ok",db_calendar:"ok",db_auth:"ok",disk_free_gb:182.4};
async function demoReply(){
  await new Promise(r=>setTimeout(r,600));
  return{reply:"تمام، دي نسخة معاينة للواجهة."};
}
function seedDemo(){
  addUser("احسب لي كميات الخرسانة والحديد لبلاطة ١٢٠ متر مربع سمك ٢٠ سم");
  const b=botText("حسبتها لك على أساس بلاطة مصمتة سمك ٢٠ سم وتسليح تقريبي "
    +"١٠٠ كجم حديد للمتر المكعب:\n\n"
    +"| البند | الكمية | الوحدة |\n|---|---|---|\n"
    +"| خرسانة | ٢٤٫٠ | م³ |\n| حديد تسليح | ٢٤٠٠ | كجم |\n"
    +"| شدات خشبية | ١٢٠ | م² |\n\n"
    +"دي كميات استرشادية — لو عايزها دقيقة ابعت لي المخطط الإنشائي "
    +"وأطلعها من التسليح الفعلي.");
  renderTrace(b,[{tool:"calculator",result:"120 × 0.20 = 24.0 m³"},
                 {tool:"memory_search",result:"لقى أسعار آخر مشروع"}]);
  addUser("ابعت الملخص للمهندس على الإيميل");
  const b2=botText("جهزت الإيميل، بس الإرسال خطوة حساسة — "
    +"راجعها ووافق عشان أبعت:");
  approvalCard(b2,DEMO_APPROVALS[0]);
}

/* ---------- boot ---------- */
if("serviceWorker" in navigator&&!DEMO)
  navigator.serviceWorker.register("/sw.js").catch(()=>{});
if(DEMO)seedDemo();
else if(history.length){
  history.forEach(h=>h.role==="me"?addUser(h.text):botText(h.text));
}else welcome();
const startScreen=(location.hash||"").replace("#","")
  ||params.get("screen")||"chat";
show(["chat","approvals","status","settings"].includes(startScreen)
  ?startScreen:"chat");
checkConn();refreshBadge();
if(!DEMO)input.focus();
</script>
</body>
</html>"""


MANIFEST = json.dumps({
    "name": "وكيل عمرو", "short_name": "الوكيل", "dir": "rtl", "lang": "ar",
    "start_url": "/", "display": "standalone", "background_color": "#0b0f1a",
    "theme_color": "#0b0f1a",
    "icons": [{"src": "/icon.png", "sizes": "192x192", "type": "image/png",
               "purpose": "any"}]}, ensure_ascii=False)

SERVICE_WORKER = """
self.addEventListener('install',e=>{e.waitUntil(caches.open('agent-v__VERSION__')
 .then(c=>c.addAll(['/','/manifest.webmanifest','/icon.png'])))});
self.addEventListener('fetch',e=>{const u=new URL(e.request.url);
 if(u.pathname.startsWith('/api/'))return;  // API always live
 e.respondWith(fetch(e.request).catch(()=>caches.match(e.request)))});
self.addEventListener('push',e=>{const d=e.data?e.data.json():{};
 e.waitUntil(self.registration.showNotification(d.title||'وكيل عمرو',
 {body:d.body||'',icon:'/icon.png',dir:'rtl',lang:'ar'}))});
"""

ICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">
<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
<stop offset="0" stop-color="#a78bfa"/><stop offset="1" stop-color="#22d3ee"/>
</linearGradient></defs>
<rect width="512" height="512" rx="110" fill="#0b0f1a"/>
<path d="M150 256c0-52 40-84 76-84 62 0 124 168 186 168-62 0-124-168-186-168-36 0-76 32-76 84zm212 0c0 52-40 84-76 84"
 fill="none" stroke="url(#g)" stroke-width="34" stroke-linecap="round"/>
</svg>"""



def cleanup_remove(cfg, agent, data: dict) -> tuple[int, dict]:
    """حذف موديلات من شاشة التنضيف — أعلى خطر في الشجرة دي.

    القايمة بتتعاد من السيرفر، مش بنثق في اللي جاي من الواجهة، والموافقة سطر
    مكتوب بالحرف. كل حذف بيتسجل في سجل الأفعال كمان.
    """
    from . import model_cleanup
    from .model_store import models_dir as _mdir

    # الموافقة الأول: رسالة «اكتب السطر» أهم من أي حاجة تانية.
    if str(data.get("confirm") or "").strip() != model_cleanup.CONFIRM_LINE:
        return 400, {"ok": False,
                     "error": "الحذف محتاج موافقة صريحة: اكتب السطر المطلوب بالحرف.",
                     "confirm_line": model_cleanup.CONFIRM_LINE}
    want = {str(x) for x in (data.get("paths") or [])}
    scan = cleanup_scan(cfg, agent)
    allowed = [i for i in scan["items"] if i["path"] in want]
    if not allowed:
        return 400, {"ok": False, "error": "مفيش موديلات متحددة من القايمة."}
    try:
        out = model_cleanup.remove(allowed, scan["items"],
                                   confirm=str(data.get("confirm") or ""),
                                   models_dir=_mdir(cfg),
                                   in_use=active_model_paths(cfg, agent) or set(),
                                   in_use_known=scan.get("in_use_known", True),
                                   roots=[Path(p) for p in (scan.get("roots") or [])])
    except model_cleanup.CleanupError as exc:
        return 400, {"ok": False, "error": str(exc),
                     "confirm_line": model_cleanup.CONFIRM_LINE}
    journal_errors: list[str] = []
    for row in out["removed"]:
        try:
            agent.actions.record_event(
                "delete_file", {"path": row["path"]}, "succeeded",
                result=(f"اتحذف موديل ({row['size']} بايت) → {row['moved_to']}"),
                evidence="حذف بموافقة مكتوبة من شاشة التنضيف")
        except Exception as exc:               # noqa: BLE001
            # الحذف حصل. لو سجل الأفعال وقع، ده بيتبلّغ مش بيتبلع.
            journal_errors.append(f"{row['path']}: {type(exc).__name__}: {exc}"[:200])
    if journal_errors:
        out["journal_errors"] = journal_errors
        out["reply"] = (str(out.get("reply") or "")
                        + f" (تنبيه: {len(journal_errors)} حذف مش مسجّل في سجل الأفعال.)")
    return 200, {"ok": True, **out}


def active_model_paths(cfg, agent=None) -> set[str] | None:
    """الموديل اللي المحرك شغال بيه فعلًا — ما يتلمسش.

    المصدر مش تخمين: `engine_local` بيحمّل الموديل المحدد لو موجود، وإلا
    **أول ملف .gguf بالترتيب** في مجلد المحرك (`model_path`). بنسأل المحرك
    نفسه لو شغال، وبنمشي بنفس القاعدة لو مش شغال.
    """
    from . import gguf_fetch
    from .model_store import models_dir as _mdir

    out: set[str] = set()
    unknown = False
    try:
        mdir = Path(_mdir(cfg))
    except Exception:                          # noqa: BLE001
        return None

    # ١) المحرك نفسه لو شغال: هو اللي يعرف الموديل الحقيقي
    try:
        engine = getattr(agent, "engine", None) if agent is not None else None
        if engine is not None:
            name = str((engine.status() or {}).get("model") or "")
            if name:
                path = mdir / name
                if path.is_file():
                    out.add(str(path))
    except Exception:                          # noqa: BLE001
        # المحرك شغال ومش راضي يقول موديله: مفيش إجابة، مش إجابة فاضية.
        unknown = True

    # ٢) الموديل المختار صريح في الإعدادات
    override = str(getattr(cfg, "gguf_model", "") or "").strip()
    if override and override in gguf_fetch.MODELS:
        try:
            path = gguf_fetch.target_path(mdir, override)
            if path.is_file():
                out.add(str(path))
        except Exception:                      # noqa: BLE001
            unknown = True

    # ٣) نفس قاعدة المحرك: أول ملف gguf بالترتيب هو اللي هيتحمّل
    try:
        models = sorted(mdir.glob("*.gguf")) if mdir.exists() else []
        if models:
            out.add(str(models[0]))
    except Exception:                          # noqa: BLE001
        unknown = True
    # None معناها «مش عارف» — والتنظيف بيمتنع، مش يفرض إن مفيش موديل شغال.
    return None if unknown else out


def cleanup_scan(cfg, agent=None) -> dict:
    """كشف الموديلات القديمة على كل الأقراص — عرض بس، مفيش حذف هنا."""
    from . import model_cleanup
    from .model_store import models_dir as _mdir

    extra = [str(x) for x in (getattr(cfg, "cleanup_dirs", []) or [])]
    roots = model_cleanup.default_roots(_mdir(cfg), extra=extra)
    skipped: list = []
    items = model_cleanup.discover(roots, notes=skipped)
    used = active_model_paths(cfg, agent)
    out = model_cleanup.preview(items, in_use=used or set(),
                                in_use_known=used is not None)
    out["roots"] = [str(r) for r in roots]
    # اللي الفحص ما قدرش يقراه بيتقال، مش بيختفي: مجلد بلا صلاحية ممكن يكون
    # فيه جيجابايتات، والشاشة كانت بتقول «مفيش» وهي مش عارفة.
    out["unreadable"] = skipped[:20]
    out["unreadable_count"] = len(skipped)
    if skipped:
        out["blocked_note"] = (
            (out.get("blocked_note") or "") +
            f" · {len(skipped)} مكان ما اتقراش في الفحص — "
            "ممكن يكون فيه موديلات مش ظاهرة تحت.").strip(" ·")
    return out


def gguf_payload(cfg) -> dict:
    """حالة موديل المحرك المدمج — ولو حصل خطأ، بنقوله بدل ما نخفيه.

    العيب اللي اتصلح ٢٣ ديسمبر: الاستثناء كان بيتبلع، والشاشة كانت بتخفي زرار
    التنزيل لما ``error`` تبقى موجودة — فأمرو يشوف «ما بينزلش موديلات» ومفيش
    أي سبب. دلوقتي كل خطأ بيوصف نفسه بالعربي، والشاشة بتعرضه مع زرار إعادة.
    """
    try:
        from . import gguf_fetch, model_jobs
        from .model_store import models_dir as _mdir

        mdir = _mdir(cfg)
        ram = gguf_fetch.physical_ram_gb()
        chosen = gguf_fetch.choose_key(
            ram, override=str(getattr(cfg, "gguf_model", "") or "") or None)
        plan = None
        try:
            from .placement import plan_for_model

            mf = gguf_fetch.target_path(mdir, chosen)
            if mf.is_file():
                plan = plan_for_model(mf, mdir).as_dict()
        except Exception:                      # التوزيع مش حرج للعرض
            plan = None
        return {
            "placement": plan,
            "default": chosen,
            "ram_gb": ram,
            "reason": gguf_fetch.choose_reason(ram, chosen),
            "installed": gguf_fetch.installed(mdir, chosen),
            "models": [{"key": k, "label": v.label,
                        "installed": gguf_fetch.installed(mdir, k),
                        "approx_bytes": v.approx_bytes}
                       for k, v in gguf_fetch.MODELS.items()],
            "progress": model_jobs.load_saved(mdir),
            "models_dir": str(mdir),
            # بعد التنضيف ممكن ميفضلش موديل خالص: الشاشة تقول كده بدل ما تفشل.
            # «مفيش موديل» لما المجلد مفيهوش أي ملف gguf — مش لما البصمة مختلفة.
            "empty_note": ("" if list(Path(mdir).glob("*.gguf"))
                           else "مفيش موديل — نزّل واحد"),
        }
    except Exception as exc:                   # noqa: BLE001 — بتتحول لرسالة
        return {"error": f"{type(exc).__name__}: {exc}",
                "error_text": "مش قادر أقرأ الموديلات: "
                              f"{type(exc).__name__}: {exc}"}


def _is_loopback(value: str) -> bool:
    value = (value or "").strip().lower().strip("[]")
    if value in _LOOPBACK_HOSTS:
        return True
    try:
        return ipaddress.ip_address(value).is_loopback
    except ValueError:
        return False


def _host_name(header: str | None) -> str:
    """Hostname part of a Host/Origin authority, without port/brackets."""
    host = (header or "").strip().lower()
    if host.startswith("["):
        return host[1:].split("]")[0]
    return host.split(":")[0].rstrip(".")



CONTEXT_MAX_CHARS = 4000



def _history_rows(raw) -> list[dict]:
    """سجل المحادثة الجاي من التطبيق: [{role, content}] — الأدوار المسموحة بس.

    اختياري بالكامل: لو مش موجود أو فاضي، السلوك زي ما هو بالحرف. السقف 40
    رسالة، وكل رسالة 4000 حرف.
    """
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    for row in raw[-40:]:
        if not isinstance(row, dict):
            continue
        role = row.get("role")
        content = row.get("content")
        if role in ("user", "assistant") and isinstance(content, str) and content.strip():
            out.append({"role": role, "content": content[:4000]})
    return out


def _context_text(raw) -> str:
    """سياق المشروع الجاي من التطبيق: سلسلة أو قائمة سطور.

    الاختياري بالكامل: لو مش موجود أو فاضي، بيرجع "" والسلوك زي ما هو بالحرف.
    السقف 4000 حرف، والأحدث الأول (التطبيق بيبعت الأحدث الأول أصلًا، وهنا
    بنقطع من الآخر لو زاد) عشان الذاكرة ما تكلش السياق.
    """
    if raw is None:
        return ""
    if isinstance(raw, (list, tuple)):
        lines = [str(x).strip() for x in raw if str(x).strip()]
    else:
        lines = [ln.strip() for ln in str(raw).splitlines() if ln.strip()]
    text = "\n".join(lines)
    return text[:CONTEXT_MAX_CHARS]


class _RateLimiter:
    """Sliding-window per-IP limiter with bounded memory."""

    def __init__(self, window_seconds: float = 60.0):
        self.window = window_seconds
        self._hits: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str, limit: int) -> bool:
        now = time.monotonic()
        cutoff = now - self.window
        with self._lock:
            if len(self._hits) > 10_000:  # bound memory under IP churn
                self._hits = {k: [t for t in v if t > cutoff]
                              for k, v in self._hits.items()}
                self._hits = {k: v for k, v in self._hits.items() if v}
            hits = [t for t in self._hits.get(key, []) if t > cutoff]
            if len(hits) >= limit:
                self._hits[key] = hits
                return False
            hits.append(now)
            self._hits[key] = hits
            return True


# Endpoint authorization map (minimum role). Anything under /api/ that is
# not listed still requires at least readonly and then 404s if unknown;
# settings/backup prefixes are owner-only even before such endpoints
# exist, so a future route cannot accidentally inherit a weaker gate.
_OWNER_GET = ("/api/devices", "/api/settings", "/api/backup",
               "/api/settings/remote", "/api/update", "/api/selfheal")
_OWNER_POST = ("/api/revoke", "/api/devices/", "/api/settings",
               "/api/backup",
               # تحديث البرنامج من المستودع بيبدّل Wakil.exe — للمالك بس.
               "/api/update",
               # v1.0.16: تطوير النفس بيكتب على التطبيق نفسه — للمالك بس.
               "/api/selfdev")
_TRUSTED_GET = ("/api/notifications", "/api/doctor")  # drain/heavy/sensitive
_PUBLIC_GET = ("/", "/manifest.webmanifest", "/sw.js", "/icon.svg", "/icon.png",
               "/desktop")
_PUBLIC_POST = ("/api/pair", "/api/login", "/api/logout")


def _min_role(method: str, path: str) -> str:
    if method == "GET":
        if any(path == p or path.startswith(p + "/") for p in _OWNER_GET):
            return "owner"
        if path in _TRUSTED_GET:
            return "trusted"
        return "readonly"
    if any(path.startswith(p) for p in _OWNER_POST):
        return "owner"
    return "trusted"  # chat/approve/goal/arena/... all execute or mutate


def _mission_layer(agent: Agent):
    """طبقة المهمة واحدة للتطبيق كله: اتصال واحد بقاعدة المهام، مش اتصال لكل طلب."""
    layer = getattr(agent, "_mission_layer", None)
    if layer is None:
        from .mission import MissionLayer
        layer = MissionLayer(agent)
        agent._mission_layer = layer
    return layer


def make_handler(agent: Agent, desktop_token: str | None = None):
    cfg = agent.cfg
    limiter = _RateLimiter()

    class Handler(BaseHTTPRequestHandler):
        _desktop_token = desktop_token
        server_version = f"PersonalAgent/{__version__}"
        sys_version = ""
        # Slow-loris guard: idle/slow connections are dropped.
        timeout = float(getattr(cfg, "connection_timeout_seconds", 30.0))

        def log_message(self, *args):  # quiet; secrets/chat never enter logs
            pass

        # ------------------------------------------------------------ basics
        def _path(self) -> str:
            return urlsplit(self.path).path

        def _is_https(self) -> bool:
            if getattr(self.server, "_is_tls", False):
                return True
            # Only when the owner declared a trusted TLS-terminating proxy
            # (reverse proxy / Tailscale) that strips client X-Forwarded-*.
            if getattr(cfg, "tls_proxy", False):
                proto = self.headers.get("X-Forwarded-Proto", "")
                return proto.split(",")[0].strip().lower() == "https"
            return False

        def _security_headers(self, api: bool = False, nonce: str | None = None):
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Permissions-Policy", "microphone=(self)")
            self.send_header("Cache-Control", "no-store" if api else "no-cache")
            if nonce:
                # Strict CSP: inline script/style only with this response's
                # nonce; no unsafe-inline for script or style.
                self.send_header(
                    "Content-Security-Policy",
                    f"default-src 'self'; script-src 'nonce-{nonce}'; "
                    f"style-src 'nonce-{nonce}'; connect-src 'self'; "
                    "img-src 'self' data:; font-src 'self'; "
                    "object-src 'none'; base-uri 'self'; "
                    "frame-ancestors 'none'; form-action 'self'")
            elif api:
                self.send_header("Content-Security-Policy",
                                 "default-src 'none'; frame-ancestors 'none'")
            if self._is_https():
                self.send_header("Strict-Transport-Security",
                                 "max-age=31536000; includeSubDomains")

        def _json(self, obj, code=200, extra_headers=None):
            self._responded = True
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            for name, value in (extra_headers or []):
                self.send_header(name, value)
            self._security_headers(api=True)
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def _send(self, body: bytes, ctype: str, nonce: str | None = None,
                  headers: list[tuple[str, str]] | None = None):
            self._responded = True
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self._security_headers(api=False, nonce=nonce)
            for name, value in headers or []:
                self.send_header(name, value)
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        # ---------------------------------------------------- request guards
        def _guard(self) -> bool:
            """Host allowlist + Origin/CSRF + content-type + rate limit.

            Runs before auth/routing on every request (review §5.1)."""
            path = self._path()
            host = _host_name(self.headers.get("Host"))
            if not host:
                self._json({"error": "ترويسة Host مفقودة"}, 400)
                return False
            allowed = {h.lower().rstrip(".")
                       for h in getattr(cfg, "allowed_hosts", [])}
            is_ip = True
            try:
                ipaddress.ip_address(host)
            except ValueError:
                is_ip = False
            # DNS names must be explicitly allowed (rebinding guard);
            # loopback names and IP literals are always acceptable.
            if not (host in _LOOPBACK_HOSTS or is_ip or host in allowed):
                self._json({"error": "اسم مضيف غير مسموح به"}, 403)
                return False
            origin = self.headers.get("Origin")
            if origin:
                parts = urlsplit(origin)
                if (parts.scheme not in ("http", "https")
                        or _host_name(parts.netloc) != host):
                    self._json({"error": "أصل الطلب (Origin) غير مسموح به"}, 403)
                    return False
            if self.headers.get("Sec-Fetch-Site", "").lower() == "cross-site" \
                    and path.startswith("/api/"):
                self._json({"error": "طلب عابر للمواقع مرفوض"}, 403)
                return False
            encoding = self.headers.get("Transfer-Encoding", "").lower()
            if encoding and encoding != "identity":
                self._json({"error": "Transfer-Encoding غير مدعوم"}, 400)
                return False
            if self.command == "POST" and path != "/api/attachments":
                ctype = (self.headers.get("Content-Type", "")
                         .split(";")[0].strip().lower())
                if ctype != "application/json":
                    self._json({"error": "لازم Content-Type: application/json"}, 415)
                    return False
            if path.startswith("/api/"):
                limit = int(getattr(cfg, "rate_limit_per_minute", 240))
                if not limiter.allow(self.client_address[0], limit):
                    self._json({"error": "طلبات كثيرة جداً؛ استنى شوية"},
                               429, [("Retry-After", "60")])
                    return False
            return True

        # ------------------------------------------------------------- auth
        def _cookie(self, name: str) -> str:
            for part in self.headers.get("Cookie", "").split(";"):
                key, _, value = part.strip().partition("=")
                if key == name:
                    return value.strip()
            return ""

        def _principal(self) -> dict | None:
            """Authenticated identity: Bearer device, web session cookie,
            or (explicit dev opt-in only) a loopback process."""
            cached = self.__dict__.get("_principal_cache", False)
            if cached is not False:
                return cached
            principal = None
            auth_header = self.headers.get("Authorization", "")
            if auth_header.startswith("Bearer "):
                device = agent.auth.verify(auth_header[7:].strip())
                if device:
                    principal = {**device, "device_id": device["id"],
                                 "via": "bearer"}
            if principal is None:
                raw = (self._cookie(SESSION_COOKIE_SECURE)
                       or self._cookie(SESSION_COOKIE))
                if raw:
                    device = agent.auth.verify_session(raw)
                    if device:
                        principal = {**device, "device_id": device["id"],
                                     "via": "session"}
            if principal is None and getattr(cfg, "allow_localhost", False) \
                    and _is_loopback(self.client_address[0]):
                # Explicit dev-only bypass (config.toml warns about it).
                principal = {"device_id": None, "name": "localhost-dev",
                             "role": "owner", "via": "localhost-dev"}
            self.__dict__["_principal_cache"] = principal
            return principal

        def _desktop_session(self) -> list[tuple[str, str]] | None:
            """Sign the desktop window in, or refuse.

            The token is generated in the app process at launch and only ever
            travels over loopback to this window. It is not a pairing code the
            owner types, and it never reaches the network or the disk.
            """
            token = getattr(self, "_desktop_token", None)
            if not token:
                self._json({"error": "غير متاح"}, 404)
                return None
            if not _is_loopback(self.client_address[0]):
                self._json({"error": "غير متاح"}, 403)
                return None
            given = parse_qs(urlsplit(self.path).query).get("t", [""])[0]
            if not given or not secrets.compare_digest(given, token):
                self._json({"error": "رمز غير صالح"}, 401)
                return None
            device = agent.auth.desktop_device()
            return self._session_headers(device["id"])

        def _require(self, minimum: str) -> dict | None:
            principal = self._principal()
            if principal is None:
                self._json({"error": "محتاج اقتران الجهاز أولاً"}, 401)
                return None
            if not role_at_least(principal["role"], minimum):
                self._json(
                    {"error": f"دور الجهاز ({principal['role']}) لا يسمح "
                              "بالعملية دي"}, 403)
                return None
            return principal

        def _session_headers(self, device_id: int) -> list[tuple[str, str]]:
            ttl = int(float(getattr(cfg, "session_ttl_hours", 12.0)) * 3600)
            raw = agent.auth.create_session(device_id, ttl_seconds=ttl)
            secure = self._is_https()
            name = SESSION_COOKIE_SECURE if secure else SESSION_COOKIE
            cookie = (f"{name}={raw}; Path=/; HttpOnly; SameSite=Strict; "
                      f"Max-Age={ttl}")
            if secure:
                cookie += "; Secure"
            return [("Set-Cookie", cookie)]

        @staticmethod
        def _clear_cookie_headers() -> list[tuple[str, str]]:
            return [("Set-Cookie",
                     f"{name}=; Path=/; HttpOnly; SameSite=Strict; "
                     "Max-Age=0")
                    for name in (SESSION_COOKIE, SESSION_COOKIE_SECURE)]

        def _upload_attachment(self, principal):
            """POST /api/attachments — raw bytes, one file, v1.0.7.

            Headers: Content-Type: <mime>, X-Filename: <percent-encoded UTF-8>.
            The body is the file itself. Never written outside the app data
            folder; type and size are checked before anything hits the disk.
            """
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except (TypeError, ValueError):
                return self._json({"error": "Content-Length غير صالح"}, 400)
            if length <= 0:
                return self._json({"error": "مفيش ملف في الطلب"}, 400)
            limit = _attachments.max_bytes(cfg)
            if length > limit:
                return self._json(
                    {"error": f"الملف أكبر من الحد "
                              f"({limit // (1024 * 1024)} ميجا)"}, 413)
            blob = self.rfile.read(length)
            if len(blob) != length:
                return self._json({"error": "الملف وصل ناقص؛ أعد الإرسال"}, 400)
            filename = self.headers.get("X-Filename", "")
            if not filename:
                query = parse_qs(urlsplit(self.path).query)
                filename = (query.get("name") or [""])[0]
            mime = (self.headers.get("Content-Type") or "application/octet-stream")
            try:
                meta = _attachments.store(
                    cfg, blob, filename, mime,
                    device_id=(principal or {}).get("device_id"))
            except _attachments.AttachmentError as exc:
                return self._json({"error": str(exc)}, exc.status)
            return self._json(meta, 201)

        def _read_json(self):
            raw_length = self.headers.get("Content-Length", "0")
            try:
                length = int(raw_length)
            except (TypeError, ValueError):
                self._json({"error": "Content-Length غير صالح"}, 400)
                return None
            if length < 0 or length > cfg.max_request_bytes:
                self._json({"error": "حجم الطلب أكبر من الحد المسموح"}, 413)
                return None
            payload = b"{}"
            if length:
                payload = self.rfile.read(length)
                if len(payload) < length:
                    # الاتصال اتقطع في نص الجسم. «JSON غير صالح» كانت بتقول
                    # للمستخدم إن بياناته غلط وهو أصلاً ما بعتهاش كاملة.
                    self._json({"error": (f"الطلب وصل ناقص ({len(payload)} من "
                                          f"{length} بايت) — أعد الإرسال")}, 400)
                    return None
            try:
                data = json.loads(payload or b"{}")
            except (json.JSONDecodeError, UnicodeDecodeError):
                self._json({"error": "JSON غير صالح"}, 400)
                return None
            if not isinstance(data, dict):
                self._json({"error": "جسم الطلب لازم يكون JSON object"}, 400)
                return None
            return data

        # ------------------------------------------------------------- GET
        def _guarded(self, fn) -> None:
            """أي استثناء غير متوقع = رد JSON مفهوم.

            قبل كده الاستثناء كان يطلع من المعالج، فيقفل الاتصال، والموبايل
            يقول «مشكلة في الشبكة» من غير أي سبب. دلوقتي السبب بيتقال
            (بلا تفاصيل داخلية) والخطأ بيتسجل في التشخيص.
            """
            try:
                return fn()
            except (BrokenPipeError, ConnectionResetError):
                return
            except BaseException as exc:                # noqa: BLE001
                try:
                    from . import diagnostics as _d
                    _d.record(cfg, "handler_exception", detail=str(exc)[:300],
                              extra={"path": self._path(),
                                     "kind": type(exc).__name__})
                except Exception:
                    pass
                if getattr(self, "_responded", False):
                    return                              # اترد بالفعل؛ مفيش تصليح
                try:
                    self._json({"error": ("حصل خطأ داخلي وأنا بنفّذ الطلب "
                                          f"({type(exc).__name__}). "
                                          "مفيش حاجة اتغيّرت؛ جرّب تاني.")}, 500)
                except Exception:
                    pass

        def do_GET(self):
            return self._guarded(self._handle_get)

        def _handle_get(self):
            if not self._guard():
                return
            path = self._path()
            if path == "/":
                nonce = secrets.token_urlsafe(18)
                body = (UI.replace("__CSP_NONCE__", nonce)
                        .replace("__VERSION__", __version__)).encode("utf-8")
                return self._send(body, "text/html; charset=utf-8", nonce=nonce)
            if path == "/desktop":
                # The app's own window (agent/app.py) signs in here. Loopback
                # only, and only with the one-time token this process minted.
                session = self._desktop_session()
                if session is None:
                    return
                nonce = secrets.token_urlsafe(18)
                body = (UI.replace("__CSP_NONCE__", nonce)
                        .replace("__VERSION__", __version__)).encode("utf-8")
                return self._send(body, "text/html; charset=utf-8",
                                  nonce=nonce, headers=session)
            if path == "/manifest.webmanifest":
                return self._send(MANIFEST.encode("utf-8"),
                                  "application/manifest+json")
            if path == "/sw.js":
                return self._send(SERVICE_WORKER.replace("__VERSION__", __version__).encode("utf-8"),
                                  "text/javascript")
            if path == "/icon.svg":
                return self._send(ICON_SVG.encode("utf-8"), "image/svg+xml")
            if path == "/icon.png":
                from .icon import ICON_PNG
                return self._send(ICON_PNG, "image/png")
            principal = self._require(_min_role("GET", path))
            if principal is None:
                return
            if path == "/api/session":
                self._json({"authenticated": True, "role": principal["role"],
                            "via": principal["via"],
                            "device_id": principal["device_id"]})
            elif path == "/api/status":
                # P0/أ-2: شاشة الحالة بتحمل الهوية والموارد والنماذج والمهارات
                # وحالة القدرات — من غير أي سر: مفيش مفاتيح ولا مسارات أسرار.
                skills = []
                for skill in (getattr(agent, "skills", None) or []):
                    skills.append({"name": skill.name,
                                   "description": skill.description,
                                   "tools": list(skill.tools or [])})
                memory_capacity = {}
                try:
                    memory_capacity = agent.memory.capacity()
                except Exception:                    # noqa: BLE001
                    memory_capacity = {}
                self._json({"ok": True, "provider": agent.router.last_used,
                            "providers": agent.router.health_snapshot(),
                            "devices": len(agent.auth.list_devices()),
                            "role": principal["role"], "via": principal["via"],
                            "identity": {"name": "وكيلي", "version": __version__,
                                         "role": principal["role"],
                                         "via": principal["via"]},
                            "resources": {"facts": memory_capacity.get("facts"),
                                          "archived": (memory_capacity.get("by_status") or {}).get("archived", 0),
                                          "memory_bytes": memory_capacity.get("bytes"),
                                          "devices": len(agent.auth.list_devices()),
                                          "workspace_dirs": len(cfg.workspace_dirs)},
                            "skills": skills,
                            "capabilities": agent.tools.capability_status()})
            elif path == "/api/health":
                caps = dict(agent.tools.capability_status())
                # Decisive build marker: a server without this is older than
                # 1.0.7 and still sends OpenAI-shaped tool messages to Ollama.
                caps["ollama_native_tool_messages"] = True
                caps["attachment_upload"] = True
                caps["task_frames"] = True
                caps["selfdev_gate"] = True
                # v1.0.16: ماكينة تطوير النفس موصولة (أداة + endpoint + أمر)،
                # والترقية بتحصل من نسخة معزولة بعد تقييم وموافقة. علامة
                # قاطعة: نسخة مفيهاش السطر ده قديمة.
                caps["selfdev_wired"] = True
                caps["selfdev_code_edit"] = bool(agent.selfdev.code_edit_enabled())
                self._json({"ok": True, "runtime": "python", "version": __version__,
                            "provider": agent.router.health_snapshot(),
                            "capabilities": caps,
                            "logs": {"errors": str(_diagnostics.errors_path(cfg))}})
            elif path == "/api/selfdev":
                # مكان واحد: كل تغيير عمله التطبيق لنفسه، وبوابته، ونتيجته.
                self._json({"ok": True, **agent.selfdev.summary()})
            elif path == "/api/due":
                self._json({"due": agent.memory.due_reminders()})
            elif path == "/api/notifications":
                self._json({"notifications": agent.scheduler.drain_notifications()})
            elif path == "/api/briefing":
                self._json({"briefing": agent.scheduler.daily_briefing()})
            elif path == "/api/devices":
                self._json({"devices": agent.auth.list_devices()})
            elif path == "/api/settings/models":
                _payload = models_status(cfg, pull_state=_MODEL_PULLER.state)
                _payload["gguf"] = gguf_payload(cfg)
                self._json(_payload)
            elif path == "/api/models/cleanup/scan":
                self._json({"ok": True, **cleanup_scan(cfg)})
            elif path == "/api/settings/tool-exec":
                # مين ينفّذ الأداة لما الوكيل المحلي مش موجود: اختيار ظاهر،
                # ومعاه حالة المحرك دلوقتي — عشان الاختيار ما يتاخدش على العميان.
                from .engine import current as _cur
                _eng = _cur()
                _running = bool(_eng and _eng.running())
                self._json({"value": getattr(cfg, "tool_exec", "auto"),
                            "engine_running": _running,
                            "engine_line": ("المحرك شغال دلوقتي" if _running
                                            else "المحرك مقفول دلوقتي"),
                            "options": [
                                {"id": "auto", "label": "اللي متاح",
                                 "note": "المحلي لو شغال، وإلا المزود المستضاف"},
                                {"id": "local", "label": "الوكيل المحلي بس",
                                 "note": "لو المحلي مش موجود، ما فيش تنفيذ "
                                         "وما فيش تحويل لمزود"},
                                {"id": "hosted", "label": "المزود المستضاف بس",
                                 "note": "يتخطى المحلي حتى لو شغال"}]})
            elif path == "/api/routes/attempts":
                # سجل محاولة لكل نداء مزود: مين، أي موديل، أي مفتاح، ورد ولا لأ.
                limit = 50
                try:
                    q = urlsplit(self.path).query
                    for part in q.split("&"):
                        if part.startswith("limit="):
                            limit = max(1, min(int(part.split("=", 1)[1]), 200))
                except ValueError:
                    limit = 50
                self._json({"attempts": agent.router.attempts(limit),
                            "cooldowns": agent.router.health_snapshot()})
            elif path == "/api/settings/keys":
                # المفاتيح: عرض مقنّع بس، والمفتاح الصريح ما بيرجعش من هنا أبداً.
                from .keystore import KeystoreError, store as _keys
                ks = _keys(Path(cfg.package_root()))
                try:
                    items = ks.items()
                except KeystoreError as exc:
                    return self._json({"ok": False, "store": ks.describe(),
                                       "items": [],
                                       "error": str(exc)}, 500)
                self._json({
                    "ok": True, "store": ks.describe(), "items": items,
                    "providers": [{"name": p.name, "kind": p.kind,
                                   "base_url": p.base_url, "model": p.model,
                                   "env_key": bool(p.api_key_env)}
                                  for p in cfg.providers]})
            elif path == "/api/settings/engine":
                # تنزيل المحرك في الخلفية: بيرجع فوراً، والنافذة بتتابع الحالة.
                from .engine_install import EngineInstaller
                self._json(EngineInstaller(Path(cfg.package_root())).start())
            elif path == "/api/selfheal":
                from .selfheal import check_all
                self._json({"items": check_all(cfg, Path(cfg.package_root())),
                            "version": __version__})
            elif path == "/api/update":
                # حالة التحديث من غير شبكة: النسخة الحالية، والمستودع، والملف
                # اللي اتنزّل ولسه ما اتركبش.
                from .updater import status as update_status
                self._json(update_status(cfg, Path(cfg.package_root())))
            elif path == "/api/ops":
                # السجل اللي الشاشة بتقرا منه: نفس اللي على القرص، بلا أسرار.
                from . import oplog
                from urllib.parse import parse_qs
                qs = parse_qs(urlsplit(self.path).query)
                since = int((qs.get("since", ["0"])[0] or 0))
                level = (qs.get("level", [""])[0] or "").strip()
                text = (qs.get("q", [""])[0] or "").strip()
                limit = min(500, int((qs.get("limit", ["200"])[0] or 200)))
                inst = oplog.log()
                if inst is None:
                    inst = oplog.configure(Path(cfg.package_root()))
                self._json({"events": inst.tail(since, level=level, query=text, limit=limit),
                            "count": inst.count(), "file": inst.file_info()})
            elif path == "/api/ops/open":
                # فتح مجلد السجل — بنفس ويندوز، بلا أي نافذة أوامر.
                from . import oplog
                inst = oplog.log() or oplog.configure(Path(cfg.package_root()))
                target = inst.file_info()["dir"]
                try:
                    if os.name == "nt":
                        os.startfile(target)          # noqa: S606 - فتح مجلد
                    else:
                        subprocess.Popen(["xdg-open", target])
                    self._json({"ok": True, "message": "اتفتح مجلد السجل"})
                except Exception as exc:
                    self._json({"ok": False, "message": f"مش قادر أفتح المجلد: {exc}"}, 400)
            elif path == "/api/settings/remote":
                # الوصول من بره: عنوان واحد، ونوعه صريح.
                from .tunnel import Tunnel
                self._json(Tunnel(Path(cfg.package_root()), port=cfg.port).status())
            elif path == "/api/settings/lan":
                # Owner-only (see _OWNER_GET). Persisted choice vs the
                # address actually bound right now + exact phone URL.
                scheme = "https" if self._is_https() else "http"
                self._json(lan_status(cfg, scheme=scheme))
            elif path == "/api/trace":
                self._json({"trace": agent.actions.trace()})
            elif path == "/api/approvals":
                pending = agent.actions.pending_approvals()
                from .approvals import confirm_requirement, effect_summary
                for item in pending:
                    raw = item.get("args")
                    if isinstance(raw, str):
                        try:
                            raw = json.loads(raw)
                        except (TypeError, ValueError):
                            raw = {}
                    item["effect"] = effect_summary(
                        str(item.get("tool") or ""), raw if isinstance(raw, dict) else {})
                    item.update(confirm_requirement(
                        str(item.get("tool") or ""), raw if isinstance(raw, dict) else {}))
                self._json({"pending": pending})
            elif path == "/api/goals":
                self._json({"runs": agent.planner.list_runs()})
            elif path == "/api/missions":
                self._json({"missions": _mission_layer(agent).list(50)})
            elif path == "/api/frames" or path.startswith("/api/frames/"):
                principal = self._require("trusted")
                if principal is None:
                    return
                frame_id = path[len("/api/frames/"):] if path != "/api/frames" else ""
                if not frame_id:
                    return self._json({"frames": agent.frames.recent(50)})
                try:
                    frame = agent.frames.get(frame_id)
                except Exception:
                    frame = None
                if not frame:
                    return self._json({"error": "إطار مهمة غير موجود"}, 404)
                return self._json({"frame": frame,
                                   "brief": agent.frames.render(frame_id)})
            elif path == "/api/providers":
                # Hosted fallback layer for the phone: catalogue + routing
                # policy. Keys live on the device only; none are returned.
                self._json(_provider_layer.view(
                    full=(urlsplit(self.path).query or "").find("full=1") >= 0))
            elif path == "/api/tools":
                self._json({"tools": agent.tools.specs()})
            elif path == "/api/approvals/grouped":
                self._json({"groups": agent.actions.pending_grouped()})
            elif path == "/api/doctor":
                from .extras import doctor_deep
                self._json(doctor_deep(agent))
            elif path == "/api/engine/model":
                # الموديلات المسموحة وحالتها: متسطّبة ولا لأ، وبصمة اتحققت ولا لأ.
                from . import gguf_fetch, model_jobs
                from .model_store import models_dir as _mdir
                mdir = _mdir(cfg)
                items = [{"key": k, "label": v.label,
                          "installed": gguf_fetch.installed(mdir, k),
                          "approx_bytes": v.approx_bytes}
                         for k, v in gguf_fetch.MODELS.items()]
                self._json({"ok": True, "default": gguf_fetch.DEFAULT_KEY,
                            "models": items,
                            "progress": model_jobs.load_saved(mdir)})
            elif path == "/api/engine/bench":
                # نتيجة «اختبر السرعة»: آخر قياس محفوظ + حالة اللي شغال دلوقتي.
                from . import bench as _bench
                from .model_store import models_dir as _mdir
                _root = Path(cfg.package_root())
                self._json({"ok": True, "state": _bench.state(),
                            "saved": _bench.saved(_root),
                            "models_dir": str(_mdir(cfg))})
            elif path == "/api/engine/model/progress":
                from . import model_jobs
                from .model_store import models_dir as _mdir
                self._json({"ok": True, "progress": model_jobs.state()})
            elif path == "/api/selfcheck":
                # آخر تقرير فحص، أو إن مفيش لسه.
                from pathlib import Path as _P
                report = _P(cfg.data_dir) / "selfcheck.txt"
                self._json({"ok": True, "exists": report.is_file(),
                            "path": str(report),
                            "text": report.read_text(encoding="utf-8")
                            if report.is_file() else ""})
            elif path == "/api/jobs":
                self._json({"jobs": agent.jobs.list()})
            elif path == "/api/conversations":
                self._json({"conversations": agent.memory.list_conversations()})
            elif path == "/api/memory/capacity":
                self._json(agent.memory.capacity())
            elif path == "/api/memory":
                self._json({"facts": agent.memory.all_facts()[-200:],
                            "contradictions": agent.memory.contradictions()})
            elif path == "/api/tasks":
                self._json({"tasks": agent.memory.list_tasks(),
                            "due": agent.memory.due_reminders(),
                            "jobs": agent.jobs.list()})
            else:
                self._json({"error": "not found"}, 404)

        def _chat_stream(self, data):
            """SSE chat (v1.0.3): tool/approval/final events as they happen."""
            text = str(data.get("message", "")).strip()
            att_ids = data.get("attachments") or []
            if (not text and not att_ids) or len(text) > 20_000:
                return self._json({"error": "الرسالة فارغة أو طويلة جداً"}, 400)
            att_note, att_image = _attachments.note_for_chat(cfg, att_ids)
            text = (text + att_note).strip()
            import queue as _queue
            events: _queue.Queue = _queue.Queue()

            def run():
                try:
                    result = agent.chat(
                        text, task=str(data.get("task", "chat")),
                        conversation_id=data.get("conversation_id"),
                        frame_id=(str(data["frame_id"]) if data.get("frame_id") else None),
                        image_data_url=(data.get("image") or att_image or None),
                        on_event=events.put)
                    events.put({"type": "done", "result": {
                        k: result.get(k) for k in
                        ("reply", "trace", "pending_approval",
                         "conversation_id", "provider", "failure",
                         "route", "floor")}})
                except Exception as exc:  # surfaced, never swallowed
                    from . import diagnostics as _diag
                    _diag.record(cfg, "stream_error", detail=str(exc),
                                 extra={"path": "/api/chat/stream"})
                    events.put({"type": "error", "error": str(exc)[:300]})
                finally:
                    events.put(None)

            threading.Thread(target=run, daemon=True).start()
            self._responded = True
            self.send_response(200)
            self._security_headers(api=True)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            while True:
                ev = events.get()
                if ev is None:
                    break
                try:
                    self.wfile.write(
                        ("data: " + json.dumps(ev, ensure_ascii=False)
                         + "\n\n").encode("utf-8"))
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    break

        # ------------------------------------------------------------ POST
        def do_POST(self):
            return self._guarded(self._handle_post)

        def _handle_post(self):
            if not self._guard():
                return
            path = self._path()
            # Authenticate before reading bodies, except the credential
            # endpoints (pair/login have their own throttling; logout is
            # idempotent and only clears the caller's own cookie).
            principal = None
            if path not in _PUBLIC_POST:
                principal = self._require(_min_role("POST", path))
                if principal is None:
                    return
            if path == "/api/attachments":
                return self._upload_attachment(principal)
            data = self._read_json()
            if data is None:
                return
            if path == "/api/pair":
                result = agent.auth.pair_device(
                    str(data.get("code", "")),
                    str(data.get("name", "موبايل")),
                    remote_ip=self.client_address[0])
                if result is None:
                    return self._json(
                        {"error": "كود اقتران غلط/منتهي أو محاولات كثيرة؛ "
                                  "انتظر قبل المحاولة مجدداً"}, 401)
                if data.get("web"):
                    # Web UI: session cookie only — the device token is
                    # never sent to (or stored by) JavaScript.
                    return self._json(
                        {"ok": True, "role": result["role"],
                         "device_id": result["device_id"]},
                        extra_headers=self._session_headers(
                            result["device_id"]))
                # API clients (Android) keep the Bearer device token.
                return self._json({"token": result["token"],
                                   "role": result["role"],
                                   "device_id": result["device_id"]})
            if path == "/api/login":
                token = str(data.get("token", "")).strip()
                if not token:
                    header = self.headers.get("Authorization", "")
                    token = header[7:].strip() \
                        if header.startswith("Bearer ") else ""
                device = agent.auth.verify(token) if token else None
                if device is None:
                    return self._json({"error": "توكن جهاز غير صالح"}, 401)
                return self._json(
                    {"ok": True, "role": device["role"],
                     "device_id": device["id"]},
                    extra_headers=self._session_headers(device["id"]))
            if path == "/api/logout":
                raw = (self._cookie(SESSION_COOKIE_SECURE)
                       or self._cookie(SESSION_COOKIE))
                if raw:
                    agent.auth.revoke_session(raw)
                return self._json({"ok": True},
                                  extra_headers=self._clear_cookie_headers())
            if path == "/api/handover":
                # استقبال مهمة من وكيل تاني بنفس العقد. الحارس فوق (توكن +
                # دور trusted)، والقبول بيقرر بالسياسة مش بالمجاملة.
                code, body = agent.handover.receive(
                    data, peer_name=str(self.client_address[0] or ""))
                return self._json(body, code)
            if path == "/api/models/cleanup":
                code, body = cleanup_remove(cfg, agent, data)
                return self._json(body, code)
            if path == "/api/settings/remote":
                from .tunnel import Tunnel, read_state
                tunnel = Tunnel(Path(cfg.package_root()), port=cfg.port)
                action = str(data.get("action", "")).strip()
                if action == "save":
                    return self._json(tunnel.save_named(
                        str(data.get("token", "")), str(data.get("hostname", ""))))
                if action == "start":
                    saved = read_state(cfg.package_root())
                    if saved.get("mode") == "named" and tunnel.status()["has_token"]:
                        token = (Path(cfg.package_root()) / "data" / "tunnel-token")
                        return self._json(tunnel.start_named(
                            token.read_text(encoding="utf-8").strip(),
                            str(saved.get("url", ""))))
                    return self._json(tunnel.start_quick())
                return self._json({"error": "action غير معروف"}, 400)
            if path == "/api/engine/bench":
                from . import bench as _bench
                from .model_store import models_dir as _mdir
                try:
                    st = _bench.start(Path(cfg.package_root()), Path(_mdir(cfg)))
                except Exception as exc:                 # noqa: BLE001
                    return self._json({"ok": False, "error": str(exc)}, 500)
                return self._json({"ok": True, "state": st})
            if path == "/api/engine/model/download":
                from . import gguf_fetch, model_jobs
                from .model_store import models_dir as _mdir
                key = str(data.get("key") or gguf_fetch.DEFAULT_KEY)
                try:
                    prog = model_jobs.start(key, _mdir(cfg))
                except gguf_fetch.FetchError as exc:
                    return self._json({"ok": False, "error": str(exc)}, 400)
                return self._json({"ok": True, "progress": prog})
            if path == "/api/selfcheck":
                # بيفحص الجهاز ده فعلاً: بيقفل المحرك ويرجّعه، فمش للقراءة بس.
                from .selfcheck import SelfCheck
                report = SelfCheck(agent).run()
                self._json({"ok": True, "path": report["path"],
                            "passed": report["passed"],
                            "failed": report["failed"],
                            "could_not_run": report["could_not_run"],
                            "text": Path(report["path"]).read_text(encoding="utf-8")})
            if path == "/api/chat":
                text = str(data.get("message", "")).strip()
                att_ids = data.get("attachments") or []
                if not text and not att_ids:
                    return self._json({"error": "الرسالة فارغة"}, 400)
                if len(text) > 20_000:
                    return self._json({"error": "الرسالة أطول من الحد المسموح"}, 413)
                att_note, att_image = _attachments.note_for_chat(cfg, att_ids)
                text = (text + att_note).strip()
                if text.startswith("وافق "):
                    try:
                        return self._json(agent.decide_approval(int(text.split()[1]), True))
                    except (ValueError, IndexError):
                        return self._json({"error": "رقم الموافقة غير صالح"}, 400)
                if text.startswith("ارفض "):
                    try:
                        return self._json(agent.decide_approval(int(text.split()[1]), False))
                    except (ValueError, IndexError):
                        return self._json({"error": "رقم الموافقة غير صالح"}, 400)
                ctx_text = _context_text(data.get("context"))
                hist = _history_rows(data.get("history"))
                try:
                    return self._json(agent.chat(
                        text, task=str(data.get("task", "chat")),
                        context=ctx_text, history=hist,
                        conversation_id=data.get("conversation_id"),
                        frame_id=(str(data["frame_id"]) if data.get("frame_id") else None),
                        image_data_url=(data.get("image") or att_image or None),
                        policy_mode=(str(data["policy_mode"])
                                     if data.get("policy_mode") in
                                     ("default", "plan", "accept_edits")
                                     else None)))
                except ValueError as exc:
                    return self._json({"error": str(exc)}, 400)
            if path == "/api/conversations":
                cid = agent.memory.create_conversation(
                    str(data.get("title", "محادثة جديدة"))[:120])
                return self._json({"id": cid,
                                   "conversations": agent.memory.list_conversations()})
            if path == "/api/conversations/delete":
                try:
                    cid = int(data["id"])
                except (KeyError, ValueError, TypeError):
                    return self._json({"error": "معرّف محادثة غير صالح"}, 400)
                return self._json({"deleted": agent.memory.delete_conversation(cid)})
            if path == "/api/chat/stream":
                return self._chat_stream(data)
            if path == "/api/approve":
                try:
                    approval_id = int(data["id"])
                except (KeyError, ValueError, TypeError):
                    return self._json({"error": "رقم الموافقة غير صالح"}, 400)
                approved = bool(data.get("approved", True))
                if approved:
                    from .approvals import approve_guard
                    guard = approve_guard(agent.actions.get_approval(approval_id),
                                          data.get("confirm_text"))
                    if guard is not None:
                        code = int(guard.pop("status", 400))
                        return self._json(guard, code)
                out = agent.decide_approval(approval_id, approved)
                # كود HTTP يطابق الواقع: فعل فشل مش 200. الواجهة بتعرض
                # ``error`` لما الرد مش ناجح، فبنحط نفس الجملة فيه.
                code = 409 if out.get("failed") else 200
                if code != 200:
                    out = {**out, "error": out.get("reply", "الفعل فشل")}
                return self._json(out, code)
            if path == "/api/approve/batch":
                ids = data.get("ids", [])
                if not isinstance(ids, list) or not ids or len(ids) > 100:
                    return self._json({"error": "قائمة موافقات غير صالحة"}, 400)
                try:
                    clean = [int(x) for x in ids]
                except (TypeError, ValueError):
                    return self._json({"error": "معرّفات موافقات غير صالحة"}, 400)
                out = agent.decide_batch(clean, bool(data.get("approved", True)))
                failed = [r for r in (out.get("results") or [])
                          if isinstance(r, dict) and r.get("failed")]
                if failed:
                    out = {**out, "error": f"{len(failed)} موافقة فشل تنفيذها"}
                    return self._json(out, 409)
                return self._json(out)
            if path.startswith("/api/selfdev/"):
                # تطوير النفس (v1.0.16): اقتراح/تطبيق/رجوع/سجل — كلهم من
                # `selfdev.run`، نفس الدالة اللي الأداة وأمر
                # `python -m agent selfdev` بيدخلوا منها.
                # القرار مش هنا: الموافقة بتتاخد في /api/approve زي أي أداة
                # حساسة، وselfdev بيتحقق منها قبل أي كتابة على الحي.
                action = path.rsplit("/", 1)[-1]
                fields = {}
                for name in ("kind", "name", "body", "key", "value",
                             "provider", "command", "change_id", "limit"):
                    if name in data:
                        fields[name] = data[name] if isinstance(data[name], int) \
                            else str(data[name])[:100_000]
                out = agent.selfdev.run(action, **fields)
                code = str(out.get("code", ""))
                status = 200 if out.get("ok") else (
                    202 if code == "needs_approval" else
                    500 if code == "rollback_failed" else 400)
                return self._json(out, status)
            if path == "/api/frames":
                goal = str(data.get("goal", "")).strip()
                if not goal or len(goal) > 8000:
                    return self._json({"error": "هدف فارغ أو طويل جداً"}, 400)
                frame_id = agent.frames.open(
                    goal, actor=str(data.get("actor", ""))[:80])
                return self._json({"frame_id": frame_id,
                                   "frame": agent.frames.get(frame_id)}, 201)
            if path == "/api/frames/append":
                frame_id = str(data.get("frame_id", "")).strip()
                summary = str(data.get("summary", "")).strip()
                if not frame_id or not summary:
                    return self._json({"error": "frame_id و summary مطلوبين"}, 400)
                if len(summary) > 4000:
                    return self._json({"error": "الملخص طويل جداً"}, 413)
                try:
                    seq = agent.frames.append(
                        frame_id, summary,
                        actor=str(data.get("actor", ""))[:80],
                        kind=str(data.get("kind", "note"))[:20],
                        evidence=str(data.get("evidence", ""))[:4000])
                except Exception as exc:
                    return self._json({"error": str(exc)}, 404)
                return self._json({"seq": seq, "frame_id": frame_id})
            if path == "/api/chat/import":
                # A turn answered by a hosted provider while the local agent
                # was unreachable. Idempotent by turn_id, so a retry on a bad
                # link cannot duplicate or fork the conversation.
                turn_id = str(data.get("turn_id", "")).strip()
                if not (8 <= len(turn_id) <= 64) or not all(
                        c.isalnum() or c in "-._" for c in turn_id):
                    return self._json({"error": "turn_id غير صالح"}, 400)
                user_text = str(data.get("user_text", ""))
                reply = str(data.get("reply", ""))
                if not user_text.strip() or not reply.strip():
                    return self._json(
                        {"error": "user_text و reply مطلوبين"}, 400)
                if len(user_text) > 20_000 or len(reply) > 20_000:
                    return self._json({"error": "النص أطول من الحد"}, 413)
                provider = str(data.get("provider", ""))[:120]
                model = str(data.get("model", ""))[:120]
                conversation_id = data.get("conversation_id")
                if conversation_id is not None:
                    try:
                        conversation_id = int(conversation_id)
                    except (TypeError, ValueError):
                        return self._json({"error": "conversation_id غير صالح"}, 400)
                    if not agent.memory.conversation_exists(conversation_id):
                        conversation_id = None
                try:
                    result = agent.memory.import_turn(
                        turn_id, user_text, reply, provider=provider,
                        model=model, conversation_id=conversation_id)
                except ValueError as exc:
                    return self._json({"error": str(exc)}, 400)
                return self._json(result)
            if path == "/api/goal":
                goal = str(data.get("goal", "")).strip()
                if not goal or len(goal) > 8000:
                    return self._json({"error": "الهدف فارغ أو أطول من الحد المسموح"}, 400)
                return self._json(agent.planner.run_goal(goal))
            if path == "/api/goal/resume":
                run_id = str(data.get("run_id", "")).strip()
                if not run_id or len(run_id) > 64:
                    return self._json({"error": "رقم تشغيل الهدف غير صالح"}, 400)
                return self._json(agent.planner.resume_goal(run_id))
            if path == "/api/mission/plan":
                goal = str(data.get("goal", "")).strip()
                if not goal or len(goal) > 8000:
                    return self._json({"error": "الهدف فارغ أو أطول من الحد المسموح"}, 400)
                return self._json(_mission_layer(agent).plan(goal, show_only=True))
            if path == "/api/mission/run":
                mission_id = str(data.get("mission_id", "")).strip()
                if not mission_id or len(mission_id) > 64:
                    return self._json({"error": "رقم المهمة غير صالح"}, 400)
                return self._json(_mission_layer(agent).run(mission_id))
            if path == "/api/mission":
                goal = str(data.get("goal", "")).strip()
                if not goal or len(goal) > 8000:
                    return self._json({"error": "الهدف فارغ أو أطول من الحد المسموح"}, 400)
                return self._json(_mission_layer(agent).start(goal))
            if path == "/api/mission/resume":
                mission_id = str(data.get("mission_id", "")).strip()
                if not mission_id or len(mission_id) > 64:
                    return self._json({"error": "رقم المهمة غير صالح"}, 400)
                return self._json(_mission_layer(agent).resume(mission_id))
            if path == "/api/mission/step":
                mission_id = str(data.get("mission_id", "")).strip()
                sid = str(data.get("sid", "")).strip()
                if not mission_id or len(mission_id) > 64 or not sid or len(sid) > 32:
                    return self._json({"error": "رقم المهمة أو الخطوة غير صالح"}, 400)
                return self._json(_mission_layer(agent).step_detail(mission_id, sid))
            if path == "/api/mission/cancel":
                mission_id = str(data.get("mission_id", "")).strip()
                if not mission_id or len(mission_id) > 64:
                    return self._json({"error": "رقم المهمة غير صالح"}, 400)
                return self._json(_mission_layer(agent).cancel(mission_id))
            if path == "/api/arena":
                question = str(data.get("question", "")).strip()
                if not question or len(question) > 8000:
                    return self._json({"error": "السؤال فارغ أو أطول من الحد المسموح"}, 400)
                return self._json(agent.arena.compare(question))
            if path == "/api/push-sub":
                agent.auth.save_push_sub(
                    principal["device_id"],
                    json.dumps(data.get("subscription", {})))
                return self._json({"ok": True,
                                   "note": "اتحفظ الاشتراك؛ الإرسال الفعلي محتاج مفاتيح VAPID — التنبيهات الحالية بالاستطلاع داخل التطبيق."})
            if path == "/api/notifications/ack":
                ids = data.get("ids", [])
                if not isinstance(ids, list) or len(ids) > 500:
                    return self._json({"error": "قائمة التنبيهات غير صالحة"}, 400)
                try:
                    acked = agent.scheduler.acknowledge_notifications(ids)
                except (TypeError, ValueError):
                    return self._json({"error": "معرّفات التنبيهات غير صالحة"}, 400)
                return self._json({"acked": acked})
            if path == "/api/devices/role":
                try:
                    device_id = int(data["device_id"])
                    role = str(data["role"])
                except (KeyError, ValueError, TypeError):
                    return self._json({"error": "معرّف جهاز/دور غير صالح"}, 400)
                if role not in ("owner", "trusted", "readonly"):
                    return self._json({"error": "دور غير معروف"}, 400)
                if device_id == principal["device_id"] and role != "owner":
                    return self._json(
                        {"error": "مينفعش تنزّل دورك بنفسك وتقفل على نفسك"}, 400)
                return self._json({"updated": agent.auth.set_role(device_id, role)})
            if path == "/api/settings/lan":
                # Owner-only (see _OWNER_POST). Enabling plain-HTTP LAN
                # access needs the owner's explicit confirmation in the
                # request itself — the UI confirm dialog alone is not
                # trusted. Applies on restart; never rebinds live.
                enabled = data.get("enabled")
                if not isinstance(enabled, bool):
                    return self._json(
                        {"error": "enabled لازم تكون true أو false"}, 400)
                if enabled and data.get("confirm") is not True:
                    return self._json(
                        {"error": "تفعيل الشبكة المحلية محتاج تأكيد صريح: "
                                  "HTTP غير مشفر على شبكة البيت. أكّد "
                                  "الأول وبعدين فعّل."}, 400)
                try:
                    apply_lan_setting(
                        getattr(cfg, "config_path", "config.toml"), enabled)
                except OSError as exc:
                    return self._json(
                        {"error": f"تعذر حفظ الإعداد: {exc}"}, 500)
                scheme = "https" if self._is_https() else "http"
                status = lan_status(cfg, scheme=scheme)
                if status["restart_required"]:
                    status["message"] = (
                        "اتحفظ الإعداد. عشان يتطبق: اقفل نافذة الوكيل "
                        "السودا وشغّل Start-Agent.bat من جديد، ولو "
                        "ويندوز سأل عن الفايروول اضغط Allow.")
                else:
                    status["message"] = "الإعداد مطبّق بالفعل."
                if status["env_override"]:
                    status["message"] += (
                        " تنبيه: متغير AGENT_HOST مضبوط في البيئة وهيتغلب "
                        "على الإعداد ده بعد إعادة التشغيل.")
                return self._json({"ok": True, **status})
            if path == "/api/settings/models/pull":
                # التنزيل بيمشي على محركنا إحنا، بالـHTTP: مفيش عملية بتتفتح،
                # ومفيش نافذة سودة، والملفات بتنزل في المجلد اللي المحرك بيقرأه.
                from .model_store import models_dir as _mdir
                from .engine import Engine as _Eng, current as _cur
                _root = Path(cfg.package_root())
                _engine = _cur() or _Eng(
                    _root,
                    models=(Path(cfg.models_dir) if cfg.models_dir else None),
                    binary_path=(Path(cfg.engine_path) if cfg.engine_path else None))
                _state = _engine.ensure()
                _MODEL_PULLER.base_url = (_state.get("base_url")
                                          or _engine.base_url)
                _MODEL_PULLER._models_dir = str(_mdir(cfg))
                if not _state.get("running"):
                    return self._json(
                        {"ok": False,
                         "message": "المحرك مش شغال، فمش هينفع ينزّل. جرّب زرار "
                                    "«شغّل المحرك» في الحالة فوق."}, 400)
                r = _MODEL_PULLER.start(str(data.get("model", "")))
                r["where"] = _MODEL_PULLER._models_dir
                return self._json(r, 200 if r["ok"] else 400)
            if path == "/api/settings/tool-exec":
                from .tomlwrite import set_key, write_verified
                value = str(data.get("value", "")).lower()
                if value not in ("auto", "local", "hosted"):
                    return self._json({"error": "اختيار غير معروف"}, 400)
                path_cfg = Path(getattr(cfg, "config_path", "config.toml"))
                text = (path_cfg.read_text(encoding="utf-8")
                        if path_cfg.is_file() else "")
                try:
                    write_verified(path_cfg, set_key(text, "tool_exec", value))
                except OSError as exc:
                    return self._json(
                        {"error": f"تعذر حفظ الإعداد: {exc}"}, 500)
                cfg.tool_exec = value
                return self._json({"ok": True, "value": value,
                                   "message": "اتحفظ — بيطبق من الرسالة الجاية"})
            if path == "/api/settings/models/probe":
                # فحص الموديل: مقفول افتراضياً، وبيتفتح بقرار صريح.
                if not getattr(cfg, "model_probe_enabled", False):
                    return self._json(
                        {"error": "فحص الموديل مقفول. بيتفتح بعد قرارك، "
                                  "ومش بيشتغل من نفسه."}, 409)
                from . import model_probe
                model = str(data.get("model", "") or "").strip()
                if not model:
                    return self._json({"error": "اختار الموديل الأول"}, 400)
                base = str(models_status(cfg).get("engine_url") or "")
                if not base:
                    return self._json(
                        {"error": "المحرك مش شغال، فمفيش حاجة تتفحص"}, 400)
                try:
                    result = model_probe.probe(
                        lambda messages, tools: model_probe.engine_call(
                            base, messages, tools, model=model), model)
                except model_probe.ProbeError as exc:
                    return self._json({"error": str(exc)}, 400)
                model_probe.save(cfg, result)
                return self._json({"ok": result.get("verdict") ==
                                   "بيردّ وبينادي أداة", "probe": result})
            if path == "/api/memory/archive":
                # سقف النمو: أرشفة مش حذف. المالك بس.
                try:
                    days = int(data.get("older_than_days", 365))
                except (TypeError, ValueError):
                    days = 365
                result = agent.memory.archive_facts(older_than_days=max(1, days))
                result["capacity"] = agent.memory.capacity()
                result["message"] = (
                    "اتأرشف %d حقيقة في %s" % (result["archived"], result["path"])
                    if result["archived"] else "مفيش حقائق أقدم من كده")
                return self._json(result)
            if path == "/api/settings/keys":
                # مخزن المفاتيح المشفّر: إضافة/استبدال، حذف بتأكيد، وفحص حقيقي.
                from .keystore import KeystoreError, check_key, store as _keys
                ks = _keys(Path(cfg.package_root()))
                action = str(data.get("action", "")).strip()
                try:
                    if action == "add":
                        item = ks.add(str(data.get("provider", "")),
                                      str(data.get("key", "")),
                                      str(data.get("label", "")))
                        return self._json({"ok": True, "item": item,
                                           "items": ks.items(),
                                           "message": "المفتاح اتخزن مشفّر على الجهاز"})
                    if action == "delete":
                        if not data.get("confirm"):
                            return self._json(
                                {"error": "الحذف محتاج تأكيد صريح"}, 400)
                        gone = ks.remove(str(data.get("id", "")))
                        return self._json({"ok": gone, "items": ks.items(),
                                           "message": "المفتاح اتحذف من الجهاز" if gone else ""},
                                          200 if gone else 404)
                    if action == "check":
                        ident = str(data.get("id", ""))
                        item = next((i for i in ks.items() if i["id"] == ident),
                                    None)
                        if item is None:
                            return self._json({"error": "مفيش مفتاح بالرقم ده"}, 404)
                        pr = next((p for p in cfg.providers
                                   if p.name.lower() == item["provider"].lower()),
                                  None)
                        plain = ks.get(item["provider"])
                        if pr is None or not plain:
                            return self._json(
                                {"error": "المزود ده مش في الإعداد، أو المفتاح مش مقروء"},
                                400)
                        verdict = check_key(pr, plain)
                        updated = ks.set_status(ident, verdict["status"],
                                                verdict["message"])
                        return self._json({"ok": verdict["status"] == "ok",
                                           "item": updated, "items": ks.items(),
                                           "message": verdict["message"]})
                    return self._json({"error": "إجراء غير معروف"}, 400)
                except KeystoreError as exc:
                    return self._json({"error": str(exc)}, 400)
            if path == "/api/settings/engine-pack":
                # حزمة المحرك اللي عنده: ركّبها بدل ما ننزّل ١.٨ جيجا تاني.
                from .engine_pack import find_pack, install_pack
                wanted = str(data.get("path", "")).strip()
                if wanted:
                    cfg.engine_pack_path = wanted
                    result = install_pack(cfg, wanted)
                else:
                    found = find_pack(cfg)
                    if not found["found"]:
                        return self._json(
                            {"ok": False,
                             "message": "مفيش حزمة محرك في الأماكن المعتادة: "
                                        + ", ".join(found["searched"][:4])}, 400)
                    result = install_pack(cfg, found["path"])
                return self._json(result, 200 if result.get("ok") else 400)
            if path == "/api/settings/models-dir":
                # نقل مجلد الموديلات (مثلاً من C على D) — بيحافظ على اللي موجود.
                from .model_store import inventory, relocate
                from .engine import current as current_engine
                target = str(data.get("path", "")).strip()
                if not target:
                    return self._json({"ok": False,
                                       "message": "اكتب مسار المجلد الجديد."}, 400)
                try:
                    r = relocate(cfg, target, engine=current_engine())
                except OSError as exc:
                    return self._json({"ok": False,
                                       "message": f"النقل فشل: {exc}"}, 500)
                r["inventory"] = inventory(cfg.models_dir)
                return self._json(r, 200 if r.get("ok") else 400)
            if path == "/api/selfheal/fix":
                from .selfheal import check_all, fix_by_item
                key = str(data.get("key", ""))
                result = fix_by_item(cfg, Path(cfg.package_root()), key)
                return self._json({**result, "items": check_all(
                    cfg, Path(cfg.package_root()))}, 200 if result.get("ok") else 400)
            if path == "/api/settings/models/scan":
                # فين الموديل على الجهاز؟ بندوّر بدل ما نفترض.
                from .model_store import scan
                return self._json(scan(cfg))
            if path == "/api/settings/models/move-into-app":
                # نقل الموديل جوّه مجلد البرنامج (نقل مش نسخ) — بزرار واحد.
                from .model_store import relocate, scan
                from .engine import current as current_engine
                target = str(Path(cfg.package_root()) / "engine" / "models")
                src = str(data.get("from", "")).strip()
                if src:
                    relocate(cfg, src, engine=None, move=True)
                r = relocate(cfg, target, engine=current_engine(), move=True)
                r["scan"] = scan(cfg)
                return self._json(r, 200 if r.get("ok") else 400)
            if path == "/api/update":
                from . import updater
                action = str(data.get("action", "check"))
                if action == "apply":
                    release = _UPDATE_STATE.get("release") or {}
                    if not release:
                        return self._json(
                            {"ok": False,
                             "message": "اعمل فحص للتحديث الأول."}, 400)
                    root = Path(cfg.package_root())
                    prepared = updater.prepare_apply(cfg, release, root)
                    if not prepared.get("ok"):
                        return self._json(prepared, 400)
                    launched = updater.launch_apply(Path(prepared["script"]))
                    if not launched.get("ok"):
                        return self._json({**prepared, **launched}, 500)
                    # البرنامج لازم يقفل عشان الملف يتستبدل، ثم يفتح لوحده.
                    threading.Timer(1.5, lambda: os._exit(0)).start()
                    return self._json({**prepared, **launched})
                result = updater.check(cfg)
                _UPDATE_STATE["release"] = result if result.get("url") else None
                return self._json(result)
            if path == "/api/settings/models/primary":
                try:
                    r = apply_primary_model(
                        cfg, str(data.get("model", "")),
                        installed_models()["installed"])
                except ValueError as exc:
                    return self._json({"error": str(exc)}, 400)
                except OSError as exc:
                    return self._json({"error": f"تعذر حفظ الإعداد: {exc}"}, 500)
                return self._json(r)
            if path == "/api/pair/qr":
                # مصدر واحد لقيم الربط: الكود + العنوان + رابط wakil:// + الـQR.
                # نفس النداء بيكتب logs/pair.txt، فالملف والـQR ما يختلفوش.
                from . import pairing as _pairing
                try:
                    info = _pairing.start(
                        agent.auth, Path(cfg.package_root()),
                        int(getattr(cfg, "port", 8765)),
                        force_new=bool(data.get("new")))
                except Exception as exc:                 # noqa: BLE001
                    return self._json({"ok": False, "error": str(exc)}, 500)
                status = lan_status(cfg, scheme=("https" if self._is_https() else "http"))
                warning = ""
                if not info.get("uri"):
                    warning = info.get("message", "")
                elif not status["active"]:
                    warning = ("الشبكة المحلية لسه مقفولة — فعّل المفتاح فوق "
                               "وأعد تشغيل الوكيل، وإلا الموبايل مش هيوصل.")
                return self._json({
                    "ok": True, "code": info["code"], "host": info["host"],
                    "kind": info["kind"], "address": info["address"],
                    "uri": info["uri"], "svg": info.get("svg"),
                    "ttl_seconds": 600, "warning": warning,
                    "active": status["active"]})

            if path == "/api/settings/pairing-code":
                # Owner-only: mint a fresh phone pairing code next to the
                # LAN toggle, so Amr never hunts for it elsewhere. Role is
                # always trusted — owner codes stay wizard/CLI-only.
                scheme = "https" if self._is_https() else "http"
                status = lan_status(cfg, scheme=scheme)
                code = agent.auth.new_pairing_code(role="trusted")
                warning = ""
                if not status["active"]:
                    warning = ("الوكيل لسه مش مفتوح على الشبكة المحلية — "
                               "فعّل المفتاح وأعد تشغيل الوكيل الأول، "
                               "وإلا الموبايل مش هيوصل.")
                return self._json({
                    "ok": True, "code": code, "ttl_seconds": 600,
                    "lan_url": status["lan_url"], "active": status["active"],
                    "restart_required": status["restart_required"],
                    "warning": warning})
            if path == "/api/revoke":
                try:
                    device_id = int(data["device_id"])
                except (KeyError, ValueError, TypeError):
                    return self._json({"error": "معرّف الجهاز غير صالح"}, 400)
                return self._json({"revoked": agent.auth.revoke(device_id)})
            return self._json({"error": "not found"}, 404)

        def _method_not_allowed(self):
            if self._guard():
                self._json({"error": "method not allowed"}, 405)

        do_PUT = _method_not_allowed
        do_PATCH = _method_not_allowed
        do_DELETE = _method_not_allowed

    return Handler


def _start_default_model_download(cfg: Config) -> None:
    """الموديل الافتراضي: التطبيق ينزّله بنفسه لو مش موجود، جوه نافذته.

    مش كونسول ومش أمر. التقدم بيظهر في كارت الموديلات، والفشل بيتقال هناك
    كمان. بيتشغّل مرة عند بدء التشغيل، وبيسكت لو المحرك مش شغال.
    """
    if not getattr(cfg, "auto_model_download", True):
        return

    def _work():
        time.sleep(6)
        try:
            status = models_status(cfg)
            if (status.get("pull") or {}).get("running"):
                return
            name = status.get("default_model") or DEFAULT_MODEL
            rows = {r["name"]: r for r in
                    (status.get("installed_detail") or {}).get("models", [])}
            if rows.get(name, {}).get("state") == "كامل":
                return
            engine = status.get("engine") or {}
            if not (engine.get("running") or status.get("ollama_up")):
                # المحرك مش شغال: مفيش تنزيل، ومفيش ادعاء فشل كمان.
                return
            if not status.get("engine_url"):
                return
            _MODEL_PULLER.base_url = status["engine_url"]
            _MODEL_PULLER._models_dir = status.get("models_dir", "")
            _MODEL_PULLER.start(name)
        except Exception:                       # noqa: BLE001 - never block startup
            pass

    threading.Thread(target=_work, daemon=True).start()


def make_server(cfg: Config, agent: Agent,
                desktop_token: str | None = None) -> ThreadingHTTPServer:
    """Build the HTTP(S) server, refusing unsafe network exposure.

    Non-loopback binds require direct TLS (tls_cert_file/tls_key_file) or
    the owner's explicit insecure_lan acknowledgment (review §4.4).
    Terminating TLS at a reverse proxy / Tailscale while binding loopback
    needs neither.
    """
    cert = getattr(cfg, "tls_cert_file", "") or ""
    key = getattr(cfg, "tls_key_file", "") or ""
    if bool(cert) != bool(key):
        raise ValueError("tls_cert_file وtls_key_file لازم يتحددوا معاً.")
    if not _is_loopback(cfg.host) and not cert \
            and not getattr(cfg, "insecure_lan", False):
        raise ValueError(
            "رفض التشغيل: host غير loopback من غير TLS. فعّل "
            "tls_cert_file/tls_key_file، أو اشتغل ورا reverse proxy/"
            "Tailscale على loopback، أو أكّد صراحةً بـ insecure_lan=true "
            "لو فاهم إن HTTP مكشوف على الشبكة.")
    try:
        server = ThreadingHTTPServer((cfg.host, cfg.port),
                                     make_handler(agent, desktop_token))
    except OSError as exc:
        # المنفذ مشغول = الحالة اليومية (التطبيق فاتح مرتين)، وكانت بتطلع
        # traceback إنجليزي خام. الرسالة تقول اللي حصل وإيه اللي يتعمل.
        busy = getattr(exc, "errno", None) in (errno.EADDRINUSE, getattr(errno, "WSAEADDRINUSE", -1))
        if busy:
            raise ValueError(
                f"المنفذ {cfg.port} مشغول — فيه نسخة تانية من وكيلي شغالة؟ "
                "اقفلها أو غيّر المنفذ من الإعدادات.") from exc
        raise ValueError(
            f"مش قادر أفتح المنفذ {cfg.port} على {cfg.host}: {exc}") from exc
    _start_default_model_download(cfg)
    server.daemon_threads = True
    server._is_tls = bool(cert)
    if cert:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        try:
            context.load_cert_chain(certfile=cert, keyfile=key)
        except (OSError, ssl.SSLError) as exc:
            server.server_close()
            raise ValueError(f"تعذر تحميل شهادة TLS: {exc}") from exc
        server.socket = context.wrap_socket(server.socket, server_side=True)
    return server


def serve(cfg: Config) -> None:
    agent = Agent(cfg)
    try:
        server = make_server(cfg, agent)
    except ValueError as exc:
        agent.close()
        raise SystemExit(str(exc)) from exc
    scheme = "https" if getattr(server, "_is_tls", False) else "http"
    try:
        agent.scheduler.start_thread()
        print(f"وكيل عمرو شغال على {scheme}://{cfg.host}:{cfg.port} — Ctrl+C للإيقاف")
        if not _is_loopback(cfg.host):
            if scheme == "https":
                print("المنفذ ظاهر على الشبكة بـHTTPS؛ الأجهزة لازم تقترن قبل الاستخدام.")
            else:
                print("تنبيه أمان: insecure_lan مفعّل — HTTP مكشوف على الشبكة "
                      "المحلية. الأفضل Tailscale أو TLS؛ ما تنشرش المنفذ على الإنترنت.")
        server.serve_forever()
    except KeyboardInterrupt:
        print("اتوقف.")
    finally:
        server.shutdown()
        server.server_close()
        agent.close()
