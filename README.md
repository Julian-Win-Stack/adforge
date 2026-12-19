# AdForge

A chat agent that turns a product page into a short video ad. Send the product link and choose an idea. The Producer makes and edits the ad. If you want a scene changed, write a note in the chat.

- **The ads, a month ago and now:** [julian-win-stack.github.io/adforge-gallery/now.html](https://julian-win-stack.github.io/adforge-gallery/now.html)
- **Loom walkthrough:** [_link ](https://www.loom.com/share/e71fc00b292e4eda901238046fbb9be5)
- 

![Three frames from a finished ad: the presenter with the can, the pour over ice, the first sip](docs/readme/ad.png)

## Words I use

- **Video model:** the AI that films each clip. It's Boreal-H3, Creatify's model (H3 for short).
- **Product shot:** a clip of the product being used, with the presenter's voice over it.
- **Starting pic and end pic:** pictures drawn before filming. The clip starts on the starting pic and ends exactly on the end pic.
- **Clip judge:** an AI that watches each clip and passes or fails it.
- **Eval judge:** an AI that grades my test ads after I change the app, so I'd only watch what it flags.

## How it works

The main agent is the only one you chat with. Send one product link to start the page read. Once the page checks out, the agent says what the product is and asks any questions it can identify from the page. You can answer while it looks at the photos and writes three ideas. Pick an idea or tell the agent to use its recommendations to start the ad.

The Producer writes the idea and each scene's purpose. It starts
independent picture and clip work together, checks the results and chooses the takes that
serve the idea. Then it adds the captions, words on screen and music, and reviews the joined
ad before showing it to you. You can send notes while scenes are being made. An older saved
clip can return without filming it again.

```mermaid
flowchart LR
    O[Shop owner] <--> P[Producer]
    P --> A[Read the page and save the plan]
    P --> B[Queue picture and clip work]
    B --> C[Picture checks and clip judge]
    C -->|Results and pictures| P
    P --> J[Edit, join and review]
```

[Code walkthrough](docs/how-it-works.md#one-agent-from-product-link-to-finished-ad)

Why each part is like this:

| Part | Why |
|---|---|
| Main agent | An agent, not a pipeline. For today's scope, making an ad and fixing it with a note, a pipeline would work too. I picked an agent because later I want the user to steer and customize the ads fully, and in a pipeline every new kind of ask needs its own case coded first. |
| Read and plan | [Reading the page](docs/why/read-the-page.md): an ad once said another product's facts |
| Making and filming | [Working around the video model](docs/why/video-model.md): starting pics, end pics, one movement per clip |
| Checks | [Getting the clip judge to agree with me](docs/why/clip-judge.md): what it should fail |

## The hard parts

### 1. Giving Boreal-H3 the right inputs

Every clip is filmed by Boreal-H3, through its API. One of the hardest things was learning what it needs and where it breaks, then building the agent so it gives it the right inputs and works around the limits. I found 21 quirks so far, each with a workaround.

The biggest one: whatever is in the starting pic leaks into the clip. The Producer can draw a checked start, fit a shop photo, or use example pictures when the clip needs a watched movement reference. Product shots went from about half working to 26 of 27.

All of them: [docs/why/video-model.md](docs/why/video-model.md) and [docs/h3-limits.md](docs/h3-limits.md).

### 2. Getting the clip judge to agree with me

After each clip is filmed, an AI judge watches it and fails the broken ones. Judging video is mostly taste. What I really want is a judge that fails only what a viewer would notice, but I still can't get an AI to agree with me there.

So in the app the judge is lenient. Every wrong fail costs a re-film, so it fails only what it can catch reliably, and the user fixes the rest with a note. That works most of the time ([numbers](#numbers)). More: [docs/why/clip-judge.md](docs/why/clip-judge.md).

### 3. Why an eval judge doesn't pay off for me

Since I started building, I kept trying to build an eval judge that grades every test ad after I change the app, so I only watch what it flags. However, making to fail only the flaws that the human can see is really hard. If the judge is too strict, it fails even the small things that the real views wouldn't notice and would accept. But here in this eval judge, I accepted that strictness because I only compare before and after a change, so a judge that fails too much is fine.

However, it still didn't pay off. It misses what matters, even when it's taught and I'm still finding new kinds of faults on new products, so a judge built from my old ones is always a step behind my eyes. For now, my eyes plus my saved grades are the eval. More: [docs/why/evals.md](docs/why/evals.md).

### 4. Making each clip serve the idea

The Producer sees the pictures, clip frames and check findings while it still has the whole ad in
view. If it needs another take, it can change the action and keep the scene's purpose. Earlier
pictures and kept clips from the same chat can fill a new role without paying to make them again.
[Architecture decision](docs/adr/0024-one-agent-makes-the-whole-ad.md)

## Numbers

I built it in 2 months: 1,748 commits, and [15 batches of test ads](docs/test-rounds/README.md) I graded myself, with every failure and its fix.

My last test was Nov 17: 30 ads, 15 on products I'd tested before and 15 on products the app had never seen.

- **Whole ads:** 21 of 30 worked. I grade strictly: if one clip has even a tiny physics slip, I count the whole ad as failed.
- **Clips:** 105 of 116 clips in the finished ads worked.
- **Fixing with a note:** one note fixed 16 of 22 bad scenes ([tests](docs/test-rounds/scene-tests.md#owner-note-eval-nov-17-ads)).

AI video still breaks sometimes, so the app is built around fixing it with a note.

"Worked" means I watched it and nothing broke: no wrong claim, no impossible motion, no made-up product part. It doesn't mean the ad would sell, I didn't grade that.

## What it still can't do

- **End pics.** They mostly work, but sometimes they create faults. The video model always tries to end exactly on the end pic, so if the end pic is wrong, or doesn't match what the prompt asks, the clip goes wrong. And even when the agent asks for the right thing, the picture model sometimes draws the wrong thing. About 3 to 6 of 24 failed clips across 4 runs trace back to them. I can definitely fix this, but I chose not to right now, because most of the time they're doing more good than harm.
- **Logos and labels.** Wrong letters are fine to me. But sometimes a logo comes and goes, in a different colour and place from the real one (a Stanley cup ad).
- **Still shots.** We still haven't figured out how to do still shots properly. When there's nothing to move, the video model moves something by itself, like a drawer or a sprayer.

## What I'd work on next

- **Make the ads pull.** Right now they work, but they need to sell too. This needs domain knowledge.
- **New products, new failures.** Test the agent on new products, find the new ways it fails and fix them. This is still quite manual.
- **How far the agents can go.** The app can do more than make an ad and fix it with notes. I didn't test the rest, because making ads and fixing them with notes is the scope right now ([#549](https://github.com/Julian-Win-Stack/adforge/issues/549)).

## How to run

You need Docker.

```sh
cp .env.example .env      # fill in the keys
docker compose up
```

The app opens at http://localhost:5173 (backend on port 8000).

Keys, by env var name (what each is for is in `.env.example`):

- `OPENAI_API_KEY`: pictures, and every model call when Azure isn't set.
- `ADFORGE_AZURE_OPENAI_KEY` and `ADFORGE_AZURE_OPENAI_BASE_URL` (optional): run the text and vision models on Azure.
- `ADFORGE_AZURE_SECOND_KEY`, `ADFORGE_AZURE_SECOND_BASE_URL` and `ADFORGE_AZURE_SECOND_MODELS` (optional): a second Azure account, in another region, for the models it names (such as `gpt-6.2-sol`, which the main account's region can't deploy).
- Each Azure name above also works under its old name (`AZUREE_OPENAI_*`, `AZURE_OPENAI_*`) when the new one is unset; the new names exist because Codex Cloud refuses names that start with `AZURE_`.
- `FIRECRAWL_API_KEY` (page reading), `ELEVENLABS_API_KEY` (transcripts), `FAL_KEY` (music, picture hosting), `CREATIFY_API_ID` and `CREATIFY_API_KEY` (H3 clips).
- `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` (traces), `SENTRY_DSN` (optional, failure alerts).

Tests run on a scripted fake model and need no keys:

```sh
cd backend && uv run pytest -q -n auto --dist worksteal -m "not slow"   # fast run, ~30 s
cd backend && uv run pytest -q -n auto --dist worksteal                  # everything, as CI
cd frontend && npm test
```
