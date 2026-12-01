"""Tests for scripts/sync_rules.py of the global-rules skill.

Nothing here reads or writes the real home folder: every run passes --home with a temporary folder, and
CLAUDE_CONFIG_DIR, CODEX_HOME and COPILOT_HOME are cleared (HOME and USERPROFILE point at the temporary folder too).
The rules file is a small one written by each test.

Run with:
  python -m unittest discover -s tests/core-global-rules
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Dict, List, Tuple
from unittest import mock

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parents[1] / "plugins" / "core" / "skills" / "global-rules" / "scripts" / "sync_rules.py"
sys.path.insert(0, str(SCRIPT.parent))
import sync_rules  # noqa: E402

APP_VARIABLES = ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "COPILOT_HOME")

WORDING = "# Wording in messages\n\nSay what happened, why it matters and what to do next."
TESTS = "# Tests first\n\nRun the tests before saying a change works.\n\n## Detail\n\n```sh\npython -m unittest\n```"


def rules_text(rules: Dict[str, str]) -> str:
    parts = ["# Standard rules\n\nText before the first rule is ignored.\n"]
    for name, text in rules.items():
        parts.append(f"## {name}\n\nTested on 2026-11-30, not copied.\n\n````markdown\n{text}\n````\n")
    return "\n".join(parts)


LOCAL = "<!-- rule: line-length (local) -->\n# Line length\n\nLines of code stay under 100 characters.\n\n# Notes\n\nMy own notes.\n"


class SyncTestCase(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name) / "home"
        self.home.mkdir()
        env = {"HOME": str(self.home), "USERPROFILE": str(self.home)}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        for variable in APP_VARIABLES:
            os.environ.pop(variable, None)
        self.rules = Path(temp.name) / "standard-rules.md"
        self.set_rules({"wording-in-messages": WORDING, "tests-first": TESTS})
        for folder in (".claude", ".codex", ".copilot"):
            (self.home / folder).mkdir()
        self.claude = self.home / ".claude" / "CLAUDE.md"

    def set_rules(self, rules: Dict[str, str]) -> None:
        self.rules.write_text(rules_text(rules), encoding="utf-8", newline="\n")

    def run_tool(self, *args: str) -> Tuple[int, str, str]:
        full = list(args) + ["--home", str(self.home), "--rules", str(self.rules)]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = sync_rules.main(full)
            except SystemExit as e:
                code = int(e.code or 0)
        return code, out.getvalue(), err.getvalue()

    def ok(self, *args: str) -> str:
        code, out, err = self.run_tool(*args)
        self.assertEqual(code, 0, out + err)
        return out

    def apply_claude(self) -> str:
        return self.ok("sync", "--apply", "--app", "claude")

    def backups(self) -> List[Path]:
        folder = self.home / ".config" / "agent-plugins" / "backups" / "global-rules"
        return sorted(p for p in folder.rglob("*") if p.is_file()) if folder.exists() else []


class HomeVariableTests(SyncTestCase):
    def run_without_home_option(self, *args: str) -> Tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = sync_rules.main(list(args) + ["--rules", str(self.rules)])
            except SystemExit as e:
                code = int(e.code or 0)
        return code, out.getvalue(), err.getvalue()

    def test_variable_stands_in_for_the_home_option(self) -> None:
        copy = self.home / "copy"
        (copy / ".claude").mkdir(parents=True)
        (copy / ".claude" / "CLAUDE.md").write_bytes(LOCAL.encode("utf-8"))
        self.claude.write_bytes(LOCAL.encode("utf-8"))
        with mock.patch.dict(os.environ, {sync_rules.HOME_VARIABLE: str(copy)}):
            code, out, err = self.run_without_home_option("sync", "--apply", "--app", "claude")
        self.assertEqual(code, 0, out + err)
        self.assertIn(sync_rules.START_LINE, (copy / ".claude" / "CLAUDE.md").read_text(encoding="utf-8"))
        self.assertEqual(self.claude.read_bytes(), LOCAL.encode("utf-8"))

    def test_variable_naming_a_missing_folder_stops_the_script(self) -> None:
        self.claude.write_bytes(LOCAL.encode("utf-8"))
        with mock.patch.dict(os.environ, {sync_rules.HOME_VARIABLE: str(self.home / "not-there")}):
            code, out, err = self.run_without_home_option("sync", "--apply", "--app", "claude")
        self.assertEqual(code, 2, out + err)
        self.assertIn(sync_rules.HOME_VARIABLE, out + err)
        self.assertEqual(self.claude.read_bytes(), LOCAL.encode("utf-8"))


class SyncTests(SyncTestCase):
    def test_local_part_kept_and_block_at_end(self) -> None:
        self.claude.write_bytes(LOCAL.encode("utf-8"))
        self.apply_claude()
        new = self.claude.read_text(encoding="utf-8")
        self.assertTrue(new.startswith(LOCAL))
        self.assertTrue(new.rstrip("\n").endswith(sync_rules.END_LINE))
        block = new[len(LOCAL):]
        self.assertIn(sync_rules.START_LINE, block)
        self.assertIn(WORDING, block)
        self.assertIn(TESTS, block)
        self.assertLess(block.index("wording-in-messages sha:"), block.index("tests-first sha:"))

    def test_second_apply_changes_nothing(self) -> None:
        self.claude.write_bytes(LOCAL.encode("utf-8"))
        self.apply_claude()
        first = self.claude.read_bytes()
        out = self.apply_claude()
        self.assertEqual(self.claude.read_bytes(), first)
        self.assertIn("Nothing to change", out)
        self.assertEqual(len(self.backups()), 1)

    def test_sync_without_apply_writes_nothing_and_prints_a_diff(self) -> None:
        self.claude.write_bytes(LOCAL.encode("utf-8"))
        out = self.ok("sync")
        self.assertEqual(self.claude.read_bytes(), LOCAL.encode("utf-8"))
        self.assertIn("+" + sync_rules.START_LINE, out)
        self.assertIn("(after the change)", out)
        self.assertIn("--apply", out)
        self.assertFalse((self.home / ".codex" / "AGENTS.md").exists())
        self.assertEqual(self.backups(), [])

    def test_changed_rule_replaced_and_untouched_rule_kept(self) -> None:
        self.claude.write_bytes(LOCAL.encode("utf-8"))
        self.apply_claude()
        before = self.claude.read_text(encoding="utf-8")
        changed = WORDING + "\n\nUse everyday words."
        self.set_rules({"wording-in-messages": changed, "tests-first": TESTS})
        out = self.apply_claude()
        after = self.claude.read_text(encoding="utf-8")
        self.assertIn("has changed in the rules file", out)
        self.assertIn(changed, after)
        self.assertIn(TESTS, after)
        old_tests = before[before.index("<!-- rule: tests-first"):]
        self.assertTrue(after.endswith(old_tests))
        self.assertTrue(after.startswith(LOCAL))

    def test_rule_edited_by_hand_stops_that_file(self) -> None:
        self.claude.write_bytes(LOCAL.encode("utf-8"))
        self.apply_claude()
        edited = self.claude.read_text(encoding="utf-8").replace("what to do next.", "what to do next, briefly.")
        self.claude.write_bytes(edited.encode("utf-8"))
        self.set_rules({"wording-in-messages": WORDING, "tests-first": TESTS + "\n\nAlso run the linter."})
        code, out, _ = self.run_tool("sync", "--apply", "--app", "claude")
        self.assertEqual(code, 1)
        self.assertIn('"wording-in-messages"', out)
        self.assertIn("changed by hand", out)
        self.assertIn("What to do next:", out)
        self.assertEqual(self.claude.read_bytes(), edited.encode("utf-8"))

    def test_rule_dropped_from_rules_file_is_removed(self) -> None:
        self.claude.write_bytes(LOCAL.encode("utf-8"))
        self.apply_claude()
        self.set_rules({"wording-in-messages": WORDING})
        out = self.apply_claude()
        after = self.claude.read_text(encoding="utf-8")
        self.assertIn("no longer in the rules file", out)
        self.assertNotIn("tests-first", after)
        self.assertNotIn("Tests first", after)
        self.assertIn(WORDING, after)

    def test_hand_written_copy_of_a_standard_rule_is_moved_into_the_block(self) -> None:
        text = ("# Line length\n\nLines of code stay under 100 characters.\n\n<!-- rule: wording (local) -->\n" + WORDING
                + "\n\n\n# Notes\n\nMy own notes.\n")
        self.claude.write_bytes(text.encode("utf-8"))
        out = self.apply_claude()
        after = self.claude.read_text(encoding="utf-8")
        self.assertIn("written by hand earlier", out)
        self.assertEqual(after.count("# Wording in messages"), 1)
        self.assertNotIn("<!-- rule: wording (local) -->", after)
        start = after.index(sync_rules.START_LINE)
        self.assertGreater(after.index("# Wording in messages"), start)
        self.assertTrue(after.startswith("# Line length\n\nLines of code stay under 100 characters.\n\n# Notes\n\nMy own notes.\n"))
        self.assertEqual(self.apply_claude().count("Nothing to change"), 1)

    def test_crlf_file_stays_crlf(self) -> None:
        local = LOCAL.replace("\n", "\r\n").encode("utf-8")
        self.claude.write_bytes(local)
        self.apply_claude()
        data = self.claude.read_bytes()
        self.assertTrue(data.startswith(local))
        self.assertEqual(data.count(b"\n"), data.count(b"\r\n"))
        self.assertIn(b"python -m unittest\r\n", data)
        self.assertIn("Nothing to change", self.apply_claude())

    def test_byte_order_mark_is_kept(self) -> None:
        local = sync_rules.BOM + LOCAL.encode("utf-8")
        self.claude.write_bytes(local)
        self.apply_claude()
        data = self.claude.read_bytes()
        self.assertTrue(data.startswith(local))
        self.assertEqual(data.count(sync_rules.BOM), 1)
        self.assertIn("Nothing to change", self.apply_claude())

    def test_missing_file_is_created_and_missing_app_folder_skipped(self) -> None:
        (self.home / ".copilot").rmdir()
        out = self.ok("sync", "--apply", "--app", "claude", "--app", "copilot")
        self.assertEqual(self.claude.read_bytes(), "".join(sync_rules.render_block(
            sync_rules.load_rules(self.rules), "\n")).encode("utf-8"))
        self.assertIn("Skipped", out)
        self.assertIn("probably not installed", out)
        self.assertFalse((self.home / ".copilot").exists())
        self.assertFalse((self.home / ".codex" / "AGENTS.md").exists())

    def test_codex_with_override_file_is_skipped(self) -> None:
        (self.home / ".codex" / "AGENTS.override.md").write_text("Use this instead.\n", encoding="utf-8")
        out = self.ok("sync", "--apply", "--app", "codex")
        self.assertIn("Skipped", out)
        self.assertIn("AGENTS.override.md", out)
        self.assertFalse((self.home / ".codex" / "AGENTS.md").exists())
        (self.home / ".codex" / "AGENTS.override.md").write_text("", encoding="utf-8")
        self.ok("sync", "--apply", "--app", "codex")
        self.assertTrue((self.home / ".codex" / "AGENTS.md").exists())

    def test_app_folder_from_environment_variable(self) -> None:
        elsewhere = self.home / "elsewhere"
        elsewhere.mkdir()
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(elsewhere)}):
            self.apply_claude()
        self.assertTrue((elsewhere / "CLAUDE.md").exists())
        self.assertFalse(self.claude.exists())

    def test_broken_markers_change_nothing(self) -> None:
        cases = {
            "start without end": LOCAL + "\n" + sync_rules.START_LINE + "\n",
            "end before start": LOCAL + sync_rules.END_LINE + "\n" + sync_rules.START_LINE + "\n",
            "two blocks": LOCAL + (sync_rules.START_LINE + "\n" + sync_rules.END_LINE + "\n") * 2,
            "end without start": LOCAL + sync_rules.END_LINE + "\n",
        }
        for label, text in cases.items():
            with self.subTest(label):
                self.claude.write_bytes(text.encode("utf-8"))
                code, out, _ = self.run_tool("sync", "--apply", "--app", "claude")
                self.assertEqual(code, 1)
                self.assertIn("left the file alone", out)
                self.assertEqual(self.claude.read_bytes(), text.encode("utf-8"))
        self.assertEqual(self.backups(), [])

    def test_backup_holds_the_old_content(self) -> None:
        self.claude.write_bytes(LOCAL.encode("utf-8"))
        out = self.apply_claude()
        copies = self.backups()
        self.assertEqual(len(copies), 1)
        self.assertEqual(copies[0].name, "claude-CLAUDE.md")
        self.assertEqual(copies[0].read_bytes(), LOCAL.encode("utf-8"))
        self.assertIn(str(copies[0]), out)
        self.assertEqual([p.name for p in (self.home / ".claude").iterdir()], ["CLAUDE.md"])

    def test_print_block(self) -> None:
        self.claude.write_bytes(LOCAL.encode("utf-8"))
        out = self.ok("print-block")
        self.apply_claude()
        self.assertTrue(self.claude.read_text(encoding="utf-8").endswith(out))


class NameTests(SyncTestCase):
    def test_name_adds_only_the_comment_line(self) -> None:
        self.claude.write_bytes(LOCAL.encode("utf-8"))
        out = self.ok("name", "--app", "claude", "--heading", "  Notes ", "--as", "my-notes")
        self.assertIn("<!-- rule: my-notes (local) -->", out)
        self.assertEqual(self.claude.read_bytes(), LOCAL.encode("utf-8"))
        self.ok("name", "--app", "claude", "--heading", "Notes", "--as", "my-notes", "--apply")
        expected = LOCAL.replace("# Notes\n", "<!-- rule: my-notes (local) -->\n# Notes\n")
        self.assertEqual(self.claude.read_bytes(), expected.encode("utf-8"))
        self.assertEqual(len(self.backups()), 1)

    def test_name_refusals(self) -> None:
        self.claude.write_bytes(LOCAL.encode("utf-8"))
        code, _, err = self.run_tool("name", "--app", "claude", "--heading", "Notes", "--as", "line-length")
        self.assertEqual(code, 2)
        self.assertIn("already used", err)
        code, _, err = self.run_tool("name", "--app", "claude", "--heading", "Notes", "--as", "tests-first")
        self.assertEqual(code, 2)
        self.assertIn("standard rule", err)
        code, _, err = self.run_tool("name", "--app", "claude", "--heading", "Nowhere", "--as", "my-notes")
        self.assertEqual(code, 2)
        self.assertIn('"Line length"', err)
        self.assertIn('"Notes"', err)
        code, _, _ = self.run_tool("name", "--app", "claude", "--heading", "Notes", "--as", "Bad_Name")
        self.assertEqual(code, 2)
        code, out, _ = self.run_tool("name", "--app", "claude", "--heading", "Line length", "--as", "other")
        self.assertEqual(code, 1)
        self.assertIn("already has the name \"line-length\"", out)
        self.assertEqual(self.claude.read_bytes(), LOCAL.encode("utf-8"))
        self.assertEqual(self.backups(), [])


class StatusTests(SyncTestCase):
    def test_status_json(self) -> None:
        self.claude.write_bytes(LOCAL.encode("utf-8"))
        self.set_rules({"wording-in-messages": WORDING})
        self.apply_claude()
        text = self.claude.read_text(encoding="utf-8")
        self.claude.write_bytes((text + "\n# After\n\nLate note.\n").encode("utf-8"))
        self.set_rules({"wording-in-messages": WORDING + "\n\nMore.", "tests-first": TESTS})
        (self.home / ".copilot").rmdir()
        out = json.loads(self.ok("status", "--json"))
        apps = {a["app"]: a for a in out["apps"]}
        self.assertEqual(apps["copilot"]["state"], "skipped")
        self.assertEqual(apps["codex"]["state"], "missing")
        self.assertEqual({r["state"] for r in apps["codex"]["rules"]}, {"missing"})
        rows = apps["claude"]["rules"]
        self.assertEqual(apps["claude"]["state"], "present")
        self.assertEqual(rows, [
            {"name": "line-length", "heading": "Line length", "kind": "local", "state": None},
            {"name": None, "heading": "Notes", "kind": "local", "state": None},
            {"name": "wording-in-messages", "heading": "Wording in messages", "kind": "standard",
             "state": "behind"},
            {"name": None, "heading": "After", "kind": "local", "state": None},
            {"name": "tests-first", "heading": "Tests first", "kind": "standard", "state": "missing"},
        ])

    def test_status_text_and_hand_edit(self) -> None:
        self.claude.write_bytes(LOCAL.encode("utf-8"))
        self.apply_claude()
        edited = self.claude.read_text(encoding="utf-8").replace("Run the tests", "Always run the tests")
        self.claude.write_bytes(edited.encode("utf-8"))
        code, out, _ = self.run_tool("status", "--app", "claude")
        self.assertEqual(code, 1)
        self.assertIn("(no name yet)", out)
        self.assertIn("tests-first: \"Tests first\" (standard, edited by hand)", out)
        self.assertIn("wording-in-messages: \"Wording in messages\" (standard, in step)", out)


class BadRulesFileTests(SyncTestCase):
    def check_refused(self, text: str, words: str) -> None:
        self.rules.write_text(text, encoding="utf-8")
        self.claude.write_bytes(LOCAL.encode("utf-8"))
        code, out, err = self.run_tool("sync", "--apply")
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn(words, err)
        self.assertEqual(self.claude.read_bytes(), LOCAL.encode("utf-8"))

    def test_duplicate_name(self) -> None:
        text = rules_text({"wording-in-messages": WORDING}) + "\n" + rules_text({"wording-in-messages": TESTS})
        self.check_refused(text, "appears a second time")

    def test_no_fenced_block(self) -> None:
        self.check_refused("## wording-in-messages\n\nJust text, no block.\n", "no fenced block")

    def test_bad_name(self) -> None:
        self.check_refused(rules_text({"Wording_Rule": WORDING}), "not a usable rule name")

    def test_missing_rules_file(self) -> None:
        self.rules.unlink()
        code, _, err = self.run_tool("status")
        self.assertEqual(code, 2)
        self.assertIn("does not exist", err)


class CommandLineTests(unittest.TestCase):
    def clean_env(self, home: str) -> Dict[str, str]:
        env = {k: v for k, v in os.environ.items() if k not in APP_VARIABLES}
        env.update({"HOME": home, "USERPROFILE": home})
        return env

    def test_help(self) -> None:
        done = subprocess.run([sys.executable, str(SCRIPT), "--help"], capture_output=True, text=True,
                              encoding="utf-8", timeout=60)
        self.assertEqual(done.returncode, 0)
        self.assertIn("usage: sync_rules.py", done.stdout)
        for command in ("status", "sync", "name", "print-block"):
            self.assertIn(command, done.stdout)

    def test_wrong_usage_exit_code(self) -> None:
        with tempfile.TemporaryDirectory() as home:
            done = subprocess.run([sys.executable, str(SCRIPT), "name", "--home", home, "--heading", "X", "--as",
                                   "x"], capture_output=True, text=True, env=self.clean_env(home), timeout=60)
        self.assertEqual(done.returncode, 2)
        self.assertIn("exactly one --app", done.stderr)


if __name__ == "__main__":
    unittest.main()
