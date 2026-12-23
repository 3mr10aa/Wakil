"""Entry point: python -m agent [app|selfcheck|serve|chat|doctor|models|goal|goals|mission|missions|resume|due|pair|devices|briefing|consolidate|export|import|selfdev]"""
from __future__ import annotations

import sys
from pathlib import Path

from .config import Config
from .loop import Agent
from .server import serve


def json_dumps(value):
    import json
    return json.dumps(value, ensure_ascii=False, indent=2)


def _selfdev_cli(agent, args: list[str]) -> int:
    """تطوير النفس من الطرفية.

    نفس دالة `SelfDev.run` اللي الأداة والـendpoint بيدخلوا منها، فمفيش مسار
    تالت بيعمل حاجة لوحده. و«الموافقة» مش قرار البرنامج: `selfdev approve`
    بينادي `ActionLog.decide` — نفس الدالة اللي الشات والتطبيق بينادوها.
    """
    from .selfdev import SelfDev
    sd = agent.selfdev
    as_json = "--json" in args
    args = [a for a in args if a != "--json"]
    sub = (args[0] if args else "history").strip().lower()

    def emit(out: dict) -> None:
        print(json_dumps(out) if as_json else SelfDev.render_result(out))

    if sub in ("", "history"):
        out = sd.run("history", limit=(args[1] if len(args) > 1 else 20))
        emit(out)
        return 0
    if sub == "show":
        if len(args) < 2:
            print("الاستخدام: python -m agent selfdev show <change_id>")
            return 2
        out = sd.run("show", change_id=args[1])
        emit(out)
        return 0 if out.get("ok") else 1
    if sub == "propose":
        if len(args) < 2:
            print("الاستخدام: python -m agent selfdev propose <kind> "
                  "[name=...] [body=...] [key=...] [value=...] "
                  "[provider=...] [command=...]")
            return 2
        fields = {}
        for item in args[2:]:
            if "=" in item:
                key, value = item.split("=", 1)
                fields[key.strip()] = value
        out = sd.run("propose", kind=args[1], **fields)
        emit(out)
        return 0 if out.get("ok") else 1
    if sub == "apply":
        if len(args) < 2:
            print("الاستخدام: python -m agent selfdev apply <change_id>")
            return 2
        out = sd.run("apply", change_id=args[1])
        emit(out)
        if out.get("code") == "needs_approval":
            return 3
        return 0 if out.get("ok") else 1
    if sub == "undo":
        if len(args) < 2:
            print("الاستخدام: python -m agent selfdev undo <change_id>")
            return 2
        out = sd.run("undo", change_id=args[1])
        emit(out)
        return 3 if out.get("code") == "needs_approval" else (0 if out.get("ok") else 1)
    if sub == "approve":
        if len(args) < 2:
            print("الاستخدام: python -m agent selfdev approve <approval_id> [--reject]")
            return 2
        try:
            approval_id = int(args[1])
        except ValueError:
            print("رقم الموافقة لازم يكون رقمًا.")
            return 2
        out = agent.decide_approval(approval_id, "--reject" not in args)
        print(json_dumps(out) if as_json else out.get("reply", ""))
        return 0
    print("أمر غير معروف: " + sub + " — المتاح: history, show, propose, apply, "
          "undo, approve")
    return 2


def _log_dir() -> "Path":
    from pathlib import Path
    from .config import Config
    root = Path(Config.package_root())
    out = root / "logs"
    try:
        out.mkdir(parents=True, exist_ok=True)
    except OSError:
        out = Path(".")
    return out


def crash_log(exc: BaseException) -> str:
    """Write the exception where he can find it, next to the app."""
    import traceback
    path = _log_dir() / "startup-crash.txt"
    try:
        path.write_text(
            "Wakil startup failure\n"
            f"when: {__import__('time').strftime('%Y-%m-%dT%H:%M:%S')}\n"
            f"exe: {sys.executable}\n"
            f"cwd: {__import__('os').getcwd()}\n\n"
            + "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)),
            encoding="utf-8")
    except OSError:
        pass
    return str(path)


def diagnose() -> int:
    """One command that answers 'why did it not start', into a file."""
    import platform
    from pathlib import Path
    from . import __version__
    from .config import Config
    from .model_store import inventory, models_dir as mdir, scan
    lines = [f"Wakil {__version__} diagnose",
             f"when: {__import__('time').strftime('%Y-%m-%dT%H:%M:%S')}",
             f"python: {sys.version.split()[0]}  frozen: {bool(getattr(sys, 'frozen', False))}",
             f"os: {platform.system()} {platform.release()}",
             f"exe: {sys.executable}",
             f"cwd: {__import__('os').getcwd()}",
             f"package_root: {Config.package_root()}"]
    root = Path(Config.package_root())
    cfgp = root / "config.toml"
    lines.append(f"config: {cfgp} exists={cfgp.is_file()}")
    cfg = None
    try:
        cfg = Config.load(cfgp)
        lines.append("config parse: ok")
        lines.append(f"port: {cfg.port}  data: {cfg.data_dir}  models_dir: {cfg.models_dir or '(default)'}")
        lines.append(f"engine_path: {cfg.engine_path or '(default)'}")
        lines.append(f"providers: {[p.name + ':' + p.model for p in cfg.providers]}")
    except Exception as exc:                      # noqa: BLE001
        lines.append(f"config parse: FAILED {type(exc).__name__}: {exc}")
    try:
        from .engine import Engine
        st = Engine(root, models=(Path(cfg.models_dir) if cfg and cfg.models_dir else None),
                    binary_path=(Path(cfg.engine_path) if cfg and cfg.engine_path else None)).status()
        lines.append(f"engine: bundled={st['bundled']} binary={st['binary']} "
                     f"running={st['running']} version={st['version']}")
        lines.append(f"engine owned_by_us={st.get('owned')} url={st.get('base_url')} "
                     f"sees={st.get('visible_models')}")
    except Exception as exc:                      # noqa: BLE001
        lines.append(f"engine: FAILED {type(exc).__name__}: {exc}")
    try:
        here = mdir(cfg) if cfg else root / "engine" / "models"
        inv = inventory(here)
        lines.append(f"models dir: {here} exists={inv['exists']} files={inv['blob_files']} "
                     f"bytes={inv['bytes']} models={inv['models']}")
        hits = scan(cfg)["found"] if cfg else []
        lines.append(f"models found elsewhere: {[h['path'] + ' (' + str(h['blob_files']) + ' files)' for h in hits]}")
    except Exception as exc:                      # noqa: BLE001
        lines.append(f"models: FAILED {type(exc).__name__}: {exc}")
    log = _log_dir() / "app.log"
    if log.is_file():
        tail = log.read_text(encoding="utf-8", errors="replace").splitlines()[-25:]
        lines.append("--- last 25 app.log lines ---")
        lines.extend(tail)
    out = _log_dir() / "diagnose.txt"
    try:
        out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:
        print("\n".join(lines))
        return 1
    print("\n".join(lines))
    print(f"\nكتبت التقرير في: {out}")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    # Double-clicking Wakil.exe must open the window, not a headless server.
    # --pair من سطر الأوامر: الـEXE مالوش كونسول، فالكود لازم يتكتب في ملف
    # وتفتح النافذة على مكان الربط. `Wakil.exe --pair` و`Wakil.exe app --pair`
    # الاتنين بيعملوا نفس الحاجة.
    pair_flag = "--pair" in argv
    argv = [a for a in argv if a != "--pair"]
    cmd = argv[0] if argv else ("app" if (getattr(sys, "frozen", False) or pair_flag)
                                else "serve")
    # Windows console default is cp1256/cp1252; Arabic output killed the CLI
    # with UnicodeEncodeError on a real Windows build. Never let that happen.
    for stream in (sys.stdout, sys.stderr):
        try:
            if stream is not None and hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass
    if getattr(sys, "frozen", False):
        # نسخة EXE: المسارات النسبية في config.toml معناها "جنب الـEXE"،
        # مش جنب مكان الاختصار اللي اتفتح منه.
        import os
        os.chdir(Config.package_root())
        # المحرك المشحون جوّه الـEXE بيتفك لمجلد التطبيق مرة واحدة، لأي أمر
        # (نافذة أو فحص)، مش لأمر النافذة بس.
        try:
            from .app import unpack_engine
            _n = unpack_engine(Config.package_root())
            if _n:
                print(f"engine: فكّيت {_n} ملف محرك من الحزمة")
        except Exception as _exc:      # ما يمنعش أي أمر من إنه يشتغل
            print(f"engine: فك المحرك فشل: {_exc}")
    if cmd in ("--diagnose", "diagnose"):
        return diagnose()
    if cmd == "app":
        from .app import run as run_app
        try:
            return run_app(window_check="--window-check" in argv,
                           pair_mode=pair_flag)
        except SystemExit:
            raise
        except BaseException as exc:              # noqa: BLE001 - the point is the log
            where = crash_log(exc)
            print(f"Wakil failed to start: {type(exc).__name__}: {exc}\n{where}")
            return 1
    cfg = Config.load("config.toml")
    if cmd in ("serve", "chat"):
        from .complete import apply_staged_restore
        apply_staged_restore(cfg, server_stopped=True)  # staged restore only before DBs open
    if cmd == "serve":
        serve(cfg)
        return 0
    agent = Agent(cfg)
    if cmd == "doctor":
        import platform
        print("\n=== فحص الوكيل الشخصي v0.5 ===")
        print(f"Python: {sys.version.split()[0]} ({platform.system()} {platform.release()})")
        print(f"مجلد البيانات: {cfg.data_dir.resolve()}")
        print(f"مجلد العمل: {', '.join(str(p.resolve()) for p in cfg.workspace_dirs)}")
        print(f"الخادم: {cfg.host}:{cfg.port} | حد الطلب: {cfg.max_request_bytes} bytes")
        caps = agent.tools.capability_status()
        for name, value in caps.items():
            print(f"{name}: {value}")
        print("المزودون:")
        for pr in cfg.providers:
            try:
                models = agent.router.discover_models(pr)
                print(f"  ✓ {pr.name}: متصل — {len(models)} موديل")
            except Exception as exc:
                print(f"  ✗ {pr.name}: {type(exc).__name__}: {exc}")
        from .extras import doctor_deep
        import json as _json
        print(_json.dumps(doctor_deep(agent), ensure_ascii=False, indent=1))
        print("ملاحظة: الفحص لا يرسل بياناتك إلى أي مزود؛ /models مجرد اختبار اتصال بالمزود.")
        agent.close()
        return 0
    if cmd == "models":
        for pr in cfg.providers:
            try:
                models = agent.router.discover_models(pr)
                print(f"{pr.name} ({pr.base_url}):")
                for model in models:
                    print(f"  - {model}")
                if not models:
                    print("  (المزود لم يُرجع قائمة موديلات)")
            except Exception as exc:
                print(f"{pr.name}: تعذر الاتصال — {exc}")
        agent.close()
        return 0
    if cmd == "chat":
        print("وكيل عمرو — اكتب «خروج» للإنهاء")
        while True:
            try:
                text = input("عمرو: ").strip()
            except (EOFError, KeyboardInterrupt):
                break
            if text in ("خروج", "exit", "quit"):
                break
            if text.startswith("وافق "):
                print("الوكيل:", agent.decide_approval(int(text.split()[1]), True)["reply"])
            elif text.startswith("ارفض "):
                print("الوكيل:", agent.decide_approval(int(text.split()[1]), False)["reply"])
            elif text:
                out = agent.chat(text)
                for step in out.get("trace", []):
                    print(f"  ⚙ {step['tool']} ← {str(step['result'])[:160]}")
                print("الوكيل:", out["reply"])
        agent.close()
        return 0
    if cmd == "pair":
        code = agent.auth.new_pairing_code(role="owner")  # local CLI = owner
        print(f"كود اقتران الموبايل (صالح 10 دقائق): {code}")
        print("افتح عنوان الوكيل على الموبايل واكتب الكود لما يطلبه.")
        agent.close()
        return 0
    if cmd == "devices":
        for d in agent.auth.list_devices():
            print(d["id"], d["name"], "ملغي" if d["revoked"] else "شغال")
        agent.close()
        return 0
    if cmd == "briefing":
        print(agent.scheduler.daily_briefing())
        agent.close()
        return 0
    if cmd == "consolidate":
        from .planner import consolidate_memory
        print("دمج الذاكرة:", consolidate_memory(agent.memory))
        agent.close()
        return 0
    if cmd == "due":
        due = agent.memory.due_reminders()
        print("\n".join(f"⏰ {r['text']}" for r in due) or "لا تذكيرات مستحقة")
        agent.close()
        return 0
    if cmd == "export":
        Path("memory-export.json").write_text(agent.memory.export_json(), encoding="utf-8")
        print("اتصدّرت الذاكرة إلى memory-export.json")
        agent.close()
        return 0
    if cmd == "import" and len(argv) > 1:
        counts = agent.memory.import_json(Path(argv[1]).read_text(encoding="utf-8"))
        print("استيراد:", counts)
        agent.close()
        return 0
    if cmd == "goal":
        goal = " ".join(argv[1:]).strip()
        if not goal:
            goal = input("اكتب الهدف: ").strip()
        print(json_dumps(agent.planner.run_goal(goal)))
        agent.close()
        return 0
    if cmd == "mission":
        # طبقة المهمة: خطة متوازية + وكلاء متخصصون + دليل + حكم.
        # نفس الواجهة اللي الـendpoint هيدخل منها، فمفيش مسارين بيعملوا حاجة.
        from .mission import MissionLayer
        goal = " ".join(argv[1:]).strip()
        if not goal:
            goal = input("اكتب الهدف: ").strip()
        layer = MissionLayer(agent)
        try:
            print(json_dumps(layer.start(goal)))
        finally:
            layer.close()
            agent.close()
        return 0
    if cmd == "missions":
        from .mission import MissionLayer
        layer = MissionLayer(agent)
        try:
            for run in layer.list():
                print(f"{run['id']} | {run['status']} | {run['goal']}")
        finally:
            layer.close()
            agent.close()
        return 0
    if cmd == "goals":
        for run in agent.planner.list_runs():
            print(f"{run['id']} | {run['status']} | {run['goal']}")
        agent.close()
        return 0
    if cmd == "resume" and len(argv) > 1:
        print(json_dumps(agent.planner.resume_goal(argv[1])))
        agent.close()
        return 0
    if cmd == "eval":
        from .evals import report_markdown, run_evals
        print(report_markdown(run_evals()))
        agent.close()
        return 0
    if cmd == "telegram":
        print("Telegram:", agent.telegram.status())
        agent.telegram.run_forever()
        agent.close()
        return 0
    if cmd == "jobs":
        for j in agent.jobs.list():
            print(j["id"], j["name"], j["cron"], "شغالة" if j["enabled"] else "موقوفة")
        agent.close()
        return 0
    if cmd == "audit":
        print(agent.tools.audit_export())
        agent.close()
        return 0
    if cmd == "selfdev":
        try:
            return _selfdev_cli(agent, argv[1:])
        finally:
            agent.close()
    if cmd == "selfcheck":
        from .selfcheck import SelfCheck
        report = SelfCheck(agent).run()
        print(Path(report["path"]).read_text(encoding="utf-8"))
        print(f"PASS={report['passed']} FAIL={report['failed']} "
              f"COULD-NOT-RUN={report['could_not_run']}")
        agent.close()
        return 0 if report["failed"] == 0 else 1
    if cmd == "where":
        # For a one-EXE install: say where the program keeps everything.
        catalog = Path(__file__).with_name("catalog") / "providers.json"
        print(f"frozen: {bool(getattr(sys, 'frozen', False))}")
        print(f"exe: {sys.executable}")
        print(f"app_root: {Config.package_root()}")
        print(f"data_dir: {Path(cfg.data_dir).resolve()}")
        print("workspace: " + ", ".join(str(Path(p).resolve())
                                        for p in cfg.workspace_dirs))
        print(f"skills_dir: {Path(cfg.skills_dir).resolve()} "
              f"({'موجود' if Path(cfg.skills_dir).is_dir() else 'ناقص'})")
        print(f"catalog: {catalog} "
              f"({'موجود' if catalog.is_file() else 'ناقص'})")
        print(f"config: {Path(cfg.config_path).resolve()} "
              f"({'موجود' if Path(cfg.config_path).is_file() else 'ناقص'})")
        return 0
    agent.close()
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
