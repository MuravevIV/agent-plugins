---
name: global-rules
description: Keeps the user's global instruction files for Claude Code, Codex and Copilot in step with one list of standard rules, and gives every rule in those files a plain name. Loaded by name only, when the user asks for it.
disable-model-invocation: true
---

# Global rules

Each coding app reads one file of the user's own instructions in every
session, in every project. This skill keeps those files in step:

- It takes stock of the rules that are in them.
- It gives each rule a plain name, written as a comment line above it.
- It copies the standard rules from `references/standard-rules.md`
  into each file, inside one marked block at the end.

It never removes or rewords a rule the user wrote. It opens one file
per app and nothing else in the app's folder: no settings, no sign-in
files.

| App | File |
|---|---|
| Claude Code | `~/.claude/CLAUDE.md` |
| Codex | `~/.codex/AGENTS.md` |
| Copilot command line | `~/.copilot/copilot-instructions.md` |

The script `scripts/sync_rules.py` in this skill's folder does every
read and write. Run it with Python 3.9 or later; it needs nothing
installed. `--help` lists its commands.

## Steps

Before the first command, tell the user which three files will be
read. Before anything is written, show what will change and wait for
the user's yes.

1. **Take stock.**

   ```
   python "<this skill's folder>/scripts/sync_rules.py" status
   ```

   It lists each app's file and each rule in it: the user's own rules
   and the standard ones, and whether a standard rule is in step,
   behind, missing, or edited by hand. An app whose folder is not
   there is skipped; say so and go on.

2. **Name the rules that have no name yet.** Read each such section
   and propose a name: lower case, words joined by hyphens, saying
   what the rule is about, for example `line-length`. No numbers and no
   codes. Show the user the list of names and wait for the yes. Then,
   for each:

   ```
   python "<this skill's folder>/scripts/sync_rules.py" name --app claude --heading "<the heading's text>" --as <name> --apply
   ```

   This adds one comment line above the section. The section's text
   stays as it is.

3. **Show what the sync would change.**

   ```
   python "<this skill's folder>/scripts/sync_rules.py" sync
   ```

   Nothing is written yet. Tell the user, per file, what would be
   added, replaced or removed. If a section the user wrote by hand has
   exactly the text of a standard rule, the script moves it into the
   marked block; say that too.

4. **Write, on the user's yes.**

   ```
   python "<this skill's folder>/scripts/sync_rules.py" sync --apply
   ```

   The script saves a copy of each file before it changes it and
   prints where. Pass that on.

5. **The Copilot app.** It has no file for global instructions; they
   are typed into the app under Settings, Sessions, "App
   instructions". Print the block for the user to paste there:

   ```
   python "<this skill's folder>/scripts/sync_rules.py" print-block
   ```

6. **Report.** Per app: what changed, or that nothing did. Add that a
   session that is already open keeps the old text until it is started
   again.

## When the script stops

- **A standard rule was edited by hand.** The script changes nothing
  in that file. Show the user their text next to the standard text and
  ask which they want: the standard text back, or their own version
  kept as a rule of their own, outside the marked block. Do not pick
  for them.
- **The marks of the block are damaged**, for example a start line
  with no end line. Show the user the place. Repair it only on their
  yes.
- **Codex has a file `AGENTS.override.md`.** Codex then reads only
  that file, so the script leaves Codex alone. Tell the user; they
  decide whether the override stays.

## Changing the standard rules

Edit `references/standard-rules.md`, then run the steps above again
from step 3. Each rule there is a section whose heading is its name,
with the text to copy in a block marked `markdown`.

A rule costs words in every session of every app. Put a rule in only
with a note on how it was tested and what came out. A rule that holds
for one machine only, such as a rule about that machine's hardware,
stays a rule of the user's own and does not belong in that file.

That file ships with the plugin, so whatever is written there is as
public as the plugin is.
