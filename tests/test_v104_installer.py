"""v1.0.4 regression: desktop-shortcut encoding bug found on real Windows.

Step 5/7 failed with: Unable to save shortcut "C:\\Users\\DELL\\Desktop\\?????.lnk"
because the Arabic shortcut filename was mangled through WScript.Shell COM
ANSI marshaling. Fix: ASCII filename (Wakil.lnk), Arabic kept in console/UI
text, and shortcut failure is non-fatal (warn + continue to first-run wizard).
"""
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
INSTALLER = ROOT / "scripts" / "Install-Agent.ps1"


class InstallerShortcutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = INSTALLER.read_bytes()
        cls.src = cls.raw.decode("utf-8-sig")

    def test_shortcut_filename_is_ascii(self):
        self.assertIn("'Wakil.lnk'", self.src)
        self.assertNotIn("وكيلي.lnk", self.src)
        m = re.search(r"Join-Path \$desktop '([^']+\.lnk)'", self.src)
        self.assertIsNotNone(m)
        m.group(1).encode("ascii")  # raises if any non-ASCII sneaks back

    def test_no_arabic_in_any_installer_path_literal(self):
        # Any quoted literal that looks like a file path must be ASCII-only;
        # Arabic belongs in display strings, never in paths/filenames.
        for lit in re.findall(r"'([^']*)'", self.src):
            if re.search(r"\.(lnk|bat|ps1|exe|toml|json|db|log)$", lit.strip()):
                lit.encode("ascii")

    def test_shortcut_failure_is_non_fatal(self):
        # The shortcut block is wrapped in try/catch that warns and continues;
        # the wizard step must still follow it unconditionally.
        start = self.src.index("Wakil.lnk")
        block = self.src[self.src.rindex("try {", 0, start):]
        self.assertIn("catch {", block)
        self.assertIn("Write-Warn2", block.split("catch {", 1)[1][:400])
        wizard = self.src.index("معالج أول مرة", start)
        self.assertGreater(wizard, start)
        # No throw inside the shortcut try/catch except the desktop-missing
        # guard, which is itself caught by the same catch.
        catch_body = block.split("catch {", 1)[1].split("}", 1)[0]
        self.assertNotIn("throw", catch_body)

    def test_installer_keeps_utf8_bom_for_ps51(self):
        self.assertTrue(self.raw.startswith(b"\xef\xbb\xbf"))

    def test_bat_files_set_utf8_codepage(self):
        for name in ("Install-Agent.bat", "Start-Agent.bat"):
            text = (ROOT / name).read_text(encoding="ascii")
            self.assertIn("chcp 65001", text, name)

    def test_version_bumped(self):
        """One version, in one place per surface: package, project, UI."""
        init = (ROOT / "agent" / "__init__.py").read_text(encoding="utf-8")
        project = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        server = (ROOT / "agent" / "server.py").read_text(encoding="utf-8")
        from agent import __version__ as v
        self.assertIn(f'__version__ = "{v}"', init)
        self.assertIn(f'version = "{v}"', project)
        self.assertIn(f'const VERSION="{v}";', server)


if __name__ == "__main__":
    unittest.main()


class TzdataFallbackTests(unittest.TestCase):
    """Regression: Start-Agent died on Windows with ZoneInfoNotFoundError
    Africa/Cairo / ModuleNotFoundError tzdata (scheduler.py import)."""

    def test_missing_tzdata_falls_back_instead_of_crashing(self):
        from datetime import datetime, timedelta
        from zoneinfo import ZoneInfoNotFoundError
        from agent.tz import load_cairo

        def broken_loader(name):
            raise ZoneInfoNotFoundError(f"No time zone found with key {name}")

        cairo = load_cairo(loader=broken_loader)
        winter = datetime(2026, 12, 20, 15, 0, tzinfo=cairo)
        summer = datetime(2026, 7, 1, 15, 0, tzinfo=cairo)
        self.assertEqual(winter.utcoffset(), timedelta(hours=2))
        self.assertEqual(summer.utcoffset(), timedelta(hours=3))  # Egypt DST

    def test_module_not_found_tzdata_also_falls_back(self):
        from agent.tz import load_cairo

        def broken_loader(name):
            raise ModuleNotFoundError("No module named 'tzdata'")

        self.assertIsNotNone(load_cairo(loader=broken_loader))

    def test_scheduler_and_jobs_import_without_zoneinfo_crash(self):
        import importlib
        for name in ("agent.scheduler", "agent.jobs"):
            mod = importlib.import_module(name)
            self.assertIsNotNone(mod.CAIRO)

    def test_requirements_installs_tzdata_on_windows(self):
        req = (ROOT / "requirements.txt").read_text(encoding="utf-8")
        self.assertIn('tzdata; sys_platform == "win32"', req)
