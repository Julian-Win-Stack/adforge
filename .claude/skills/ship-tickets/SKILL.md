---
name: ship-tickets
description: "Build a spec's tickets, one reviewed PR per ticket, and squash-merge each once CI is green."
disable-model-invocation: true
---

# Ship tickets

Input: a spec issue link. The spec always has tickets.

## Build

- Use `implement-spec` to build every ready ticket at once. Follow this skill for branches, PRs, and merges. Open exactly one PR per ticket from its own branch, cut from `main` or its unmerged blocker's branch. Never bundle tickets in one PR or squash commit.
- **Review each ticket in its own sub-agent:** when a ticket's implementer sub-agent is done, start a separate review sub-agent that runs `supermatt:code-review` at medium effort on that ticket's diff. This replaces `implement-spec`'s single review of the whole branch.
- Fix the findings, test, push. No second review.

## PR

- **Title:** imperative verb plus outcome, under 70 characters ("Plan ads when the page never names the brand").
- **Body:** the attribution lines, then only these sections, no filler or emoji:
  1. **Why:** the problem in 1-2 lines with real evidence. `Closes #N`.
  2. **What changed:** 3-5 bullets of behaviour, not files.
  3. **How I tested:** commands and before/after numbers.

## Merge

Squash-merge each PR into `main` only after CI passes for its latest head. Fix failures without skipping tests. After a blocker merges, rebase its dependants onto `main` and wait for CI again.

Override the repo's default squash title. Set the commit title to `#<ticket number>: <exact issue title>`, copying the issue title verbatim. Keep the PR body as the squash commit body. Report merged PRs and any blockers.
