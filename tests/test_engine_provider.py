"""المحرك المدمج كمزوّد واحد: نفس الواجهة، ومفيش تغيير فوقه."""
import tempfile
import unittest
from pathlib import Path

from agent.config import Config, ProviderCfg
from agent.providers import Router


class FakeEngine:
    def __init__(self):
        self.calls = []

    def chat(self, messages, tools=None, **kw):
        self.calls.append({"messages": messages, "tools": tools})
        return {"content": "رد من المحرك المدمج",
                "tool_calls": [{"id": "call_0", "type": "function",
                                "function": {"name": "web_search",
                                             "arguments": '{"q": "x"}'}}]}


def cfg(tmp):
    c = Config(data_dir=Path(tmp) / "data", workspace_dirs=[Path(tmp) / "ws"])
    c.data_dir.mkdir(parents=True, exist_ok=True)
    c.workspace_dirs[0].mkdir(parents=True, exist_ok=True)
    c.providers = [ProviderCfg("local", "embedded://in-process", "m", kind="embedded")]
    return c


class EmbeddedProviderTests(unittest.TestCase):
    def test_tools_path_returns_internal_shape(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = cfg(tmp)
            r = Router(c)
            fake = FakeEngine()
            r._embedded_engine = fake
            out = r.chat_tools([{"role": "user", "content": "ابحث"}],
                               [{"type": "function", "function": {"name": "web_search"}}])
            self.assertEqual(out["content"], "رد من المحرك المدمج")
            self.assertEqual(out["tool_calls"][0]["function"]["name"], "web_search")
            self.assertEqual(len(fake.calls), 1)

    def test_plain_chat_uses_the_same_engine(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = cfg(tmp)
            r = Router(c)
            r._embedded_engine = FakeEngine()
            self.assertEqual(r.chat([{"role": "user", "content": "أهلاً"}]).strip()[:20],
                             "رد من المحرك المدمج"[:20])

    def test_no_engine_says_why(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = cfg(tmp)
            r = Router(c)
            with self.assertRaises(Exception) as ctx:
                r.chat([{"role": "user", "content": "hi"}])
            self.assertIn("llama", str(ctx.exception).lower())


if __name__ == "__main__":
    unittest.main()
