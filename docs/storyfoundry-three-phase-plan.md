# StoryFoundry production plan

**Goal** — Have three reviewed documentaries ready to render each Saturday. Keep the laptop free of scheduled work. Require explicit authorization for scheduled public release.

The private preparation workflow and pre-draft evidence checks are implemented. Saturday production supports both separate controls and an opt-in combined action. Simulated batches exercise replacement stories and duplicate prevention. A full unattended week with live releases remains to be verified. The repositories below are design references. We have no evidence of their audience or revenue performance.

## Phase 1 — Prepare stories online with Cloudflare and Gemini

**Original gap** — The preparation worker relied on the laptop being awake.

1. Start with one small request from a scheduled [GitHub Actions workflow](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule) in the private vault. A Cloudflare Worker verifies the temporary [GitHub job identity](https://docs.github.com/en/actions/concepts/security/openid-connect), including the repository, workflow, branch and intended recipient. Restrict requests to the Gemini operations and models StoryFoundry uses. Reject untrusted jobs.
2. With explicit owner approval, store the existing Gemini key as a [Cloudflare Worker secret](https://developers.cloudflare.com/workers/configuration/secrets/). The Worker sends the key only to Gemini. GitHub receives the response. Keep YouTube credentials and the desktop database on the laptop. Disable logging of prompts, raw responses and authorization headers. The Worker and anyone able to change its code are trusted with the key.
3. Run the existing Python preparation logic on GitHub-hosted runners. Keep Cloudflare's role small and test its [CPU limits](https://developers.cloudflare.com/workers/platform/limits/). Start with two inventory checks per day. Set request, run-time and spending limits before enabling a recurring schedule. Stop when the allowance is exhausted. Do not enable Google Cloud billing.
4. Maintain three separate queues. Refill from below 10 to 12 discovered topics, below 10 to 12 researched stories, and below 7 to 10 approved scripts. Count only usable, unreserved items. A full queue costs no Gemini calls. Leave local voice measurement and rendering out of the online worker.
5. Keep versioned preparation records in the private vault. Save completed steps after each stage. Prevent overlapping runs, resume on provider recovery and stop if the saved history is unreadable. Import approved packages by stable story ID when the dashboard opens. Acknowledge consumed IDs so they cannot be imported twice. Preserve local approvals and upload history.

**Pass test** — With the laptop off, two consecutive online runs preserve progress across a simulated provider failure. One approved package imports exactly once. An unauthorized job is rejected. A full inventory produces zero model calls. No YouTube access is involved.

**References** — [Goose request authentication](https://github.com/aaif-goose/goose/tree/main/oidc-proxy), [YT-Automator saved history](https://github.com/khan-masud/YT-Automator/blob/master/.github/workflows/daily_upload.yml), [Owera queue limits](https://github.com/owera/owera-channels-manager/blob/main/app/services/autofill_loop.py) and [Briefings feed collection](https://github.com/hirefrank/briefings/blob/main/src/index.ts).

## Phase 2 — Verify the evidence before paying for a full script

**Gap** — Blocked articles and repeated factual errors depleted the queue. Video #23 repeated a disputed £4 price in three revisions.

1. Check for readable source text early. If a page fails, try a bounded search for a different accessible source. Save the relevant passages, dates and URLs. Skip a topic when the evidence remains inadequate.
2. Give each important claim an ID, exact supporting passage, units, date, scope and uncertainty. Distinguish facts, estimates and opinions. Check whether apparently separate articles repeat the same original report. Seek independent confirmation for consequential or disputed claims.
3. Have the reviewer challenge the central claim before writing. Give the writer only supported material and explicitly attributed uncertainty. Apply local checks to numbers and ranges across titles, thumbnails, narration and charts. Use Gemini for meaning and context. A matching number alone cannot prove a claim.
4. Repair only the affected passages. Remove a disputed detail if the story still holds, then recheck the edit. Hold the story if its central claim fails. Track source failures, requests per approved script and reasons for holds.

**Pass test** — Replay the £4 example, a blocked source, two articles repeating the same report and a contradictory source. No invented price passes. Unchanged sections retain their reviews. A failed story cannot consume a release slot.

**References** — [AI Video Factory claim verification](https://github.com/summitsingh/ai-video-factory/blob/main/src/ai_video_factory/research_pipeline.py#L1532-L1577) and [Video Essay AF editorial revisions](https://github.com/Agent-Field/video-essay-af/blob/main/reasoners/editorial.py#L176-L256).

## Phase 3 — Make Saturday rendering predictable and improve the visuals

**Implementation** — The director now includes scene credits and local motion cues in each new reserve package. The desktop checks files and tools, builds reusable local artwork and thumbnails and ranks eligible stories by visual coverage. The production panel shows holds, local batch history and an audience experiment. Readback checks the saved YouTube ID and public release time. Two simulated weeks passed, including a lost scheduling response. Real release performance and the availability of stock and generated assets still require observation.

1. Prepare a shot list, source credits, thumbnail concepts and licensed or local fallback visuals before Saturday. Remember rejected or recently repeated assets across videos. Flag missing material before a story appears ready.
2. When the dashboard opens, sync approved packages and verify local storage, voice tools, renderer and files. Show which stories are ready and what is missing. Keep backups available if a story fails. Render up to three sequentially to limit heat. Preserve completed work after interruption.
3. Check audio, captions, chapters, visual variety, thumbnail readability and disclosure. Keep a render-only option. Verify each upload ID and public release time before marking it scheduled. Reconcile uncertain uploads before retrying. Back up before cleanup.
4. Track finished videos, manual interventions, production time and failed checks. Use available audience retention, click-through and Tier-1 share to choose one improvement for the next batch.

**Pass test** — Complete two consecutive weekly batches of three videos. The render button makes zero research, Gemini writing or upload calls. Each scheduled video has a distinct confirmed YouTube ID and time. An interruption creates no duplicate. The laptop runs no scheduled preparation.

**References** — [AI Video Factory rejected asset history](https://github.com/summitsingh/ai-video-factory/blob/main/src/ai_video_factory/asset_memory.py) and [resumable work](https://github.com/summitsingh/ai-video-factory/blob/main/src/ai_video_factory/run_store.py).
