"""0.0.1 — الأندرويد جزء من الشجرة: رقم إصدار واحد، وعقد endpoints متطابق.

الاتنين دول بيتقاسوا من غير أندرويد SDK، وبيعشّموا أكتر غلطة بتتكرر: رقم
إصدار بيتفرّع بين النسختين، وendpoint الموبايل بيطلب مسار السيرفر غيّره.
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class VersionTests(unittest.TestCase):
    def test_one_version_number_everywhere(self):
        from agent import __version__ as py_version
        gradle = (ROOT / "android" / "app" / "build.gradle.kts").read_text("utf-8")
        match = re.search(r'versionName\s*=\s*"([^"]+)"', gradle)
        self.assertIsNotNone(match, "مفيش versionName في build.gradle.kts")
        self.assertEqual(match.group(1), py_version,
                         "رقم إصدار الأندرويد لازم يساوي رقم السيرفر")

    def test_the_readme_does_not_claim_another_version(self):
        from agent import __version__ as py_version
        readme = (ROOT / "android" / "README-AR.md").read_text("utf-8")
        first = readme.splitlines()[0]
        self.assertIn(py_version, first)
        self.assertNotRegex(first, r"\(1\.\d+\.\d+\)")


class ContractTests(unittest.TestCase):
    def paths_called_by_the_phone(self) -> set[str]:
        text = (ROOT / "android" / "app" / "src" / "main" / "java" / "app"
                / "amr" / "agent" / "Api.kt").read_text("utf-8")
        paths = re.findall(r'"(/api/[^"]+)"', text)
        # الاستعلام (?limit=) مش جزء من المسار اللي السيرفر بيطابقه.
        return {p.split("?", 1)[0] for p in paths}

    def test_every_endpoint_the_phone_calls_exists_on_the_server(self):
        server = (ROOT / "agent" / "server.py").read_text("utf-8")
        missing = [p for p in sorted(self.paths_called_by_the_phone())
                   if p not in server]
        self.assertEqual(missing, [], "مسارات بيناديها الموبايل ومش في السيرفر")

    def test_the_contract_is_not_empty(self):
        self.assertGreaterEqual(len(self.paths_called_by_the_phone()), 10)


if __name__ == "__main__":
    unittest.main()

class MissionContractTests(unittest.TestCase):
    """طبقة Mission على الموبايل: نفس المسارات ونفس أسماء الحقول.

    الغلطة اللي التست ده بيمنعها: التطبيق يبعت `missionId` والسيرفر يقرا
    `mission_id` — الشاشة تفضل فاضية والناس تقول «مش شغال».
    """

    def setUp(self):
        self.api = (ROOT / "android" / "app" / "src" / "main" / "java" / "app"
                    / "amr" / "agent" / "Api.kt").read_text("utf-8")
        self.server = (ROOT / "agent" / "server.py").read_text("utf-8")

    def test_the_four_mission_paths_exist_on_both_sides(self):
        for path in ("/api/missions", "/api/mission", "/api/mission/resume",
                     "/api/mission/cancel"):
            self.assertIn(f'"{path}"', self.api, f"الموبايل مش بينادي {path}")
            self.assertIn(f'"{path}"', self.server, f"السيرفر مش عنده {path}")

    def test_the_phone_sends_the_field_names_the_server_reads(self):
        # السيرفر بيقرا goal و mission_id بالحرف
        self.assertIn('data.get("goal"', self.server)
        self.assertIn('data.get("mission_id"', self.server)
        self.assertIn('.put("goal"', self.api)
        self.assertIn('.put("mission_id"', self.api)
        # ومفيش اسم حقل تاني اتسرّب في التطبيق
        self.assertNotIn('.put("missionId"', self.api)


if __name__ == "__main__":
    unittest.main()
