"""Run the app's own server on the LAN address + mint a pairing code, for a
real end-to-end pairing test (desktop side local, phone side over the LAN IP).
"""
import os, sys
import tomli
sys.modules.setdefault("tomllib", tomli)

ROOT = "/workspace/wakil/wakil-0.0.4"
sys.path.insert(0, ROOT)
os.chdir(ROOT)

from agent.config import Config
from agent.loop import Agent
from agent.server import make_server
from agent.lan import detect_lan_ip
from agent import pairing

cfg = Config.load(os.path.join(ROOT, "config.toml"))
cfg.host = "0.0.0.0"
cfg.insecure_lan = True
agent = Agent(cfg)
server = make_server(cfg, agent, desktop_token="e2e-token")
info = pairing.start(agent.auth, ROOT, int(cfg.port))
ip = detect_lan_ip()
print("LAN_IP=%s PORT=%s" % (ip, cfg.port), flush=True)
print("URI=%s" % info["uri"], flush=True)
print("CODE=%s" % info["code"], flush=True)
open("/tmp/qr_svg.svg", "w", encoding="utf-8").write(info["svg"] or "")
open("/tmp/pair_expected.txt", "w", encoding="utf-8").write(
    "%s\n%s\n%s\n" % (info["uri"], info["code"], info["host"]))
server.serve_forever()
