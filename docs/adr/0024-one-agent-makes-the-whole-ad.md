# One agent makes the whole ad

Approved by Julian on Dec 2, 2026. [Spec #1023](https://github.com/Julian-Win-Stack/adforge/issues/1023)

This replaces the split between the Producer and scene agents in
[0004](0004-a-producer-and-a-director-per-scene.md),
[0010](0010-one-agent-after-the-first-clip.md) and
[0011](0011-one-agent-per-broll-scene.md). The separate decision to show the Producer media
directly still applies. [0021](0021-producer-sees-media-directly.md)
The change also supersedes per-scene ownership in [0012](0012-every-scene-made-with-h3.md).
H3 still makes the spoken line with the clip.

In live chats on Dec 1 and Dec 2, 2026, the people making each clip knew their scene and
had too little of the whole ad in view. When a clip failed, the idea was often the first
thing dropped. The fixed list of scene combinations refused plausible plans, and advice
repeated on every turn was easy to ignore when it mattered.

The Producer owns the idea, the plan, every picture and clip, the edit and the final look.
It writes scene descriptions in its own words and preserves what each scene needs to show.
Making tools queue independent scene steps. Each finished or failed step can wake the same
Producer with its result and pictures. One Producer turn runs at a time. The owner can ask
about one scene while another is being made.

The first direct making step anchors the run. Its `AgentFix` and `SceneAgentRun` keep the
budget and decision. Later calls in that run keep their own steps and save `AgentFixTry`
and `ProducedItem` records for the scene card. The records retain the `producer` agent
name, and a saved provider receipt lets a replacement worker recover paid work. [Starting a run](../../backend/agents/one_agent_scenes.py)

## Where a behavior lives

| Home | What belongs there |
| --- | --- |
| Tool | Checks, service limits, paid-work recovery, reference selection and the lines code adds to a model request. |
| Tool answer | Findings, warnings, the advice due at that moment and the next choices the Producer can act on. |
| The note | The saved idea and cast, what is happening in each scene and the work to do now. It is rebuilt from the saved records for each turn. |
| System instructions | The Producer's role, the owner's priority, sources of facts, how to talk to the owner, and the rules that apply throughout the chat. |

Full playbooks arrive once per chat with the tool answer for their step. That answer stays
whole while the advice applies. The Producer can reopen a playbook by name after folding.
New tips arrive in the current answer without rewriting earlier turns, so the model can reuse its cached prompt prefix.

## Keeping the idea when a clip fails

A run gives the scene as written up to two tries, then gives a different scene with the
same purpose up to two more. The Producer keeps the best take that serves the purpose.
If it cannot use a take, it chooses an alternative that serves the ad and tells the owner
what happened and what it did instead. The picture checks and clip judge advise the choice.
The same remaining tries govern any further filming after the first join's review.

[0015](0015-code-counts-tries-for-asked-changes.md) still governs an owner's requested
change. The Producer files it against the scene and code counts filmed tries for it.
[0022](0022-one-checked-plan-form.md) still governs the saved plan. The Producer writes one
checked plan with free scene descriptions, and code derives the choices assembly needs.

## Alternatives considered

- An ad-wide pool or cap of tries would make later scenes inherit the cost of earlier
  failures. Each scene keeps its own opportunity to show its purpose.
- A time limit on a turn would make decisions depend on provider latency. Background work
  lets independent scenes advance while the Producer handles completed results.
- A separate voice track with lip sync would add another render and a continuity problem
  to speech, movement and on-set sound. H3 makes them together for each clip.
- Keeping the picture and video forms would still make the Producer fit its scene into
  prescribed boxes. Free descriptions give it room to plan each scene, with the tool
  adding the required reference, product, look and speech lines.

Revisit the decision if saved turns and graded ads show that the Producer consistently
loses the idea or cannot make progress across independent scenes. The per-chat switch
kept the old path available during rollout. The cutover retired it and kept its saved chats and run records.
