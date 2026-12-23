"""v1.0.6 model download options: catalog, pull command, switch."""
import pathlib, tempfile, unittest
from agent.config import Config, ProviderCfg
from agent.models_catalog import (BALANCED_MODEL, CATALOG, OPEN_MODEL,
    ModelPuller, apply_primary_model, models_status, pull_command)
from agent import wizard
ROOT = pathlib.Path(__file__).resolve().parents[1]

class Catalog(unittest.TestCase):
    def test_entries_sizes_roles(self):
        by = {m["name"]: m for m in CATALOG}
        self.assertEqual(by[BALANCED_MODEL]["role"], "balanced")
        self.assertEqual(by[OPEN_MODEL]["role"], "open_heavy")
        self.assertIn("qwen2.5:3b", by); self.assertIn("nomic-embed-text", by)
        self.assertGreater(by[OPEN_MODEL]["size_gb"], by[BALANCED_MODEL]["size_gb"])
        self.assertFalse(by["nomic-embed-text"]["primary"])
    def test_pull_command_catalog_only(self):
        self.assertEqual(pull_command(OPEN_MODEL), ["ollama","pull",OPEN_MODEL])
        with self.assertRaises(ValueError): pull_command("evil; rm -rf /")
    def test_puller_rejects_unknown_and_runs_catalog(self):
        # 0.0.1: the pull goes through our own engine over HTTP — no subprocess,
        # so no console window and the files land in the folder the engine reads.
        import io, json
        seen=[]
        class Resp(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self,*a): return False
        def opener(request, timeout=0):
            seen.append(json.loads(request.data.decode())["name"])
            return Resp(b'{"status":"success"}\n')
        p=ModelPuller(base_url="http://127.0.0.1:11502", opener=opener)
        self.assertFalse(p.start("nope")["ok"])
        self.assertTrue(p.start(BALANCED_MODEL)["ok"])
        import time
        for _ in range(50):
            if p.state["done"]: break
            time.sleep(0.02)
        self.assertEqual(seen,[BALANCED_MODEL]); self.assertTrue(p.state["ok"])
    def test_status_installed_primary_hardware(self):
        cfg=Config(); cfg.providers=[ProviderCfg(name="ollama",base_url="x",model="qwen2.5:3b",kind="ollama")]
        st=models_status(cfg, fetch=lambda u:{"models":[{"name":"qwen3:4b"},{"name":"qwen2.5:3b"}]})
        self.assertTrue(st["ollama_up"]); self.assertIn("P2000", st["hardware_ar"])
        by={m["name"]:m for m in st["catalog"]}
        self.assertTrue(by[BALANCED_MODEL]["installed"])
        self.assertTrue(by["qwen2.5:3b"]["is_primary"])
        self.assertFalse(by[OPEN_MODEL]["installed"])
    def test_switch_persists_live_and_router_fallback(self):
        with tempfile.TemporaryDirectory() as d:
            cfgp=pathlib.Path(d)/"config.toml"
            cfgp.write_text('[[providers]]\nname="ollama"\nmodel="qwen2.5:3b"\n',encoding="utf-8")
            cfg=Config(); cfg.config_path=str(cfgp)
            cfg.providers=[ProviderCfg(name="ollama",base_url="http://localhost:11434/v1",model="qwen2.5:3b",kind="ollama")]
            r=apply_primary_model(cfg, OPEN_MODEL, installed=[OPEN_MODEL, BALANCED_MODEL])
            self.assertEqual(cfg.providers[0].model, OPEN_MODEL)
            self.assertIn(f'model="{OPEN_MODEL}"', cfgp.read_text(encoding="utf-8"))
            self.assertIn(BALANCED_MODEL, r["providers"])  # router fallback
            with self.assertRaises(ValueError):
                apply_primary_model(cfg, "nomic-embed-text")
    def test_wizard_and_settings_offer_options(self):
        self.assertIn(OPEN_MODEL, wizard.MODEL_CHOICES)
        self.assertEqual(wizard.RECOMMENDED_MODEL, BALANCED_MODEL)
        srv=(ROOT/"agent/server.py").read_text(encoding="utf-8")
        for frag in ("/api/settings/models/pull","/api/settings/models/primary","الموديلات المحلية"):
            self.assertIn(frag, srv)
if __name__=="__main__": unittest.main()
