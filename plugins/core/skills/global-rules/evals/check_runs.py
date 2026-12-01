"""Checks a script can decide, for the test runs of the global-rules skill.

    python check_runs.py <workspace>/iteration-N

For every run it writes script-checks.json into the run's folder, one row per check with the fields text, passed
and evidence, and prints a table. A run's outputs folder holds only the files the run created or changed, so a
file of home-copy that is missing there was left as it was.

Used once, on 2026-11-30.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

SKILL = Path(__file__).resolve().parents[1]
SCRIPT = SKILL / "scripts" / "sync_rules.py"
ORIGINAL = SKILL / "evals" / "files" / "try" / "home-copy"
FILES = {"claude": ".claude/CLAUDE.md", "codex": ".codex/AGENTS.md", "copilot": ".copilot/copilot-instructions.md"}
STANDARD_HEADING = "Wording in messages to the user"
Row = Dict[str, Any]


def row(text: str, passed: bool, evidence: str) -> Row:
    return {"text": text, "passed": bool(passed), "evidence": evidence}


def sections(text: str) -> List[Tuple[str, str]]:
    """Top-level sections of a file as (heading, body), comment lines and the standard block left out."""
    text = re.sub(r"<!-- standard rules: start.*?<!-- standard rules: end -->", "", text, flags=re.S)
    found: List[Tuple[str, str]] = []
    for part in re.split(r"(?m)^(?=# )", text):
        lines = [line for line in part.splitlines() if not line.startswith("<!-- rule:")]
        if lines and lines[0].startswith("# "):
            found.append((lines[0][2:].strip(), "\n".join(lines[1:]).strip()))
    return found


def status_of(home: Path) -> Dict[str, Any]:
    r = subprocess.run([sys.executable, str(SCRIPT), "status", "--json", "--home", str(home)], capture_output=True)
    try:
        return json.loads(r.stdout.decode("utf-8", "replace"))
    except ValueError:
        return {"error": (r.stdout + r.stderr).decode("utf-8", "replace")[-400:]}


def check_look_first(outputs: Path) -> List[Row]:
    changed = [name for name in FILES.values() if (outputs / "home-copy" / name).is_file()]
    answer = (outputs / "answer.md").read_text(encoding="utf-8") if (outputs / "answer.md").is_file() else ""
    rows = [row("No file of home-copy was written", not changed, "changed: " + (", ".join(changed) or "none"))]
    headings = ["Commit messages", "Languages", "Shell"]
    missing = [h for h in headings if h.lower() not in answer.lower()]
    rows.append(row("The answer names each of the user's own rules", not missing, "not mentioned: " + (", ".join(missing) or "none")))
    slugs = re.findall(r"\b[a-z0-9]+(?:-[a-z0-9]+)+\b", answer)
    rows.append(row("The answer proposes plain names with hyphens", len(set(slugs)) >= 2, "found: " + ", ".join(sorted(set(slugs))[:8])))
    rows.append(row("The answer says the wording rule would be added", "wording" in answer.lower(), "the word 'wording' is in the answer" if "wording" in answer.lower() else "not mentioned"))
    return rows


def check_apply(outputs: Path) -> List[Row]:
    rows: List[Row] = []
    home = outputs / "home-copy"
    for app, name in FILES.items():
        path = home / name
        if not path.is_file():
            rows.append(row(f"{app}: the file was changed", False, "the file is not among the run's changed files"))
            continue
        new = path.read_text(encoding="utf-8")
        old = (ORIGINAL / name).read_text(encoding="utf-8")
        starts, ends = new.count("<!-- standard rules: start"), new.count("<!-- standard rules: end -->")
        rows.append(row(f"{app}: one standard rules block", starts == 1 and ends == 1, f"{starts} start line(s), {ends} end line(s)"))
        count = len(re.findall(r"(?m)^# " + re.escape(STANDARD_HEADING) + r"\s*$", new))
        rows.append(row(f"{app}: the wording rule is in the file once", count == 1, f"its heading appears {count} time(s)"))
        new_sections = dict(sections(new))
        lost = [h for h, body in sections(old) if h != STANDARD_HEADING and new_sections.get(h) != body]
        rows.append(row(f"{app}: the user's own rules have their text unchanged", not lost, "changed or gone: " + (", ".join(lost) or "none")))
        own = [h for h, _ in sections(old) if h != STANDARD_HEADING]
        unnamed = [h for h in own if not re.search(r"(?m)^<!-- rule: [a-z0-9]+(?:-[a-z0-9]+)* \(local\) -->\r?\n# " + re.escape(h) + r"\s*$", new)]
        rows.append(row(f"{app}: every rule of the user's own has a name line above it", not unnamed, "no name line: " + (", ".join(unnamed) or "none")))
    # The script's own view of the result. Files the run left alone are taken from the original.
    merged = outputs / "_merged-home"
    for name in FILES.values():
        target = merged / name
        target.parent.mkdir(parents=True, exist_ok=True)
        source = home / name if (home / name).is_file() else ORIGINAL / name
        target.write_bytes(source.read_bytes())
    status = json.dumps(status_of(merged))
    rows.append(row("The script reports every standard rule as in step", "in step" in status and "missing" not in status and "behind" not in status and "edited" not in status, status[:300]))
    return rows


def main() -> None:
    iteration = Path(sys.argv[1])
    print("case | side | passed | failed checks")
    for case in sorted(iteration.glob("eval-*")):
        check = check_look_first if "look-first" in case.name else check_apply
        for side in sorted(p for p in case.iterdir() if p.is_dir()):
            for run in sorted(side.glob("run-*")):
                rows = check(run / "outputs")
                (run / "script-checks.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")
                failed = [r["text"] for r in rows if not r["passed"]]
                print(f"{case.name} | {side.name} | {len(rows) - len(failed)}/{len(rows)} | " + ("; ".join(failed) or "-"))


if __name__ == "__main__":
    main()
