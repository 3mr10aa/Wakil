"""حدّ المحرك المدمج: تحويل واحد صريح، وما يتسربش الشكل الداخلي.

الدرس من عطل أولاما: الشكل الداخلي (OpenAI) اتسلّم زي ما هو لحدّ عايز شكل
تاني، فطلع 400. التستات دي بتقفل نفس الباب على المحرك المدمج.
"""
import json
import tempfile
import unittest
from pathlib import Path

from agent.engine_local import (CHATML, EmbeddedEngine, EnginePaths,
                                EngineUnavailable, available, parse_tool_calls,
                                strip_tool_calls, to_prompt)

TOOLS = [{"type": "function", "function": {
    "name": "web_search", "description": "بحث",
    "parameters": {"type": "object", "properties": {"q": {"type": "string"}}}}}]


def history():
    return [
        {"role": "system", "content": "انت وكيل"},
        {"role": "user", "content": "ابحث عن أخبار"},
        {"role": "assistant", "content": "",
         "tool_calls": [{"id": "c1", "type": "function",
                         "function": {"name": "web_search",
                                      "arguments": '{"q": "أخبار"}'}}]},
        {"role": "tool", "tool_call_id": "c1", "content": '{"ok": 1}'},
    ]


class BoundaryTests(unittest.TestCase):
    def test_arguments_become_an_object_not_a_string(self):
        prompt = to_prompt(history(), TOOLS)
        # الشكل القديم اللي كان بيكسر: نص JSON متبعت كنص جوّه الحقل
        self.assertNotIn('"arguments": "{', prompt)
        self.assertIn('"arguments": {"q": "أخبار"}', prompt)

    def test_tool_result_carries_the_tool_name(self):
        prompt = to_prompt(history(), TOOLS)
        self.assertIn("tool: web_search", prompt)
        # ما تتحولش لرسالة مستخدم مجهولة
        self.assertNotIn("<|im_start|>user\n{\"ok\": 1}", prompt)

    def test_internal_messages_are_not_mutated(self):
        msgs = history()
        before = json.dumps(msgs, ensure_ascii=False, sort_keys=True)
        to_prompt(msgs, TOOLS)
        self.assertEqual(json.dumps(msgs, ensure_ascii=False, sort_keys=True), before)

    def test_unknown_template_is_refused_by_name(self):
        with self.assertRaises(ValueError):
            to_prompt(history(), TOOLS, template="nope")

    def test_corrupt_arguments_do_not_crash_the_boundary(self):
        msgs = [{"role": "assistant", "content": "",
                 "tool_calls": [{"id": "c1", "type": "function",
                                 "function": {"name": "web_search",
                                              "arguments": "{not json"}}]}]
        prompt = to_prompt(msgs, TOOLS)
        self.assertIn("__raw", prompt)
        self.assertIn("<tool_call>", prompt)


class ParseTests(unittest.TestCase):
    def test_call_becomes_internal_shape_with_string_arguments(self):
        calls = parse_tool_calls('قبل <tool_call>{"name":"web_search","arguments":{"q":"x"}}</tool_call>')
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["function"]["name"], "web_search")
        self.assertIsInstance(calls[0]["function"]["arguments"], str)
        self.assertEqual(json.loads(calls[0]["function"]["arguments"]), {"q": "x"})

    def test_bare_json_is_accepted(self):
        calls = parse_tool_calls('{"name":"read_file","arguments":{"path":"a.txt"}}')
        self.assertEqual(calls[0]["function"]["name"], "read_file")

    def test_plain_text_is_not_guessed_into_a_tool(self):
        self.assertEqual(parse_tool_calls("أهلاً يا عمرو، الملف موجود."), [])

    def test_strip_leaves_the_answer_only(self):
        self.assertEqual(strip_tool_calls('تمام <tool_call>{"name":"x"}</tool_call>'), "تمام")


class HonestFailureTests(unittest.TestCase):
    def test_no_library_says_why_without_leaking_a_path(self):
        """الرسالة عربية ومفهومة، والمسار الخام مايتعرضش في وش المستخدم.

        الرسالة القديمة كانت إنجليزية وفيها اسم مجلد («engine») — والاتنين
        اتغيّروا بقرار مقصود: المسار بيتحسب في حقل منفصل للعمليات.
        """
        with tempfile.TemporaryDirectory() as tmp:
            paths = EnginePaths(Path(tmp))
            ok, why = available(paths)
            self.assertFalse(ok)
            self.assertIn("مكتبة المحرك مش موجودة", why)
            self.assertNotIn(str(tmp), why, "مايتعرضش مسار مطلق للمستخدم")
            self.assertNotIn("engine", why, "الرسالة عربية، مش اسم مجلد")

    def test_generate_without_library_raises_named_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            eng = EmbeddedEngine(EnginePaths(Path(tmp)))
            with self.assertRaises(EngineUnavailable) as ctx:
                eng.generate([{"role": "user", "content": "hi"}])
            self.assertIn("llama", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
