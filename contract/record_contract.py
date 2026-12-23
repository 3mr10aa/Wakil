"""يسجّل عقد الموافقة من تشغيل حقيقي على السيرفر (مش كتابة بالإيد).

1. يرفع سيرفر حقيقي على منفذ محلي (نفس `make_handler` الإنتاجي).
2. اقتران مالك ⇒ كوكي جلسة.
3. ينشئ موافقات حقيقية بأدوات حقيقية على مجلد مؤقت.
4. يرمي الحالات بالحرف ويسجّل كود الحالة والجسم الفعليين.
5. يكتب `approval-contract.json`، وبعدها يعيد تشغيل الفحص على نفس السيرفر الحي.

    python contract/record_contract.py
"""
from __future__ import annotations

import http.client
import json
import sys
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "contract"))

from agent.config import Config, ProviderCfg          # noqa: E402
from agent.loop import Agent                           # noqa: E402
from agent.providers import Router                     # noqa: E402
from agent.server import make_handler                  # noqa: E402
from agent import __version__                          # noqa: E402
import contract_check                                  # noqa: E402

CONFIRM_LINE = "أوافق على التنفيذ"


def build_agent(tmp: str) -> Agent:
    cfg = Config(data_dir=Path(tmp) / "data", workspace_dirs=[Path(tmp) / "ws"])
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.workspace_dirs[0].mkdir(parents=True, exist_ok=True)
    cfg.skills_dir = str(Path(tmp) / "skills")
    cfg.config_path = str(Path(tmp) / "config.toml")
    Path(cfg.skills_dir).mkdir(parents=True, exist_ok=True)
    Path(cfg.config_path).write_text('[agent]\n\n[routes]\nchat = "mock"\n', encoding="utf-8")
    cfg.providers = [ProviderCfg("mock", "http://mock/v1", "m")]
    return Agent(cfg, router=Router(cfg, transport=lambda *_: "تم"))


class Live:
    def __init__(self, tmp: str):
        self.agent = build_agent(tmp)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.agent))
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.port}"
        self.cookie = ""
        self.cookie = self._session()

    def _session(self):
        code = self.agent.auth.new_pairing_code(role="owner")
        status, headers, body = self.req("POST", "/api/pair",
                                         {"code": code, "name": "web", "web": True})
        assert status == 200, body
        return headers["Set-Cookie"].split(";")[0]

    def req(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        headers = {}
        if self.cookie:
            headers["Cookie"] = self.cookie
        payload = None
        if body is not None:
            payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", "replace")
        out = (resp.status, dict(resp.getheaders()), raw)
        conn.close()
        return out

    def close(self):
        self.server.shutdown(); self.server.server_close(); self.agent.close()


def record(live, name, tool, args, body, needs_approval=True, method="POST",
           path="/api/approve", note=""):
    if needs_approval:
        aid = live.agent.actions.request_approval(
            f"contract:{name}:{int(time.time()*1000)}", tool, args)
        body = dict(body); body["id"] = aid
    status, _, raw = live.req(method, path, body)
    try:
        parsed = json.loads(raw or "{}")
    except ValueError:
        parsed = {"_raw": raw}
    case = {"name": name, "note": note,
            "request": {"method": method, "path": path, "body": body},
            "response": {"status": status, "body": parsed},
            "needs_approval": needs_approval}
    print(f"  سجّلت {name}: {status} {json.dumps(parsed, ensure_ascii=False)[:110]}")
    return case


def main() -> int:
    tmp = tempfile.mkdtemp()
    ws = Path(tmp) / "ws"; ws.mkdir(parents=True, exist_ok=True)
    (ws / "a.txt").write_text("محتوى", encoding="utf-8")
    live = Live(tmp)
    cases = []
    print("تسجيل الحالات على سيرفر حقيقي:")
    cases.append(record(live, "typed_missing_line", "move_file",
                        {"source": "a.txt", "destination": "sorted/a.txt"}, {},
                        note="typed + فعل HIGH والسطر ناقص ⇒ ٤٠٠ والطلب يفضل pending"))
    cases.append(record(live, "typed_wrong_line", "move_file",
                        {"source": "a.txt", "destination": "sorted2/a.txt"},
                        {"confirm_text": "تمام يا باشا"},
                        note="typed والسطر غلط ⇒ ٤٠٠"))
    c3 = record(live, "typed_correct_line", "move_file",
                {"source": "a.txt", "destination": "sorted3/a.txt"},
                {"confirm_text": CONFIRM_LINE},
                note="typed والسطر صح ⇒ ٢٠٠ والفعل يتنفذ مرة واحدة")
    rows = [r for r in live.agent.actions.trace(limit=50)
            if r.get("tool") == "move_file" and str(r.get("status")) == "succeeded"]
    c3["assertions"] = {"executed_rows": len(rows),
                        "file_moved": (ws / "sorted3" / "a.txt").exists(),
                        "source_gone": not (ws / "a.txt").exists()}
    cases.append(c3)
    cases.append(record(live, "tap_without_line", "write_file",
                        {"path": "tap.md", "content": "نص"}, {},
                        note="tap (متوسط) بلا سطر ⇒ ٢٠٠"))
    cases.append(record(live, "none_without_line", "list_files", {"path": "."}, {},
                        note="none (منخفض) بلا سطر ⇒ ٢٠٠"))
    cases.append(record(live, "missing_id", "", {}, {"id": 999999},
                        needs_approval=False, note="id مش موجود ⇒ ٤٠٤"))

    live.agent.actions.request_approval("contract:shape:1", "move_file",
                                        {"source": "b.txt", "destination": "b2.txt"})
    status, _, raw = live.req("GET", "/api/approvals")
    shape = json.loads(raw or "{}")
    item = (shape.get("pending") or [{}])[0]
    cases.append({"name": "approvals_item_shape",
                  "note": "الشكل الحقيقي لعنصر الموافقة القائم",
                  "request": {"method": "GET", "path": "/api/approvals", "body": None},
                  "response": {"status": status, "body": shape},
                  "expect_item_keys": sorted(item),
                  "needs_approval": False})
    print("  سجّلت approvals_item_shape:", sorted(item))

    contract = {"_meta": {"recorded_from": "live server run of contract/record_contract.py",
                          "server_version": __version__,
                          "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                          "confirm_line": CONFIRM_LINE,
                          "comparison": {"status": "exact", "body_keys": "exact set",
                                         "confirm/confirm_text": "exact value",
                                         "error": "presence only (wording is free)",
                                         "ids": "server-specific: pass --approvals or --id-map"}},
                "cases": cases}
    out = Path(__file__).with_name("approval-contract.json")
    out.write_text(json.dumps(contract, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nاتكتب: {out} ({len(cases)} حالة)")

    print("\nإعادة تشغيل الفحص على نفس السيرفر الحي:")
    fresh = {}
    for name, tool, args in (
            ("typed_missing_line", "move_file", {"source": "c1.txt", "destination": "x1.txt"}),
            ("typed_wrong_line", "move_file", {"source": "c2.txt", "destination": "x2.txt"}),
            ("typed_correct_line", "move_file", {"source": "c3.txt", "destination": "x3.txt"}),
            ("tap_without_line", "write_file", {"path": "tap2.md", "content": "ن"}),
            ("none_without_line", "list_files", {"path": "."})):
        if tool == "move_file":
            (ws / args["source"]).write_text("x", encoding="utf-8")
        fresh[name] = live.agent.actions.request_approval(
            f"check:{name}:{time.time()}", tool, args)
    result = contract_check.run(live.base, contract, cookie=live.cookie, id_map=fresh)
    Path(Path(__file__).with_name("contract-check-result.json")).write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    live.close()
    return 0 if result["passed"] == result["checked"] else 1


if __name__ == "__main__":
    sys.exit(main())
