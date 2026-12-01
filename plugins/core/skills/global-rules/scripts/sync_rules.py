#!/usr/bin/env python3
"""Keep the global instruction files of Claude Code, Codex and GitHub Copilot in step with one list of standard rules.

The files, per app (the folder named by the environment variable wins when it is set):
  claude   <home>/.claude/CLAUDE.md                     or $CLAUDE_CONFIG_DIR/CLAUDE.md
  codex    <home>/.codex/AGENTS.md                      or $CODEX_HOME/AGENTS.md
  copilot  <home>/.copilot/copilot-instructions.md      or $COPILOT_HOME/copilot-instructions.md
<home> is --home when given, else the folder named by the environment variable GLOBAL_RULES_HOME, else the user's
home folder. The variable is for trying the script on a copy of the files. An app whose folder does not exist is skipped. Codex is
skipped when a non-empty AGENTS.override.md sits next to AGENTS.md, because Codex then reads only that file.

The standard rules come from a rules file (default: references/standard-rules.md in the skill). Each rule there is
a section headed "## <name>"; the first fenced block opened with ```markdown in the section is the rule's text.

In each instruction file the script owns one block at the end, between the line
  <!-- standard rules: start. ... -->
and the line
  <!-- standard rules: end -->
Each rule in the block sits under a line "<!-- rule: NAME sha:HASH -->", where HASH is a short hash of the text as
written. Everything outside the block belongs to the user and is copied byte for byte, except that a section with
exactly the text of a standard rule is moved into the block (it was written by hand before), and the `name` command
adds a comment line "<!-- rule: NAME (local) -->" above a section.

Exit codes: 0 done; 1 a file needs a person (a rule changed by hand inside the block, broken block lines, a file that
cannot be read or written); 2 the script could not run (wrong usage, a rules file that cannot be read or is wrong).

Python 3.9 or later, standard library only.
"""
from __future__ import annotations

import argparse
import datetime
import difflib
import hashlib
import json
import os
import re
import stat
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

APPS = ("claude", "codex", "copilot")
HOME_VARIABLE = "GLOBAL_RULES_HOME"  # stands in for --home, for trying the script on a copy of the files
APP_NAMES = {"claude": "Claude Code", "codex": "Codex", "copilot": "GitHub Copilot"}
APP_PLACES = {  # environment variable, folder under the home folder, file name
    "claude": ("CLAUDE_CONFIG_DIR", ".claude", "CLAUDE.md"),
    "codex": ("CODEX_HOME", ".codex", "AGENTS.md"),
    "copilot": ("COPILOT_HOME", ".copilot", "copilot-instructions.md"),
}
NAME_PATTERN = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
START_PREFIX = "<!-- standard rules: start"
START_LINE = ("<!-- standard rules: start. Managed by the skill global-rules. "
              "Change the skill's rules file, not this block. -->")
END_LINE = "<!-- standard rules: end -->"
BLOCK_RULE = re.compile(r"^<!-- rule: (\S+) sha:([0-9a-f]+) -->$")
ANY_RULE_COMMENT = re.compile(r"^<!--\s*rule:\s*([^\s>]+)[^>]*-->$")
HEADING = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t]*$")
RULES_HEADING = re.compile(r"^##[ \t]+(.*?)[ \t]*$")
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
BOM = b"\xef\xbb\xbf"
HASH_LENGTH = 12
BEFORE_FIRST_HEADING = "(text before the first heading)"


class Problem(Exception):
    """A failure explained in three parts: what happened, why it matters, what to do next."""

    def __init__(self, what: str, why: str, next_step: str, code: int = 1) -> None:
        super().__init__(what)
        self.what = what
        self.why = why
        self.next_step = next_step
        self.code = code

    def text(self) -> str:
        return f"{self.what}\nWhy it matters: {self.why}\nWhat to do next: {self.next_step}"

    def as_dict(self) -> Dict[str, str]:
        return {"what": self.what, "why": self.why, "next": self.next_step}


# ---------------------------------------------------------------- text helpers


def split_lines(text: str) -> List[str]:
    """Lines with their endings kept. Only \\n ends a line; a \\r before it stays part of the ending."""
    parts = text.split("\n")
    lines = [p + "\n" for p in parts[:-1]]
    if parts[-1]:
        lines.append(parts[-1])
    return lines


def bare(line: str) -> str:
    """The line without its ending."""
    if line.endswith("\n"):
        line = line[:-1]
    if line.endswith("\r"):
        line = line[:-1]
    return line


def line_ending(lines: Sequence[str]) -> str:
    """The ending of the first line that has one; LF for a file with none."""
    for line in lines:
        if line.endswith("\r\n"):
            return "\r\n"
        if line.endswith("\n"):
            return "\n"
    return "\n"


def clean_text(lines: Sequence[str]) -> str:
    """Text with LF line endings and without blank lines at either end, for comparing and hashing."""
    rows = [bare(line) for line in lines]
    while rows and not rows[0].strip():
        rows.pop(0)
    while rows and not rows[-1].strip():
        rows.pop()
    return "\n".join(rows)


def short_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:HASH_LENGTH]


def fence_flags(lines: Sequence[str]) -> List[bool]:
    """For each line, whether it is part of a fenced code block (the fence lines included)."""
    flags: List[bool] = []
    inside: Optional[Tuple[str, int]] = None
    for line in lines:
        match = FENCE.match(bare(line))
        if inside is None:
            if match:
                inside = (match.group(1)[0], len(match.group(1)))
            flags.append(match is not None)
        else:
            flags.append(True)
            if (match and match.group(1)[0] == inside[0] and len(match.group(1)) >= inside[1]
                    and not match.group(2).strip()):
                inside = None
    return flags


def first_heading(text: str) -> Optional[str]:
    for row in text.split("\n"):
        match = HEADING.match(row)
        if match:
            return (match.group(2) or "").strip()
    return None


# ---------------------------------------------------------------- the rules file


class Rule:
    def __init__(self, name: str, text: str) -> None:
        self.name = name
        self.text = text
        self.digest = short_hash(text)
        self.heading = first_heading(text)


def default_rules_file() -> Path:
    return Path(__file__).resolve().parent.parent / "references" / "standard-rules.md"


def load_rules(path: Path) -> List[Rule]:
    """Read the rules file. Any mistake in it stops the script with exit code 2."""
    try:
        text = path.read_bytes().decode("utf-8-sig")
    except FileNotFoundError:
        raise Problem(f"The rules file {path} does not exist.",
                      "The standard rules are taken from this file, so there is nothing to compare the "
                      "instruction files with. Nothing was changed.",
                      "Check the path, or give the right file with --rules FILE, and run the command again.", 2)
    except OSError as e:
        raise Problem(f"The rules file {path} could not be read ({e.strerror or e}).",
                      "The standard rules are taken from this file. Nothing was changed.",
                      "Make sure the file can be read, then run the command again.", 2)
    except UnicodeDecodeError:
        raise Problem(f"The rules file {path} is not UTF-8 text.",
                      "The rules have to be copied word for word, which needs the file's encoding. "
                      "Nothing was changed.",
                      "Save the file as UTF-8 and run the command again.", 2)
    lines = split_lines(text)
    flags = fence_flags(lines)
    sections: List[Tuple[str, int, List[str]]] = []  # name, line number, body lines
    for index, line in enumerate(lines):
        match = None if flags[index] else RULES_HEADING.match(bare(line))
        if match:
            sections.append((match.group(1), index + 1, []))
        elif sections:
            sections[-1][2].append(line)

    mistakes: List[str] = []
    rules: List[Rule] = []
    seen: Dict[str, int] = {}
    for name, number, body in sections:
        if not NAME_PATTERN.match(name):
            mistakes.append(f'line {number}: the heading "## {name}" is not a usable rule name. A name is made of '
                            "lower-case letters and digits, with single hyphens between words, such as "
                            "wording-in-messages.")
            continue
        if name in seen:
            mistakes.append(f'line {number}: the rule "{name}" appears a second time (first on line {seen[name]}). '
                            "Each rule needs its own name.")
            continue
        seen[name] = number
        rule_text, why_not = markdown_block(body)
        if rule_text is None:
            mistakes.append(f'line {number}: the rule "{name}" {why_not}')
            continue
        rules.append(Rule(name, rule_text))
    if not mistakes and not rules:
        mistakes.append("the file holds no rules. Each rule is a section headed \"## <name>\" with the rule's text "
                        "in a fenced block opened with ```markdown.")
    if mistakes:
        raise Problem(f"The rules file {path} has mistakes:\n  - " + "\n  - ".join(mistakes),
                      "The script copies rules from this file into every instruction file, so it does not go on "
                      "with a file it cannot read without guessing. Nothing was changed.",
                      "Correct the rules file and run the command again.", 2)
    return rules


def markdown_block(body: Sequence[str]) -> Tuple[Optional[str], str]:
    """The text of the first fenced block opened with ```markdown, or None and the reason."""
    inside: Optional[Tuple[str, int]] = None
    collected: Optional[List[str]] = None
    for line in body:
        match = FENCE.match(bare(line))
        closes = (inside is not None and match is not None and match.group(1)[0] == inside[0]
                  and len(match.group(1)) >= inside[1] and not match.group(2).strip())
        if collected is not None:
            if closes:
                text = clean_text(collected)
                if not text:
                    return None, "has an empty ```markdown block. Put the rule's text inside it."
                return text, ""
            collected.append(line)
        elif inside is not None:
            if closes:
                inside = None
        elif match:
            inside = (match.group(1)[0], len(match.group(1)))
            if match.group(2).strip().lower() == "markdown":
                collected = []
    if collected is not None:
        return None, "has a ```markdown block that is never closed. Add the closing fence line."
    return None, "has no fenced block opened with ```markdown, so there is no text to copy. Add one."


def render_block(rules: Sequence[Rule], nl: str) -> List[str]:
    rows = [START_LINE, ""]
    for rule in rules:
        rows.append(f"<!-- rule: {rule.name} sha:{rule.digest} -->")
        rows.extend(rule.text.split("\n"))
        rows.append("")
    rows.append(END_LINE)
    return [row + nl for row in rows]


# ---------------------------------------------------------------- one instruction file


class Section:
    """Part of the user's text: from a heading of the top level used outside the block up to the next one."""

    def __init__(self, begin: int, heading_at: Optional[int], end: int, name: Optional[str],
                 heading: Optional[str], text: str) -> None:
        self.begin = begin            # first line, the rule comment line above the heading included
        self.heading_at = heading_at  # line of the heading; None for text before the first heading
        self.end = end
        self.name = name
        self.heading = heading
        self.text = text


class Entry:
    """One rule inside the block."""

    def __init__(self, name: str, recorded: str, at: int) -> None:
        self.name = name
        self.recorded = recorded
        self.at = at
        self.lines: List[str] = []
        self.text = ""
        self.state = ""


class Report:
    def __init__(self, app: str, path: Path) -> None:
        self.app = app
        self.path = path
        self.state = "present"            # present, missing or skipped
        self.reason = ""                  # why it was skipped
        self.problems: List[Problem] = []  # things a person has to settle; the file is then left alone
        self.broken = False               # the block lines are broken or the file cannot be read
        self.notes: List[str] = []
        self.rows: List[Dict[str, Any]] = []
        self.old: Optional[bytes] = None
        self.new: Optional[bytes] = None
        self.lines: List[str] = []
        self.nl = "\n"
        self.bom = False
        self.sections: List[Section] = []
        self.entries: List[Entry] = []


def app_file(app: str, home: Path) -> Path:
    variable, folder, name = APP_PLACES[app]
    value = os.environ.get(variable, "")
    return (Path(value).expanduser() if value else home / folder) / name


def headings_in(lines: Sequence[str], lo: int, hi: int) -> List[Tuple[int, int, str]]:
    """(line, level, text) of each heading in lines[lo:hi] that is not inside a fenced block."""
    flags = fence_flags(lines[lo:hi])
    found = []
    for offset, flag in enumerate(flags):
        match = None if flag else HEADING.match(bare(lines[lo + offset]))
        if match:
            found.append((lo + offset, len(match.group(1)), (match.group(2) or "").strip()))
    return found


def find_sections(lines: Sequence[str], lo: int, hi: int, level: int) -> List[Section]:
    tops = [(at, text) for at, lv, text in headings_in(lines, lo, hi) if lv == level]
    begins = []
    for at, _ in tops:
        above = at - 1
        if above >= lo and ANY_RULE_COMMENT.match(bare(lines[above]).strip()):
            begins.append(above)
        else:
            begins.append(at)
    sections: List[Section] = []
    first = begins[0] if begins else hi
    if first > lo:
        sections.append(Section(lo, None, first, None, None, clean_text(lines[lo:first])))
    for k, (at, text) in enumerate(tops):
        end = begins[k + 1] if k + 1 < len(tops) else hi
        name = None
        if begins[k] != at:
            match = ANY_RULE_COMMENT.match(bare(lines[begins[k]]).strip())
            name = match.group(1) if match else None
        sections.append(Section(begins[k], at, end, name, text, clean_text(lines[at:end])))
    return sections


def read_override(folder: Path) -> bool:
    override = folder / "AGENTS.override.md"
    try:
        return override.is_file() and bool(override.read_bytes().decode("utf-8-sig", "replace").strip())
    except OSError:
        return True  # it is there but cannot be read: do not guess that Codex ignores it


def analyse(app: str, path: Path, rules: Sequence[Rule], rules_path: Path) -> Report:
    """Look at one app's file and work out what sync would write. Writes nothing."""
    report = Report(app, path)
    folder = path.parent
    label = APP_NAMES[app]
    variable = APP_PLACES[app][0]
    if not folder.is_dir():
        report.state = "skipped"
        report.reason = (f"The folder {folder} does not exist, so {label} is probably not installed on this "
                         f"computer. Its instructions file was left alone. If {label} is installed and keeps its "
                         f"settings somewhere else, set {variable} to that folder and run the command again.")
        return report
    if app == "codex" and read_override(folder):
        report.state = "skipped"
        report.reason = (f"{folder / 'AGENTS.override.md'} is not empty. While it has text, Codex reads only that "
                         f"file and ignores {path.name}, so putting the standard rules into {path.name} would have "
                         "no effect. Codex was left alone. To use the standard rules in Codex, move what you need "
                         "from AGENTS.override.md into AGENTS.md, empty or delete AGENTS.override.md, and run the "
                         "command again.")
        return report
    by_name = {rule.name: rule for rule in rules}
    by_text = {rule.text: rule for rule in rules}

    if not path.exists():
        report.state = "missing"
        report.new = "".join(render_block(rules, "\n")).encode("utf-8")
        for rule in rules:
            report.rows.append({"name": rule.name, "heading": rule.heading, "kind": "standard", "state": "missing"})
        report.notes.append(f"{path.name} does not exist yet; sync creates it with the standard rules.")
        return report

    try:
        data = path.read_bytes()
    except OSError as e:
        report.broken = True
        report.problems.append(Problem(
            f"{path} could not be read ({e.strerror or e}).",
            "The script cannot tell which rules are in it, so it was left alone.",
            "Make sure the file can be read, then run the command again."))
        return report
    report.old = data
    report.bom = data.startswith(BOM)
    try:
        text = data[len(BOM):].decode("utf-8") if report.bom else data.decode("utf-8")
    except UnicodeDecodeError:
        report.broken = True
        report.problems.append(Problem(
            f"{path} is not UTF-8 text.",
            "The script only edits UTF-8 files, so that nothing else in the file is damaged. It was left alone.",
            "Save the file as UTF-8 (your editor's 'Save with encoding' does this) and run the command again."))
        return report
    lines = split_lines(text)
    report.lines = lines
    report.nl = line_ending(lines)

    starts = [i for i, line in enumerate(lines) if bare(line).strip().startswith(START_PREFIX)]
    ends = [i for i, line in enumerate(lines) if bare(line).strip() == END_LINE]
    broken = None
    if len(starts) > 1 or len(ends) > 1:
        broken = (f"{path} has {len(starts)} start lines and {len(ends)} end lines of the standard rules block; "
                  "there must be one of each")
    elif starts and not ends:
        broken = f"{path} has the start line of the standard rules block (line {starts[0] + 1}) but no end line"
    elif ends and not starts:
        broken = f"{path} has the end line of the standard rules block (line {ends[0] + 1}) but no start line"
    elif starts and ends[0] < starts[0]:
        broken = (f"In {path} the end line of the standard rules block (line {ends[0] + 1}) comes before its "
                  f"start line (line {starts[0] + 1})")
    if broken:
        report.broken = True
        report.problems.append(Problem(
            broken + ".",
            "The script only replaces what lies between one start line and one end line. With these lines out "
            "of order it cannot tell your text from the standard rules, so it left the file alone.",
            f"Open the file and fix the lines that start with \"{START_PREFIX}\" and \"{END_LINE}\": keep one "
            "of each, start first, or delete both together with the standard rules between them. Then run the "
            "command again; sync writes a fresh block."))
        return report

    start = starts[0] if starts else len(lines)
    end = ends[0] if ends else len(lines) - 1
    regions = [(0, start), (end + 1, len(lines))]
    levels = [lv for lo, hi in regions for _, lv, _ in headings_in(lines, lo, hi)]
    level = min(levels) if levels else 1
    before = find_sections(lines, *regions[0], level)
    after = find_sections(lines, *regions[1], level)
    report.sections = before + after

    # The rules inside the block.
    stray: List[int] = []
    current: Optional[Entry] = None
    if starts:
        for i in range(start + 1, end):
            match = BLOCK_RULE.match(bare(lines[i]).strip())
            if match:
                current = Entry(match.group(1), match.group(2), i)
                report.entries.append(current)
            elif current is None:
                if bare(lines[i]).strip():
                    stray.append(i)
            else:
                current.lines.append(lines[i])
    names_in_block: Dict[str, int] = {}
    for entry in report.entries:
        entry.text = clean_text(entry.lines)
        standard = by_name.get(entry.name)
        if standard is not None and entry.text == standard.text:
            entry.state = "in step"
        elif short_hash(entry.text) != entry.recorded:
            entry.state = "edited by hand"
            keep_it = ("move your version above the start line as a section of your own" if standard else
                       "move it above the start line as a section of your own")
            report.problems.append(Problem(
                f"The standard rule \"{entry.name}\" in {path} (line {entry.at + 1}) was changed by hand inside "
                "the standard rules block.",
                "Sync would overwrite that change, so it left the whole file alone.",
                f"To keep the change only in this file, {keep_it}. To make it the standard everywhere, put it into "
                f"the rules file {rules_path}. Then delete the rule's comment line and text from the block and run "
                "the command again; sync writes the standard text back."))
        elif standard is None:
            entry.state = "no longer in the rules file"
            report.notes.append(f"The rule \"{entry.name}\" is no longer in the rules file, so it is taken out of "
                                "the block.")
        else:
            entry.state = "behind"
            report.notes.append(f"The rule \"{entry.name}\" has changed in the rules file; the block gets the new "
                                "text.")
        if entry.name in names_in_block:
            report.problems.append(Problem(
                f"The rule \"{entry.name}\" appears twice in the standard rules block of {path} (lines "
                f"{names_in_block[entry.name] + 1} and {entry.at + 1}).",
                "The block should hold each rule once; a second copy was most likely pasted by hand, and the "
                "script will not guess which one you meant. The file was left alone.",
                "Delete one copy, together with its comment line, and run the command again."))
        names_in_block.setdefault(entry.name, entry.at)
    if stray:
        report.problems.append(Problem(
            f"{path} has text inside the standard rules block, on line {stray[0] + 1}, that belongs to no rule.",
            "Everything in the block is rewritten by sync, so this text would be lost. The file was left alone.",
            "Move that text above the start line of the block, where it is kept as your own, and run the command "
            "again."))

    # Sections written by hand with exactly a standard rule's text move into the block.
    adopted: List[Tuple[Section, Rule]] = []
    for section in report.sections:
        rule = by_text.get(section.text) if section.text else None
        if rule is not None:
            adopted.append((section, rule))
            where = f"The section \"{section.heading}\"" if section.heading else "The text before the first heading"
            report.notes.append(f"{where} has exactly the text of the standard rule \"{rule.name}\". It was "
                                "written by hand earlier, so sync moves it into the standard rules block, where it "
                                "is kept once.")
    adopted_ids = {id(section): rule for section, rule in adopted}
    in_block = {entry.name for entry in report.entries}
    for rule in rules:
        if rule.name not in in_block and rule.name not in {r.name for r in adopted_ids.values()}:
            report.notes.append(f"The standard rule \"{rule.name}\" is not in the file yet; sync adds it.")

    # What status shows, in the order of the file.
    def section_row(section: Section) -> Optional[Dict[str, Any]]:
        if not section.text:
            return None
        heading = section.heading if section.heading is not None else BEFORE_FIRST_HEADING
        rule = adopted_ids.get(id(section))
        if rule is not None:
            return {"name": rule.name, "heading": heading, "kind": "standard",
                    "state": "written by hand outside the block"}
        return {"name": section.name, "heading": heading, "kind": "local", "state": None}

    rows = [section_row(s) for s in before]
    rows += [{"name": e.name, "heading": first_heading(e.text), "kind": "standard", "state": e.state}
             for e in report.entries]
    rows += [section_row(s) for s in after]
    shown = {row["name"] for row in rows if row and row["kind"] == "standard"}
    rows += [{"name": r.name, "heading": r.heading, "kind": "standard", "state": "missing"}
             for r in rules if r.name not in shown]
    report.rows = [row for row in rows if row]

    if report.problems:
        return report
    removed = set()
    for section, _ in adopted:
        removed.update(range(section.begin, section.end))
    kept_before = [lines[i] for i in range(0, start) if i not in removed]
    kept_after = [lines[i] for i in range(end + 1, len(lines)) if i not in removed]
    if kept_before:
        if not kept_before[-1].endswith("\n"):
            kept_before[-1] += report.nl
        if bare(kept_before[-1]).strip():
            kept_before.append(report.nl)
    new_text = "".join(kept_before + render_block(rules, report.nl) + kept_after)
    report.new = (BOM if report.bom else b"") + new_text.encode("utf-8")
    return report


# ---------------------------------------------------------------- writing


def write_atomic(path: Path, data: bytes) -> None:
    """Write to a temporary file next to the target, then put it in place in one step."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp = tempfile.mkstemp(dir=str(path.parent), prefix="." + path.name + ".", suffix=".part")
    try:
        with os.fdopen(handle, "wb") as f:
            f.write(data)
        if path.exists():
            os.chmod(temp, stat.S_IMODE(os.stat(path).st_mode))
        else:
            mask = os.umask(0)
            os.umask(mask)
            os.chmod(temp, 0o666 & ~mask)
        os.replace(temp, path)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


class Writer:
    """Writes changed files, each after saving a copy of the old one."""

    def __init__(self, home: Path) -> None:
        self.folder = (home / ".config" / "agent-plugins" / "backups" / "global-rules"
                       / datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ"))

    def backup(self, app: str, path: Path, data: bytes) -> Path:
        target = self.folder / f"{app}-{path.name}"
        number = 1
        while target.exists():
            target = self.folder / f"{app}-{path.name}.{number}"
            number += 1
        write_atomic(target, data)
        return target

    def write(self, report: Report, data: bytes) -> List[str]:
        """Write the file; returns the lines to print. Raises Problem when it fails."""
        said = []
        try:
            if report.old is not None:
                copy = self.backup(report.app, report.path, report.old)
                said.append(f"  A copy of the file as it was is saved at {copy}")
            write_atomic(report.path, data)
        except OSError as e:
            raise Problem(f"{report.path} could not be written ({e.strerror or e}).",
                          "The file still holds its old text: the script writes a new copy next to it and only "
                          "then puts it in place.",
                          "Make sure the folder can be written to (and the file is not open in a program that "
                          "locks it), then run the command again.")
        said.append(f"  Wrote {report.path}")
        return said


def diff(report: Report, data: bytes) -> List[str]:
    old = report.old or b""
    old_text = old[len(BOM):] if old.startswith(BOM) else old
    new_text = data[len(BOM):] if data.startswith(BOM) else data
    a = [bare(line) for line in split_lines(old_text.decode("utf-8"))]
    b = [bare(line) for line in split_lines(new_text.decode("utf-8"))]
    now = f"{report.path} (now)" if report.old is not None else f"{report.path} (does not exist yet)"
    return list(difflib.unified_diff(a, b, fromfile=now, tofile=f"{report.path} (after the change)", lineterm=""))


def indent(text: str) -> str:
    return "\n".join("  " + row for row in text.split("\n"))


# ---------------------------------------------------------------- commands


def selected_apps(args: argparse.Namespace) -> List[str]:
    chosen = args.app or list(APPS)
    return [app for app in APPS if app in chosen]


def home_folder(args: argparse.Namespace) -> Path:
    given, source = args.home, "--home"
    if not given and os.environ.get(HOME_VARIABLE, "").strip():
        given, source = os.environ[HOME_VARIABLE].strip(), f"the environment variable {HOME_VARIABLE}"
    if given:
        home = Path(given).expanduser()
        if not home.is_dir():
            raise Problem(f"The folder given with {source}, {home}, does not exist.",
                          "The instruction files are looked for under that folder, so nothing can be checked.",
                          f"Give an existing folder, or leave out --home and unset {HOME_VARIABLE} to use your home "
                          "folder.", 2)
        return home.resolve()
    return Path.home()


def rules_path(args: argparse.Namespace) -> Path:
    return Path(args.rules).expanduser().resolve() if args.rules else default_rules_file()


def analyse_all(args: argparse.Namespace) -> Tuple[Path, Path, List[Rule], List[Report]]:
    home = home_folder(args)
    path = rules_path(args)
    rules = load_rules(path)
    reports = [analyse(app, app_file(app, home), rules, path) for app in selected_apps(args)]
    return home, path, rules, reports


def cmd_status(args: argparse.Namespace) -> int:
    _, path, _, reports = analyse_all(args)
    if args.json:
        out = {"rules_file": str(path), "apps": []}
        for r in reports:
            out["apps"].append({"app": r.app, "path": str(r.path), "state": r.state, "reason": r.reason or None,
                                "problems": [p.as_dict() for p in r.problems], "rules": r.rows})
        print(json.dumps(out, indent=2, ensure_ascii=False))
    else:
        print(f"Standard rules come from {path}")
        for r in reports:
            print(f"\n{r.app}: {r.path}")
            if r.state == "skipped":
                print(indent("Skipped. " + r.reason))
                continue
            print("  The file does not exist yet; sync --apply creates it." if r.state == "missing"
                  else "  The file is there.")
            for row in r.rows:
                name = row["name"] or "(no name yet)"
                kind = "local" if row["kind"] == "local" else f"standard, {row['state']}"
                heading = f'"{row["heading"]}"' if row["heading"] is not None else "(no heading)"
                print(f"  - {name}: {heading} ({kind})")
            for p in r.problems:
                print(indent(p.text()))
    return 1 if any(r.problems for r in reports) else 0


def cmd_sync(args: argparse.Namespace) -> int:
    home, _, _, reports = analyse_all(args)
    writer = Writer(home)
    code = 0
    pending = False
    for r in reports:
        print(f"{r.app}: {r.path}")
        if r.state == "skipped":
            print(indent("Skipped. " + r.reason))
            continue
        if r.problems:
            code = 1
            for p in r.problems:
                print(indent(p.text()))
            continue
        if r.new is None or r.new == r.old:
            print("  Already in step with the rules file. Nothing to change.")
            continue
        for note in r.notes:
            print(indent(note))
        for row in diff(r, r.new):
            print(row)
        if args.apply:
            try:
                for row in writer.write(r, r.new):
                    print(row)
            except Problem as p:
                code = 1
                print(indent(p.text()))
        else:
            pending = True
    if pending:
        print("\nNothing was written. Run the same command with --apply to make these changes.")
    return code


def cmd_name(args: argparse.Namespace) -> int:
    home = home_folder(args)
    path = rules_path(args)
    rules = load_rules(path)
    name = args.as_name
    if not NAME_PATTERN.match(name):
        raise Problem(f"\"{name}\" cannot be used as a rule name.",
                      "Names are written into the file and compared exactly, so they keep to one simple form.",
                      "Use lower-case letters and digits with single hyphens between words, such as line-length.", 2)
    if name in {rule.name for rule in rules}:
        raise Problem(f"\"{name}\" is the name of a standard rule in {path}.",
                      "A section of your own with that name would be mistaken for the standard rule.",
                      "Pick another name for your section.", 2)
    app = args.app[0]
    report = analyse(app, app_file(app, home), rules, path)
    if report.state == "skipped":
        raise Problem(f"{APP_NAMES[app]} was skipped, so there is no file to name a section in.", report.reason,
                      "Pick another app with --app.", 2)
    if report.broken:
        for p in report.problems:
            print(p.text(), file=sys.stderr)
        return 1
    used = {m.group(1) for m in (ANY_RULE_COMMENT.match(bare(line).strip()) for line in report.lines) if m}
    if name in used:
        raise Problem(f"The name \"{name}\" is already used in {report.path}.",
                      "Each rule in a file needs its own name, or the two could not be told apart.",
                      "Pick another name.", 2)
    wanted = args.heading.strip()
    matches = [s for s in report.sections if s.heading_at is not None and s.heading == wanted]
    if not matches:
        headings = [s.heading for s in report.sections if s.heading_at is not None]
        listing = ("\n  " + "\n  ".join(f'"{h}"' for h in headings)) if headings else " none"
        raise Problem(f"{report.path} has no section with the heading \"{wanted}\". The headings that can be named "
                      f"are:{listing}",
                      "Only a section of the top heading level outside the standard rules block can be named.",
                      "Run the command again with one of these headings, written after the # marks.", 2)
    if len(matches) > 1:
        raise Problem(f"{report.path} has {len(matches)} sections with the heading \"{wanted}\".",
                      "The script cannot tell which one you mean, so it changed nothing.",
                      "Change one of the headings so that each is different, then run the command again.")
    section = matches[0]
    if section.name is not None:
        print(f"The section \"{wanted}\" in {report.path} already has the name \"{section.name}\". Nothing was "
              "changed.")
        if section.name == name:
            return 0
        print("To rename it, change the name in the comment line above its heading by hand.")
        return 1
    line = f"<!-- rule: {name} (local) -->"
    lines = list(report.lines)
    lines.insert(section.heading_at, line + report.nl)
    data = (BOM if report.bom else b"") + "".join(lines).encode("utf-8")
    print(f"Adds this line above the heading \"{wanted}\" in {report.path}:\n  {line}")
    for row in diff(report, data):
        print(row)
    if args.apply:
        try:
            for row in Writer(home).write(report, data):
                print(row)
        except Problem as p:
            print(p.text())
            return 1
    else:
        print("\nNothing was written. Run the same command with --apply to add the line.")
    return 0


def cmd_print_block(args: argparse.Namespace) -> int:
    rules = load_rules(rules_path(args))
    sys.stdout.write("".join(render_block(rules, "\n")))
    return 0


# ---------------------------------------------------------------- command line


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sync_rules.py",
        description="Keep the global instruction files of Claude Code (claude), Codex (codex) and GitHub Copilot "
        "(copilot) in step with one list of standard rules. The rules sit in a block at the end of each file; "
        "everything else in the file is left as it is.",
        epilog="Files: <home>/.claude/CLAUDE.md (or $CLAUDE_CONFIG_DIR/CLAUDE.md), <home>/.codex/AGENTS.md (or "
        "$CODEX_HOME/AGENTS.md), <home>/.copilot/copilot-instructions.md (or $COPILOT_HOME/copilot-instructions.md). "
        "Exit codes: 0 done; 1 a file needs a person; 2 the script could not run.")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")
    sub.required = True

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--home", metavar="DIR", help="look for the apps' folders here instead of your home folder")
    common.add_argument("--rules", metavar="FILE", help="the rules file (default: references/standard-rules.md "
                        "in the skill)")
    common.add_argument("--app", action="append", choices=APPS,
                        help="only this app; repeatable (default: all three)")

    def add(name: str, help_text: str) -> argparse.ArgumentParser:
        return sub.add_parser(name, help=help_text, description=help_text, parents=[common])

    p = add("status", "show each app's file and the rules in it, local and standard")
    p.add_argument("--json", action="store_true", help="print the same as JSON")
    p.set_defaults(run=cmd_status)

    p = add("sync", "show what would change in each file, as a diff; with --apply, write it")
    p.add_argument("--apply", action="store_true", help="write the changes (a copy of each old file is kept)")
    p.set_defaults(run=cmd_sync)

    p = add("name", "give a section of your own a name, by adding a comment line above its heading")
    p.add_argument("--heading", required=True, metavar="TEXT", help="the section's heading, without the # marks")
    p.add_argument("--as", dest="as_name", required=True, metavar="NAME", help="the name, such as line-length")
    p.add_argument("--apply", action="store_true", help="write the change (a copy of the old file is kept)")
    p.set_defaults(run=cmd_name)

    p = add("print-block", "print the standard rules block as sync would write it, for pasting by hand")
    p.set_defaults(run=cmd_print_block)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8")
            except (ValueError, OSError):
                pass
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "name" and len(set(args.app or [])) != 1:
        parser.error("name works on one file: give exactly one --app (claude, codex or copilot)")
    try:
        return int(args.run(args))
    except Problem as p:
        print(f"sync_rules.py: {p.text()}", file=sys.stderr)
        return p.code
    except Exception as e:  # anything unforeseen: still plain
        print(f"sync_rules.py: The command stopped on an unexpected error: {type(e).__name__}: {e}\n"
              "Why it matters: the command may not have finished. Files are only ever replaced whole, so none is "
              "half written.\n"
              "What to do next: run `sync_rules.py status` to see where things stand, then run the command again.",
              file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
