# The flexible agent rebuild: every existing rule, sorted

Julian approved a rebuild of the agent in place (Nov 30 2026). Rules start from zero: every rule the
app told a model or enforced in code on main at `ed506b3` was written down and sorted into three
groups. This folder holds that list and the other papers the rebuild's tickets point at.

## The three groups (`pick`)

| `pick` | Count | What a ticket does with it |
| --- | --- | --- |
| `remove` | 330 | An opinion about ads. Take it out of the prompt or the code. |
| `advice` | 180 | A lesson from graded ads (what the video or picture model gets wrong). It becomes a tip the agents read. Nothing enforces a tip. |
| `keep` | 551 | How the machine works. Leave it. |

Julian does not decide rule by rule, but he may change any pick. A pick here that he changed says
so in its `pick_why`, with his words and the time.

## Files

`rules/<code file>.json`: the rules found in one code file, so a ticket that owns a file opens one
list. A rule that lives in several files appears in each of them, with the same `id` and `pick`.
`rules/_all-tips.json`: the 180 `advice` rules in one list.
`rules/_planner-keep.json`: the 64 rules of the old planner call (ids `a1-...`) sorted `keep`, in one
list. They become checks on the plan.

Each rule:

- `id`: stable id (`a1-007`). Tickets name rules by id.
- `rule`: the rule in plain words.
- `where`: the `file:function` places that hold it, as of `ed506b3`. Check the code before you rely on one.
- `enforced`: whether code enforces it or a prompt only says it.
- `about`: what part of the ad it is about.
- `pick`, `pick_why`: the group and the reason.

## Other files

- `starting-guide.md`: the chat agent's starting guide, version 1, approved by Julian line by line.
- `seams.md`: where each part of the rebuild lands in the code, as four readers found it.

This folder is data for the rebuild. Nothing in the app reads it.
