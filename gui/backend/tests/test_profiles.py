"""profiles.json parsing and the launch arguments a profile produces (no engine involved)."""
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ccgui.profiles import MIN_AUTOCOMPACT, load_profiles, legacy_profile  # noqa: E402


class Case(unittest.TestCase):
    def setUp(self):
        run = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))), "gui", "testkit", "run")
        self.root = tempfile.mkdtemp(prefix="prof-", dir=run) if os.path.isdir(run) else tempfile.mkdtemp(prefix="prof-")
        os.makedirs(os.path.join(self.root, "prompts"))
        with open(os.path.join(self.root, "prompts", "p.txt"), "w", encoding="utf-8") as f:
            f.write("plain")
        self.path = os.path.join(self.root, "profiles.json")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def write(self, doc, bom=False):
        with open(self.path, "w", encoding="utf-8-sig" if bom else "utf-8") as f:
            f.write(doc if isinstance(doc, str) else json.dumps(doc))

    def load(self):
        return load_profiles(self.path, self.root)


class Loading(Case):
    def test_missing_file_is_legacy_mode(self):
        default, profs, problems = self.load()
        self.assertEqual((default, list(profs)), ("default", ["default"]))
        self.assertTrue(profs["default"].legacy)
        self.assertEqual(problems, [])

    def test_unreadable_json_falls_back_with_a_problem(self):
        self.write("{ not json")
        default, profs, problems = self.load()
        self.assertTrue(profs[default].legacy)
        self.assertTrue(any("unreadable" in p for p in problems))

    def test_normal_document(self):
        self.write({"default": "chat", "profiles": {
            "normal": {"name": "普通模型", "upstream": "default", "model": "m1"},
            "chat": {"name": "聊天", "upstream": "alt", "model": "m2", "uncensored": True, "tools": "off",
                     "system_prompt_file": "prompts/p.txt", "autocompact": 150000, "context_window": 131072}}})
        default, profs, problems = self.load()
        self.assertEqual((default, problems), ("chat", []))
        self.assertEqual(list(profs), ["normal", "chat"])
        n, c = profs["normal"], profs["chat"]
        self.assertEqual((n.name, n.upstream, n.model, n.uncensored, n.tools, n.legacy), ("普通模型", "default", "m1", False, "on", False))
        self.assertEqual((c.uncensored, c.tools, c.autocompact, c.context_window), (True, "off", 150000, 131072))

    def test_bom_is_accepted(self):
        self.write({"profiles": {"a": {"name": "A"}}}, bom=True)
        default, profs, problems = self.load()
        self.assertEqual((default, problems), ("a", []))

    def test_default_falls_back_to_the_first_profile(self):
        self.write({"default": "ghost", "profiles": {"a": {}, "b": {}}})
        self.assertEqual(self.load()[0], "a")

    def test_no_valid_profile_means_legacy(self):
        self.write({"profiles": {"Bad Id": {}}})
        default, profs, problems = self.load()
        self.assertTrue(profs[default].legacy)
        self.assertTrue(any("no valid profile" in p for p in problems))

    def test_name_fallbacks(self):
        self.write({"profiles": {"a": {}, "b": {"label": "Bee"}, "c": {"name": "x" * 100}}})
        profs = self.load()[1]
        self.assertEqual((profs["a"].name, profs["b"].name, len(profs["c"].name)), ("a", "Bee", 60))


class Validation(Case):
    def bad(self, pid, body, needle):
        self.write({"profiles": {"ok": {}, pid: body}})
        default, profs, problems = self.load()
        self.assertIn("ok", profs)
        self.assertNotIn(pid, profs, "invalid profile must not be loaded: %r" % (body,))
        self.assertTrue(any(needle in p for p in problems), problems)

    def test_ids(self):
        for pid in ("Bad", "has space", "../x", "", "-lead", "x" * 33):
            self.write({"profiles": {"ok": {}, pid: {}}})
            _, profs, problems = self.load()
            self.assertEqual(list(profs), ["ok"], pid)
            self.assertTrue(problems)

    def test_tools(self):
        self.bad("t1", {"tools": "maybe"}, "tools must be")
        self.bad("t2", {"tools": []}, "bad tools list")
        self.bad("t3", {"tools": ["Bash; calc"]}, "bad tools list")
        self.bad("t4", {"tools": ["Read", 5]}, "bad tools list")        # 5 becomes "5": tool names start with a letter

    def test_tool_list_is_passed_through(self):
        self.write({"profiles": {"ro": {"tools": ["Read", "Grep", "Glob"]}}})
        prof = self.load()[1]["ro"]
        self.assertEqual(prof.launch_args(), ["--system-prompt-snapshot", "off", "--tools", "Read,Grep,Glob", "--autocompact", "auto"])

    def test_system_prompt_file_must_be_an_existing_file_inside_the_root(self):
        outside = os.path.join(os.path.dirname(self.root), "outside-%d.txt" % os.getpid())
        with open(outside, "w") as f:
            f.write("x")
        sibling = self.root + "x"                                    # same string prefix as the root, but a different folder
        os.makedirs(sibling)
        with open(os.path.join(sibling, "p.txt"), "w") as f:
            f.write("x")
        try:
            self.bad("s1", {"system_prompt_file": "../" + os.path.basename(outside)}, "system_prompt_file")
            self.bad("s2", {"system_prompt_file": outside}, "system_prompt_file")
            self.bad("s3", {"system_prompt_file": "prompts/missing.txt"}, "system_prompt_file")
            self.bad("s4", {"system_prompt_file": "prompts"}, "system_prompt_file")                # a directory
            self.bad("s5", {"system_prompt_file": os.path.join(sibling, "p.txt")}, "system_prompt_file")
        finally:
            os.remove(outside)
            shutil.rmtree(sibling, ignore_errors=True)

    def test_system_prompt_file_is_made_absolute(self):
        self.write({"profiles": {"p": {"system_prompt_file": "prompts/p.txt"}}})
        prof = self.load()[1]["p"]
        self.assertTrue(os.path.isabs(prof.system_prompt_file))
        self.assertIn(prof.system_prompt_file, prof.launch_args())

    def test_autocompact(self):
        self.bad("a1", {"autocompact": MIN_AUTOCOMPACT - 1}, "autocompact")
        self.bad("a2", {"autocompact": True}, "autocompact")
        self.bad("a3", {"autocompact": "soon"}, "autocompact")
        self.bad("a4", {"autocompact": 150000.5}, "autocompact")
        self.write({"profiles": {"auto": {"autocompact": "auto"}, "min": {"autocompact": MIN_AUTOCOMPACT}}})
        profs = self.load()[1]
        self.assertEqual(profs["auto"].launch_args()[-2:], ["--autocompact", "auto"])
        self.assertEqual(profs["min"].launch_args()[-2:], ["--autocompact", str(MIN_AUTOCOMPACT)])

    def test_context_window(self):
        self.bad("w1", {"context_window": 10}, "context_window")
        self.bad("w2", {"context_window": "big"}, "context_window")
        self.bad("w3", {"context_window": False}, "context_window")

    def test_not_an_object(self):
        self.bad("n1", ["x"], "not an object")


class Output(Case):
    def test_default_launch_args_always_disable_the_prompt_snapshot(self):
        self.write({"profiles": {"a": {}}})
        self.assertEqual(self.load()[1]["a"].launch_args(), ["--system-prompt-snapshot", "off", "--autocompact", "auto"])
        self.assertEqual(legacy_profile().launch_args(), ["--system-prompt-snapshot", "off", "--autocompact", "auto"])

    def test_tools_off_uses_the_equals_form(self):
        self.write({"profiles": {"a": {"tools": "off"}}})
        args = self.load()[1]["a"].launch_args()
        self.assertIn("--tools=", args)
        self.assertNotIn("", args)                       # an empty argument would not survive cmd -> powershell

    def test_public_view_has_no_paths_and_no_secrets(self):
        self.write({"profiles": {"a": {"name": "A", "model": "m", "api_key": "sk-SECRET", "headers": {"x": "y"},
                                       "base_url": "https://example.invalid", "system_prompt_file": "prompts/p.txt"}}})
        prof = self.load()[1]["a"]
        blob = json.dumps(prof.public()) + " ".join(prof.launch_args())
        self.assertNotIn("SECRET", blob)
        self.assertNotIn("example.invalid", blob)
        self.assertNotIn("prompts", json.dumps(prof.public()))
        self.assertEqual(set(prof.public()), {"id", "name", "uncensored", "tools", "model", "context_window", "legacy",
                                             "upstream", "vision", "effort", "effort_map", "thinking_off", "max_output", "price"})

    def test_public_view_copies_the_tool_list(self):
        self.write({"profiles": {"a": {"tools": ["Read"]}}})
        prof = self.load()[1]["a"]
        pub = prof.public()
        pub["tools"].append("Bash")
        self.assertEqual(prof.tools, ["Read"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
