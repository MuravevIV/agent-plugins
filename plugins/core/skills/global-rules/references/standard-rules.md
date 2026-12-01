# Standard global rules

The rules below are copied into the global instruction file of each
app by `scripts/sync_rules.py`. One section per rule. The heading is
the rule's name. The block marked `markdown` is the text that gets
copied, word for word. Everything else in a section is for people and
stays here.

A rule costs words in every session of every app. So a rule gets in
only with a note on how it was tested and what came out.

## wording-in-messages

Tested on 2026-11-30. Three real summaries of a long session were each
answered with and without these lines, and a model from another family
read the answers with nothing before them. With the lines, an answer
had 2.6 names per 100 words that the reader could not follow. Without
them it had 5.1. The answers were about a fifth longer.

```markdown
# Wording in messages to the user

Do not let invented shorthand leak into anything the user reads. Over a long session an agent coins its own short terms and then uses them with no context.

A message must make sense to someone who arrived five minutes ago. Say what happened, why it matters and what to do next, in everyday words. Internal names stay inside files unless they are explained in the same sentence.
```
