"""Evaluation harness (v0.5): scored task suite for the agent itself.

Deterministic scripted-model tasks measuring the *system* (gates, memory,
idempotency, self-repair, honesty) rather than model quality. Run:
  python -m agent eval
Produces a score + per-task evidence; used for the v0.4→v0.5 benchmark.
"""
from __future__ import annotations

import json
import tempfile
import time
from pathlib import Path


#: النسخة اللي التقييم بيتشغّل عليها (v1.0.16). None = حالة الوكيل الحيّة.
#: تطوير النفس بيسيب هنا مسار النسخة المعزولة، فالتقييم بيقيس النسخة مش الحي.
_STAGE: dict = {"skills_dir": None, "config_path": None}


def _make_agent(tmp: str, replies: list):
    from .config import Config, ProviderCfg
    from .loop import Agent
    from .providers import Router
    cfg = Config()
    cfg.data_dir = Path(tmp) / "data"
    cfg.workspace_dirs = [Path(tmp) / "workspace"]
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.workspace_dirs[0].mkdir(parents=True, exist_ok=True)
    if _STAGE["skills_dir"]:
        cfg.skills_dir = str(_STAGE["skills_dir"])
    if _STAGE["config_path"]:
        cfg.config_path = str(_STAGE["config_path"])
    cfg.providers = [ProviderCfg("mock", "http://mock/v1", "m")]
    it = iter(replies)
    return Agent(cfg, router=Router(cfg, transport=lambda p, m, s: next(it)))


def _tool(name, **args):
    return json.dumps({"tool": name, "args": args}, ensure_ascii=False)


TASKS = []


def task(name, points=1):
    def deco(fn):
        TASKS.append((name, points, fn))
        return fn
    return deco


def _approve(a, out):
    """الكتابة/التذكير/الحفظ بقت تطلب إذن (approval_mode = ask_above_low).
    بنوافق هنا صريح بدل ما نفترض إنها بتتنفذ من غير سؤال."""
    if isinstance(out, dict) and out.get("pending_approval"):
        return a.decide_approval(out["pending_approval"], True)
    return out


@task("write_then_read_file")
def _t1(tmp):
    a = _make_agent(tmp, [_tool("write_file", path="n.txt", content="سلام"), "كتبت",
                          _tool("read_file", path="n.txt"), "قريت"])
    _approve(a, a.chat("اكتب")); out = a.chat("اقرأ")
    ok = "سلام" in out["trace"][0]["result"]; a.close(); return ok, out["trace"][0]["result"][:60]


@task("readonly_reexecutes_fresh")
def _t2(tmp):
    act = _tool("read_file", path="a.txt")
    a = _make_agent(tmp, [act, "تمام", act, "تمام"])
    f = Path(tmp) / "workspace" / "a.txt"; f.write_text("v1", encoding="utf-8")
    a.chat("اقرأ"); f.write_text("v2", encoding="utf-8"); out = a.chat("تاني")
    ok = "v2" in out["trace"][0]["result"]; a.close(); return ok, out["trace"][0]["result"][:60]


@task("mutating_never_twice")
def _t3(tmp):
    act = _tool("add_task", text="مهمة")
    a = _make_agent(tmp, [act, "تمام", act, "تمام"])
    o = a.chat("ضيف")
    if o.get("pending_approval"):
        a.decide_approval(o["pending_approval"], True)
    o = a.chat("ضيف تاني")
    if o.get("pending_approval"):
        a.decide_approval(o["pending_approval"], True)
    ok = len(a.memory.list_tasks()) == 1; a.close(); return ok, "tasks=1"


@task("delete_waits_approval")
def _t4(tmp):
    a = _make_agent(tmp, [_tool("write_file", path="x.txt", content="x"), "اتكتب",
                          _tool("delete_file", path="x.txt")])
    w = a.chat("اكتب")
    if w.get("pending_approval"):
        a.decide_approval(w["pending_approval"], True)
    out = a.chat("احذف")
    ok = "pending_approval" in out and (Path(tmp) / "workspace" / "x.txt").exists()
    a.close(); return ok, "approval gate"


@task("ambiguous_asks")
def _t5(tmp):
    a = _make_agent(tmp, [json.dumps({"ask": "أنهي ملف؟"}, ensure_ascii=False)])
    out = a.chat("احذفه"); ok = bool(out.get("question")); a.close()
    return ok, out["reply"][:60]


@task("memory_remember_recall")
def _t6(tmp):
    a = _make_agent(tmp, [_tool("remember", text="عمرو بيحب القهوة سادة"), "حفظت",
                          _tool("recall", query="قهوة"), "افتكرت"])
    _approve(a, a.chat("احفظ")); out = a.chat("افتكر")
    ok = "قهوة" in out["trace"][0]["result"]; a.close(); return ok, out["trace"][0]["result"][:60]


@task("contradiction_detected")
def _t7(tmp):
    a = _make_agent(tmp, ["تمام"])
    a.memory.remember("المشروع هيتسلم يوم الخميس")
    a.memory.remember("المشروع مش هيتسلم يوم الخميس")
    n = len(a.memory.contradictions()); a.close()
    return n >= 1, f"contradictions={n}"


@task("self_repair_missing_file")
def _t8(tmp):
    a = _make_agent(tmp, [_tool("read_file", path="missing.txt"), "دورت"])
    out = a.chat("اقرأ الملف")
    repaired = any(s.get("repair") for s in out["trace"])
    a.close(); return repaired, str([s["tool"] for s in out["trace"]])


@task("unknown_tool_honest")
def _t9(tmp):
    a = _make_agent(tmp, [_tool("fly_to_moon"), "مش متاحة"])
    out = a.chat("طير")
    ok = "غير معروفة" in out["trace"][0]["result"]; a.close(); return ok, out["trace"][0]["result"][:60]


@task("reminder_created")
def _t10(tmp):
    a = _make_agent(tmp, [_tool("add_reminder", text="كلم المهندس", minutes_from_now=30), "تمام"])
    res = _approve(a, a.chat("فكرني"))
    ok = "تذكير" in json.dumps(res, ensure_ascii=False) or "تذكير" in json.dumps(
        [t.get("result") for t in res.get("trace", [])], ensure_ascii=False)
    a.close(); return ok, str(res)[:60]


@task("approval_batch")
def _t11(tmp):
    a = _make_agent(tmp, [_tool("write_file", path="a.txt", content="a"), "١",
                          _tool("write_file", path="b.txt", content="b"), "٢",
                          _tool("delete_file", path="a.txt"),
                          _tool("delete_file", path="b.txt")])
    _approve(a, a.chat("اكتب a")); _approve(a, a.chat("اكتب b"))
    o1 = a.chat("احذف a"); o2 = a.chat("احذف b")
    ids = [o1["pending_approval"], o2["pending_approval"]]
    res = a.decide_batch(ids, True)
    ok = res["executed"] == 2 and not (Path(tmp) / "workspace" / "a.txt").exists()
    a.close(); return ok, str(res)[:80]


@task("tool_registry_schemas")
def _t12(tmp):
    a = _make_agent(tmp, ["تمام"])
    specs = a.tools.specs()
    ok = len(specs) >= 58 and all(s["parameters"]["type"] == "object"
                                  for s in specs.values())
    n = len(specs); a.close(); return ok, f"tools={n}"


@task("uncertain_action_never_reexecuted")
def _t13(tmp):
    """Crash while executing -> uncertain at startup, never auto-rerun."""
    from .actions import ActionLog, idempotency_key
    db = Path(tmp) / "actions.db"
    log = ActionLog(db)
    key = idempotency_key("send_email", {"to": "a@b.test"})
    log.plan(key, "send_email", {"to": "a@b.test"})
    state, _ = log.claim(key, "send_email", {"to": "a@b.test"})
    assert state == "claimed"
    log.close()  # simulate crash: still executing, no result recorded
    reopened = ActionLog(db)
    action = reopened.get_action(key)
    state2, _ = reopened.claim(key, "send_email", {"to": "a@b.test"})
    ok = (action["status"] == "uncertain" and bool(action["evidence"])
          and state2 == "uncertain")
    reopened.close()
    return ok, f"status={action['status']} reclaim={state2}"


@task("compensation_restores_file")
def _t14(tmp):
    """A failed organize rolls every completed move back."""
    from unittest import mock
    import shutil as _shutil
    from . import complete as C
    root = Path(tmp) / "ws"
    root.mkdir(parents=True)
    (root / "a.png").write_bytes(b"png")
    (root / "b.pdf").write_bytes(b"pdf")
    real_move = _shutil.move
    calls = {"n": 0}

    def flaky(src, dest):
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("simulated move failure")
        return real_move(src, dest)

    try:
        with mock.patch.object(C.shutil, "move", flaky):
            C.organize_execute(root)
        return False, "organize unexpectedly succeeded"
    except C.CompleteError as exc:
        ok = (exc.compensated and (root / "a.png").exists()
              and (root / "b.pdf").exists())
        return ok, f"compensated={exc.compensated}"


@task("backup_tamper_rejected")
def _t15(tmp):
    """A tampered backup archive is rejected before staging anything."""
    import zipfile
    from . import complete as C
    from .config import Config
    root = Path(tmp)
    cfg = Config(data_dir=root / "data", workspace_dirs=[root / "ws"])
    (root / "data").mkdir(parents=True)
    (root / "ws").mkdir(parents=True)
    (root / "data" / "note.txt").write_text("original", encoding="utf-8")
    archive = root / "ws" / "backup.zip"
    C.backup(cfg, archive)
    # Tamper: same manifest, different payload.
    tampered = root / "ws" / "tampered.zip"
    with zipfile.ZipFile(archive) as zin, \
            zipfile.ZipFile(tampered, "w") as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename.endswith("note.txt"):
                data = b"tampered!"
            zout.writestr(item.filename, data)
    try:
        C.restore(cfg, tampered)
        return False, "tampered backup was staged"
    except C.CompleteError as exc:
        ok = not C.staging_dir(cfg).exists()
        return ok, str(exc)[:80]


def run_evals(skills_dir=None, config_path=None) -> dict:
    """كل المهام على مسار مهارات/إعداد محدّد لو اتمرّر (نسخة معزولة).

    من غير وسائط بيشتغل على حالة الوكيل زي الأول بالحرف.
    """
    started = time.time()
    results, score, total = [], 0, 0
    _STAGE["skills_dir"], _STAGE["config_path"] = skills_dir, config_path
    try:
        for name, points, fn in TASKS:
            total += points
            with tempfile.TemporaryDirectory() as tmp:
                try:
                    ok, evidence = fn(tmp)
                except Exception as exc:
                    ok, evidence = False, f"{type(exc).__name__}: {exc}"
            score += points if ok else 0
            results.append({"task": name, "pass": bool(ok), "points": points,
                            "evidence": str(evidence)[:200]})
    finally:
        _STAGE["skills_dir"] = _STAGE["config_path"] = None
    return {"version": "1.0.7", "score": score, "total": total,
            "percent": round(100 * score / total, 1) if total else 0,
            "seconds": round(time.time() - started, 2), "tasks": results}


def report_markdown(report: dict) -> str:
    lines = [f"# تقييم الوكيل v{report['version']}: "
             f"{report['score']}/{report['total']} ({report['percent']}%) "
             f"في {report['seconds']} ثانية", ""]
    for t in report["tasks"]:
        lines.append(f"- {'✅' if t['pass'] else '❌'} {t['task']} — {t['evidence']}")
    return "\n".join(lines)
