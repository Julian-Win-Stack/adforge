# Coding standards

## Prompts: no hardcoding

Applies to every prompt the app sends to a model (planner, prompt writer, judges, checks, decider, fixing agent) and to any code that builds those prompts.

- **Rules must be general.** A prompt rule has to help products and shops we never tested, not just the ones that failed.
- **No real failed cases as examples.** Never copy a scene, product or wording from a past failed ad or test into a prompt.
- **No "never X" lists fit to a few cases.** A blanket ban written to stop one or two seen failures is hardcoding.
- **Absolute rules and refusals need the test in `AGENTS.md`** ("What the Producer is told or refused"): truth may refuse, model facts are told with their reason, story and taste get no rule.
- **Fix the root cause, not the symptom.** A prompt change must say which general reason made the model fail, and the rule must target that reason.

A reviewer flags any prompt change that breaks one of these as a hard violation.

## Tests: don't pin prompt wording

Tests must not assert sentences or phrases inside a prompt. Test branch logic by the shared
constant's name and wiring by checking that job, owner, page or library data reaches the
prompt. `backend/tests/test_frozen_rules.py` is the one place proven rules are pinned;
those rules change only on Julian's say.

## Database changes and tasks: the code already running must keep working

A deploy can start the new version while the old one still serves, on one database and one task
queue.

- **Write a database change so the code already running keeps working:** add tables and columns. A
  new required column keeps its default in the database (`db_default`) or is nullable.
- **A change that drops, renames or tightens is allowed.** It deploys on the quiet path, which
  waits for a quiet app, so prefer adding.
- **A Celery task only gains optional arguments,** and is deleted in a later PR than the one that
  stops queueing it. The quiet path doesn't replace this: there the old backend still queues tasks
  while the worker stops, and the new worker gets them.
- **A change that can't follow this** adds its line to `deploy/quiet-deploys.txt`.

`manage.py check_database_changes` says which waiting database changes are safe, and why not.
