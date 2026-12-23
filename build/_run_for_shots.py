"""Run the app's own server locally so the UI can be screenshotted from it.

This is the real server (agent/server.py) serving the real UI string, with a
desktop token, on 127.0.0.1:8765 — not a mock. Python here is 3.10 and has no
tomllib, so tomli stands in for it (the frozen app uses 3.12).
"""
import sys, types, os
import tomli
sys.modules.setdefault("tomllib", tomli)

ROOT = "/workspace/wakil/wakil-0.0.4"
sys.path.insert(0, ROOT)
os.chdir(ROOT)

from agent.config import Config
from agent.loop import Agent
from agent.server import make_server

cfg = Config.load(os.path.join(ROOT, "config.toml"))
print("host", cfg.host, "port", cfg.port, flush=True)
agent = Agent(cfg)
server = make_server(cfg, agent, desktop_token="shot-token")
print("READY http://127.0.0.1:%d/desktop?t=shot-token" % cfg.port, flush=True)
server.serve_forever()
