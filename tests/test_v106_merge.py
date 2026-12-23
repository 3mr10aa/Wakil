"""v1.0.6: Android 1.1.0 merge + ACCESS_NETWORK_STATE + Tailscale flow."""
import pathlib
import unittest

from agent.lan import detect_tailscale_ip, lan_status, TAILSCALE_STEPS_AR

ROOT = pathlib.Path(__file__).resolve().parents[1]


class TailscaleDetect(unittest.TestCase):
    def test_runner_100x(self):
        self.assertEqual(
            detect_tailscale_ip(runner=lambda: "100.101.2.3\nfd7a::1\n"),
            "100.101.2.3")

    def test_rejects_non_tailscale(self):
        self.assertIsNone(detect_tailscale_ip(
            runner=lambda: "192.168.1.10\n",
            resolver=lambda: ["192.168.1.10", "8.8.8.8"]))

    def test_fallback_resolver(self):
        def boom():
            raise OSError("no tailscale")
        self.assertEqual(
            detect_tailscale_ip(runner=boom,
                                resolver=lambda: ["10.0.0.2", "100.64.5.6"]),
            "100.64.5.6")

    def test_status_fields_and_steps(self):
        class Cfg:
            config_path = str(ROOT / "config.toml")
            host = "127.0.0.1"
            port = 8765
        st = lan_status(Cfg())
        self.assertIn("tailscale_url", st)
        self.assertEqual(st["tailscale_steps_ar"], TAILSCALE_STEPS_AR)
        self.assertTrue(any("نفس الإيميل" in s for s in TAILSCALE_STEPS_AR))


ANDROID = ROOT / "android"


@unittest.skipUnless(ANDROID.exists(), "شجرة أندرويد مش في الحزمة (حزمة سيرفر)")
class AndroidMerge(unittest.TestCase):
    def test_manifest_network_state_permission(self):
        m = (ROOT / "android/app/src/main/AndroidManifest.xml").read_text(
            encoding="utf-8")
        self.assertIn("android.permission.ACCESS_NETWORK_STATE", m)
        self.assertIn('android:allowBackup="false"', m)

    def test_job_constraint_matches_permission(self):
        poll = (ROOT / "android/app/src/main/java/app/amr/agent/Poll.kt"
                ).read_text(encoding="utf-8")
        self.assertIn("NETWORK_TYPE_ANY", poll)  # needs the permission above

    def test_version_bumped(self):
        # رقم الإصدار بيتقاس على رقم الحزمة، مش على نص قديم محفوظ في التست.
        from agent import __version__ as py_version
        g = (ROOT / "android/app/build.gradle.kts").read_text(encoding="utf-8")
        # 10 مش 9: البناء ده لازم يتسطّب فوق 0.0.1 اللي هو كود 9
        self.assertIn("versionCode = 10", g)
        self.assertIn('versionName = "%s"' % py_version, g)

    def test_pair_screen_tailscale_guidance(self):
        s = (ROOT / "android/app/src/main/java/app/amr/agent/PairScreen.kt"
             ).read_text(encoding="utf-8")
        self.assertIn("Tailscale", s)
        self.assertIn("بنفس الإيميل", s)


class InstallerTailscale(unittest.TestCase):
    def test_winget_tailscale_nonfatal(self):
        ps = (ROOT / "scripts/Install-Agent.ps1").read_text(encoding="utf-8-sig")
        self.assertIn("Tailscale.Tailscale", ps)
        self.assertIn("$script:TotalSteps = 8", ps)
        # failure path warns and continues, never throws
        seg = ps.split("Tailscale.Tailscale")[1][:1200]
        self.assertNotIn("throw", seg)


if __name__ == "__main__":
    unittest.main()
