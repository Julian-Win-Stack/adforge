# Tell the Producer how people are written at four moments

Julian approved this on Dec 17, 2026. This extends [ADR 0041](0041-give-model-facts-before-the-producer-writes.md). [Spec #1809](https://github.com/Julian-Win-Stack/adforge/issues/1809)

Changed Dec 25, 2026 ([spec #2102](https://github.com/Julian-Win-Stack/adforge/issues/2102)): the
film guidance no longer asks for an eye target at each beat. The eyes rest on what the hands
do and go somewhere new only when the body does.

Two shop owners said the people in their ads looked AI-made. In a hand count of the
last film request per shot in 28 saved chats, 48 of 182 shots with people or hands
asked for acting for the camera, including 16 of 28 gift-ad shots and 32 of 154
shots in the other ads. The Producer read advice about candid people in
the early guides, many steps before film requests. The film form itself then asked
for a small move and relaxed face. Forty requests used a small smile or nod as the
reaction.

Give the Producer the model facts about people and the reasons for them in the last
lines it reads before each step. Before ideas, start from something a person is busy
doing. Before the plan, give each person a task and an eye target, and let the camera
show the product. Add a fourth moment, before the pictures, because the video model
continues what its starting picture shows. The picture guidance puts the person
mid-task with the camera off to one side. With each new starting picture, the film
guidance gives the person real movements and eye targets to carry through the clip.

The ideas guidance reaches every product chat, and the plan guidance applies when a
chosen idea may show people. The picture and film guidance applies to people shots,
including hands-only shots and shots with a voice-over. The picture guidance names
the relevant scenes. The film guidance also applies when the product is outside the
shot. The shop owner's words decide. The change uses advice in existing answers and
forms, with no added form box, check or refusal.

## Prototype

| Gate | What was read | Before (Claude Opus, live code) | Prototype (Producer on `gpt-6.3-astra`) |
|---|---|---|---|
| 1 | each people shot of the 9 saved plans (3 gift-ad shops, 3 ads each) | not counted at this step | 22 people shots: 0 smile or nod as the reaction, 0 product held to the camera, 0 looks at the camera; 4 borderline (a person only watching; a point upward; a hand sliding a photo to the centre; parents looking at a baby). Julian let it pass. |
| 2 | each people shot's last film request, filming off | gift ads 16 of 28; all ads 48 of 182 | 1 of 22: a man lifts a headset "keeping the same side toward the camera", which follows the unchanged `SIDE_RULE` |
| 3 | three filmed ads, one per shop | the same shops' live ads, which their owners called AI-looking | Julian: "Okay, everything looks great." |

The before requests came from another model on other chats. The first two gates
counted written guidance by hand, and Julian graded video at the third. He approved
the rebuild without another prototype on Opus. [Test record](../test-rounds/side-tests.md#natural-people-prototype)

The remaining pose followed the approved photographed-side rule. Julian approved
the rebuild with the rule as worded in the ads he watched. If the last film requests in
new shop ads still ask people to show a product to the camera, look at the lens or
act a reaction, revisit that rule and whether a task or eye-target box or a visual
check would help. Positive directions give the video model actions it can follow.
Word bans do not, and full example requests tend to be copied. The picture
guidance gives a camera position because the word "handheld" can shake the shot.

The result addresses behaviour. Portrait appearance, speed and glossy light were
outside the round. Talking-to-camera direction, shortening the long guides and
keeping real pictures as shots belong to separate work. The prototype's model
switch, filming switch and picture-limit workaround stay in the prototype.
Deployment is a separate decision for Julian.
