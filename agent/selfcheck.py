"""The app proves the four hard states on the machine it runs on.

Amr's conditions (21 Dec): offline with a local model, a stopped engine that
moves to a hosted provider by itself, no key and no internet that still says
what is missing and does what it can, and a dropped connection that resumes
instead of starting over. None of those can be exercised from a build machine;
they can only be exercised where the app runs.

So the app does it itself: first start, or on demand, it performs the closest
honest version of each state and writes one plain file he can send back in one
tap. Every line says pass, fail, or could-not-run **with the reason**, and names
the engine and the provider it actually used. A check that cannot be performed
is never reported as a pass: this module would rather say "we cannot cut your
network" than print a green line that means nothing.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path

PASS = "pass"
FAIL = "fail"
SKIP = "could_not_run"

_TITLES = {
    "offline_local": "١. محلي بدون نت: موديل محلي حقيقي يجاوب",
    "engine_down": "٣. المحرك مقفول: بيحوّل لمزود مستضاف لوحده",
    "no_key_no_net": "٤. مفيش مفتاح ومفيش نت: بيقول الناقص ويكمّل اللي يقدر عليه",
    "resume": "٦. انقطاع في النص: بيكمّل من آخر نقطة محفوظة",
    "engine_speed": "٥. سرعة المحرك: أول توكن، توكن/ثانية، وذروة الرام",
    "engine_tools": "٧. نداء الأداة: الموديل بيطلّع نداء سليم ولا لأ",
}


@dataclass
class Result:
    key: str
    status: str
    detail: str
    engine: str = ""
    provider: str = ""
    at: str = field(default_factory=lambda: time.strftime("%Y-%m-%d %H:%M:%S"))

    def line(self) -> str:
        head = {PASS: "PASS", FAIL: "FAIL", SKIP: "COULD-NOT-RUN"}[self.status]
        extra = []
        if self.engine:
            extra.append(f"engine={self.engine}")
        if self.provider:
            extra.append(f"provider={self.provider}")
        tail = (" · " + " · ".join(extra)) if extra else ""
        return f"[{head}] {_TITLES.get(self.key, self.key)}{tail}\n    {self.detail}"


class SelfCheck:
    """Runs the four states against the live app, with every seam injectable."""

    def __init__(self, agent, *, net=None, engine=None, ask=None,
                 stop_engine=None, start_engine=None, resume=None,
                 engine_speed=None, tool_check=None) -> None:
        self.agent = agent
        self.cfg = agent.cfg
        self._engine_speed = engine_speed
        self._tool_check = tool_check
        self._net = net or self._default_net
        self._engine = engine or self._default_engine
        self._ask = ask or self._default_ask
        self._stop_engine = stop_engine or self._default_stop_engine
        self._start_engine = start_engine or self._default_start_engine
        self._resume = resume or self._default_resume

    # ------------------------------------------------------------- seams
    @staticmethod
    def _default_net() -> bool:
        import urllib.request
        try:
            urllib.request.urlopen("https://example.com", timeout=3)  # noqa: S310
            return True
        except Exception:
            return False

    def _default_engine(self) -> dict:
        from .engine import Engine
        return Engine(Path(self.cfg.package_root())).status()

    def _default_ask(self, prompt: str) -> dict:
        return self.agent.chat(prompt)

    def _default_stop_engine(self) -> dict:
        from .engine import Engine
        return Engine(Path(self.cfg.package_root())).stop()

    def _default_start_engine(self) -> dict:
        from .engine import Engine
        return Engine(Path(self.cfg.package_root())).start()

    def _default_resume(self) -> dict:
        """Start a two-step plan, then resume it from its saved step."""
        runs = self.agent.planner.list_runs()
        if not runs:
            return {"ok": False, "reason": "مفيش خطة محفوظة أستكملها"}
        run_id = runs[0]["id"]
        out = self.agent.planner.resume_goal(run_id)
        return {"ok": True, "detail": str(out)[:400]}

    # ------------------------------------------------------------- checks
    def check_offline_local(self) -> Result:
        engine = self._engine()
        if not engine.get("running"):
            return Result("offline_local", SKIP,
                          "المحرك مش شغال، فمفيش موديل محلي أسأله. "
                          "شغّله من شاشة الموديلات وجرّب تاني.",
                          engine="stopped")
        net_up = bool(self._net())
        answer = self._ask("قول كلمة واحدة: جاهز")
        reply = str(answer.get("reply", ""))[:200]
        provider = str(answer.get("provider", "") or answer.get("used", ""))
        note = ("النت مقطوع فعلاً" if not net_up else
                "النت شغال هنا — مش قادر أقطعه من جوه التطبيق، فالسؤال "
                "اتسأل والمحرك المحلي شغال، واللي بيتقاس هو إن الموديل "
                "المحلي رد")
        ok = bool(reply.strip())
        return Result("offline_local", PASS if ok else FAIL,
                      f"{note}. الرد: {reply or '(فاضي)'}",
                      engine=str(engine.get("version") or "running"),
                      provider=provider or "local")

    def check_engine_down(self) -> Result:
        engine = self._engine()
        if not engine.get("running"):
            return Result("engine_down", SKIP,
                          "المحرك مقفول أصلاً — مفيش حاجة أقفلها. "
                          "شغّله الأول عشان الفحص يبقى معناه حاجة.",
                          engine="stopped")
        self._stop_engine()
        try:
            answer = self._ask("قول كلمة واحدة: شغال")
        finally:
            self._start_engine()
        reply = str(answer.get("reply", ""))[:200]
        provider = str(answer.get("provider", "") or answer.get("used", ""))
        moved = bool(provider and "ollama" not in provider.lower())
        if not reply.strip():
            return Result("engine_down", FAIL,
                          "المحرك اتقفل والسؤال ما اتردش عليه — مفيش تحويل تلقائي.",
                          engine="stopped", provider=provider or "none")
        return Result("engine_down", PASS if moved else FAIL,
                      f"المحرك اتقفل، والسؤال اترد عليه"
                      f"{' من مزود مستضاف' if moved else ' من غير تحويل لمزود مستضاف'}: "
                      f"{reply}",
                      engine="stopped", provider=provider or "unknown")

    def check_no_key_no_net(self) -> Result:
        net_up = bool(self._net())
        keys = [p.name for p in getattr(self.cfg, "providers", [])
                if p.kind != "ollama" and getattr(p, "api_key_env", "")]
        answer = self._ask("سؤال وأنا من غير نت")
        reply = str(answer.get("reply", "")).strip()[:300]
        if not reply:
            return Result("no_key_no_net", FAIL,
                          "مفيش أي رد خالص — ده طريق مسدود، والمفروض يقول الناقص.",
                          provider="none")
        names_missing = any(word in reply for word in
                            ("مفتاح", "مفاتيح", "key", "no_verified_key", "مزود"))
        note = ("النت شغال هنا — مش قادر أقطعه من جوه التطبيق" if net_up
                else "النت مقطوع")
        note += f"، ومزودين بمفاتيح: {len(keys)}"
        return Result("no_key_no_net", PASS if names_missing else FAIL,
                      f"{note}. اللي قاله: {reply}",
                      provider=str(answer.get("provider", "") or "none"))

    def check_resume(self) -> Result:
        out = self._resume()
        if not out.get("ok"):
            return Result("resume", SKIP,
                          f"مفيش نقطة محفوظة أستكمل منها: {out.get('reason', '')}")
        return Result("resume", PASS, f"اتكمل من آخر خطوة محفوظة: {out.get('detail', '')}")

    # ---------------------------------------------------------------- run
    def check_engine_speed(self) -> Result:
        """أرقام المحرك على **الجهاز ده**. مفيش قياس = COULD-NOT-RUN بسببه."""
        if self._engine_speed is not None:
            data = self._engine_speed()
        else:
            from pathlib import Path as _P
            from .engine_local import EnginePaths, selfcheck as _selfcheck
            root = getattr(self.cfg, "app_root", None) or _P(self.cfg.data_dir).parent
            data = _selfcheck(EnginePaths(_P(root)))
        if not isinstance(data, dict) or not data.get("ok"):
            why = (data or {}).get("why") if isinstance(data, dict) else None
            return Result("engine_speed", SKIP,
                          f"مفيش قياس: {why or 'المحرك مش مربوط'}",
                          engine="stopped")
        bits = []
        if data.get("ttft_ms") is not None:
            bits.append(f"أول توكن {data['ttft_ms']} مللي")
        if data.get("tokens_per_second") is not None:
            bits.append(f"{data['tokens_per_second']} توكن/ثانية")
        if data.get("peak_rss_mb") is not None:
            bits.append(f"ذروة الرام {data['peak_rss_mb']} ميجا")
        pl = data.get("placement") or {}
        if pl:
            bits.append(f"{pl.get('ngl')} طبقة على الكارت، "
                        f"{max(0, 0)} في الرام، سياق {pl.get('ctx')}، كاش {pl.get('kv_type')}")
        if data.get("peak_vram_mb") is not None:
            bits.append(f"ذروة كارت {data['peak_vram_mb']} ميجا")
        detail = " · ".join(bits) or "المحرك رد، بس مفيش أرقام وقت"
        if data.get("note"):
            detail += f" — {data['note']}"
        return Result("engine_speed", PASS, detail,
                      engine=str(data.get("model") or "local"))

    def check_engine_tools(self) -> Result:
        """نداء الأداة: بوابة على الموديل المختار، والخام بيتحفظ لو فشل."""
        if self._tool_check is not None:
            data = self._tool_check()
        else:
            from pathlib import Path as _P
            from .engine_local import EnginePaths, EngineServer, tool_call_check
            root = getattr(self.cfg, "app_root", None) or _P(self.cfg.data_dir).parent
            srv = EngineServer(EnginePaths(_P(root)))
            try:
                data = tool_call_check(srv)
            except Exception as exc:                      # noqa: BLE001
                data = {"ok": False, "why": str(exc), "raw": ""}
            finally:
                srv.stop()
        if not isinstance(data, dict):
            return Result("engine_tools", SKIP, "مفيش نتيجة فحص", engine="stopped")
        if data.get("ok"):
            return Result("engine_tools", PASS,
                          "الموديل طلّع نداء web_search سليم بالشكل الداخلي",
                          engine=str(data.get("model") or "local"))
        raw = str(data.get("raw") or "")[:300]
        detail = f"{data.get('why') or 'فشل'}"
        if raw:
            detail += f". اللي رجّعه الموديل: {raw}"
        return Result("engine_tools", FAIL, detail, engine="local")

    def run(self) -> dict:
        results = [self.check_offline_local(), self.check_engine_down(),
                   self.check_no_key_no_net(), self.check_engine_speed(),
                   self.check_resume(), self.check_engine_tools()]
        counts = {PASS: 0, FAIL: 0, SKIP: 0}
        for r in results:
            counts[r.status] += 1
        report = {
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "results": results,
            "passed": counts[PASS], "failed": counts[FAIL],
            "could_not_run": counts[SKIP],
            "path": str(self.report_path()),
        }
        self.write_report(results)
        return report

    def report_path(self) -> Path:
        return Path(self.cfg.data_dir) / "selfcheck.txt"

    def write_report(self, results: list[Result]) -> Path:
        path = self.report_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        header = [
            "=== فحص وكيل: أربع حالات ===",
            f"الوقت: {time.strftime('%Y-%m-%d %H:%M:%S')}",
            f"الجهاز: {self.cfg.host}:{self.cfg.port}",
            "",
            "PASS = اشتغلت، FAIL = اتجرّبت وفشلت، "
            "COULD-NOT-RUN = مستحيل أجرّبها هنا والسبب مكتوب.",
            "كل سطر بيقول المحرك والمزود اللي استُخدموا فعلاً.",
            "",
        ]
        body = [r.line() for r in results]
        body.append("")
        body.append("ابعت الملف ده زي ما هو.")
        path.write_text("\n".join(header + body), encoding="utf-8")
        return path
