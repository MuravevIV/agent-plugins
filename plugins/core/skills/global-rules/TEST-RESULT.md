# Test result: global-rules

## 2026-11-30

- **Decision:** keep
- **What was tested:** the whole skill as first written, loaded by name, with its script
- **Test cases:** 2, of which 0 real and 2 made up
- **Where the real cases came from:** none yet; the skill had not been used before the test
- **Who answered:** Claude Code 2.1.330, `claude-fable-5-2`
- **Who graded:** script checks (`evals/check_runs.py`)
- **With the skill:** case 1 (look only): 4 of 4 checks, nothing written. Case 2 (name and apply): 13 of 13; all
  three files carry the block with the rule once, every rule of the user's own has a name line, its text unchanged
- **Without the skill:** case 1: 4 of 4. Case 2: 3 of 10; one file left alone, the others without the marked block
  or the name lines
- **What the difference was:** without the skill there is no list of standard rules and no agreed form for the
  block and the names, so the result cannot be synced again. Case 1 shows no difference: its checks only ask that
  the answer names the rules and writes nothing, which a model does unaided.
- **Would one line in the project instruction file do?** No. The work is done by the script and the rules file;
  the skill's text is the short procedure around them.
- **Not covered:** a run on real global files; Codex and Copilot reading the result; the Copilot app; a rule
  edited by hand inside the block, as handled by the model (the script's own tests cover the script's side);
  anything on macOS or Linux, or on Python older than 3.12

The script has its own tests in `tests/core-global-rules` (27 tests, all against a made-up home folder).

### Checked on 2026-11-30

- First real use, on one Windows machine: two existing rules were named and the standard rule was synced into the
  real files of Claude Code, Codex and the Copilot command line. A comparison with copies taken beforehand showed
  added lines only. A second sync changed nothing.
- The Copilot command line read its file: a test line put there beforehand was followed.
- Not checked: whether the Copilot app reads that file, and whether Codex acts on the rule.
