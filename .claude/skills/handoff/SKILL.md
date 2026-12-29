---
name: handoff
description: Compact the current conversation into a handoff document for another agent to pick up.
argument-hint: "What will the next session be used for?"
disable-model-invocation: true
---

Write a handoff document summarising the current conversation so a fresh agent can continue the work.

## One page that stands alone

The next agent reads this page and nothing else: not the old thread, not an earlier handoff, not a memory note. Put in it everything the next agent needs and cannot find in the repo: the goal, what is decided, what was tried and failed, what is open, Julian's stops and rules from this conversation in his own words, and what he has already approved. End with one next action. Keep it under 8 KB: cut what the next agent will not act on.

## A takeover replaces the earlier handoff

If this work already has a handoff page (you were started from one), write the new page over it at the same path. Carry forward what is still true, drop what is not, add what is new. Never write a second page that tells the reader to read the first.

## Where it goes

- In a project thread: `/mnt/project-files/handoffs/<topic>/handoff.md`, the shared folder a new thread can read. The thread's working state lives in that page, not also in a memory note; memory is for Julian's lasting rules and facts.
- Anywhere else: the temporary directory of the user's OS, not the current workspace.

## What else goes in

Include a "suggested skills" section in the document, naming which skills the next agent should call the Skill tool for.

Do not duplicate content already captured in specs, plans, ADRs, issues, commits or diffs. Reference them by path or URL instead. An earlier handoff, the old thread and memory notes do not count: what the next agent needs from them goes in the page itself.

Redact any sensitive information, such as API keys, passwords, or personally identifiable information.

If the user passed arguments, treat them as a description of what the next session will focus on and tailor the doc accordingly.
