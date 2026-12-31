# YouTube Tier-1 Engine

A semi-automated workflow for producing researched, original long-form technology
and corporate case-study videos. Manual production retains both human review gates.
Weekly production is an explicit opt-in to automated checks and public scheduling.

## Motion editing

Prepared drafts carry a separate shot plan from the creative director.
Each shot includes a few words from the narration and a concrete subject.
The editor estimates cut times from word position and measured audio duration.
It combines licensed assets, original local 3D product animation and reviewed
evidence. Charts keep their original data. Both rendering engines play an edited
sequence once. Cached edits and their shot lists live in `visuals/edit_<scene>.mp4`
and the corresponding JSON file. If no shot fits or the GPU is unavailable,
production can still use evidence artwork. Set `STORYFOUNDRY_MOTION=0` to opt out
for local renders.

The preparation worker can request one cached visual storyboard from Gemini
when narration cues are missing or stale. It never revises approved narration.
The visual manager plans across the film. It limits each 3D model to three
appearances with two intervening scenes, checks images for near duplicates
and avoids cycling the same shots to fill time. Review the actual shot counts
and reasons for any hold in `data/runs/<id>/visual_quality.json`.

Automatic scheduling requires multiple distinct shots in at least two thirds
of non-chart scenes for long stories. Missing shot lists, repeated media,
stills over 16 seconds in an edited scene or excessive model reuse can
also hold a release. The manager tries another
eligible story while the weekly attempt limit and available topics permit.
Disabling motion can therefore prevent automatic scheduling.

For an offline sample using a saved script and MP3, run

```powershell
.\.venv\Scripts\python.exe -m yt_tier1_engine motion-preview --video-id 20 --scene-id 1
```

This writes to `data/motion-preview/20/` and leaves the run and database untouched.
It uses local media only. The 3D stage needs OpenGL 3.3 and ModernGL. Reinstall
the project with `python -m pip install -e .` if upgrading an older environment.

Optional settings in your local `.env`

- `PEXELS_API_KEY` and/or `PIXABAY_API_KEY` enable licensed video search.
  Wikimedia Commons is the keyless fallback. Each scene permits up to two
  additional footage searches beyond its original asset.
- For AI stills, use a Cloudflare **Workers Free** account. Set
  `CLOUDFLARE_ACCOUNT_ID`, `CLOUDFLARE_AI_TOKEN` and `STORYFOUNDRY_FLUX=1`.
  The editor sends a short subject description to FLUX.1 Schnell, with up
  to five requests per scene and 42 per documentary per run. It caches images
  locally and stops requesting them after three consecutive failures.
  New inserts have no corner label. Weekly uploads still declare synthetic media.
  The switch defaults off. The app cannot verify your billing plan. Paid accounts may
  incur charges, so keep it off there. No Gemini video generation is enabled.

## Preparation queue

The optional [online workflow](cloud/README.md) checks the private vault
twice daily when enabled. It can prepare stories while the laptop is off.
The dashboard can import reviewed scripts when opened. Rendering and
YouTube scheduling start only on the laptop with an explicit dashboard action.
Expand **Online preparation history** to see lifetime Gemini requests, approvals,
average requests per approval (including retries and discovery) and reasons for holds.

On Saturday, click **Review last week** beside **Render only**. It reads the
seven completed reporting dates ending yesterday using the existing YouTube
connection. Expand the review for retention drops, thumbnail and opening
checks, traffic sources, Shorts and the next writing experiment. Monthly
earnings are shown separately when already authorized. A small audience
keeps the standard experiment, while script and thumbnail checks still apply.

The report stays in `data/audience_reviews/YYYY-MM-DD.md`. With cloud sync on,
the button shares only a date and predefined lesson choices with the private
vault. If sharing fails, click again the same day to retry the saved review.
Future writing sessions use the newest selection for up to 14 days from its
end date. Existing approved scripts stay unchanged. The button never renders,
schedules or uploads a video. Use **Render and schedule** separately when ready.

The worker targets 12 discovered topics, 12 researched stories and 10 approved
scripts in separate queues. There is no Windows scheduler. Signing in, opening
the dashboard and checking inventory never start preparation. To inspect the
local queue without calling a provider, run the following command.

```powershell
.\.venv\Scripts\python.exe -m yt_tier1_engine refill --status
```

Running `refill` without `--status` explicitly starts one pass on the current
machine and may use Gemini quota and local CPU. It does not install a timer.
Each pass attempts up to six research assignments and two script assignments.
Full queues skip provider calls. Missing sources and failed evidence checks
exclude stories from the reserve. Quota interruptions retain saved work for
the next pass. The targets depend on usable sources, quota and time online.
Preparing a story can generate local voice tracks to check timing. This task
never renders a full video, authorizes YouTube, reserves slots or uploads.

### How the evidence review works

In supervised preparation, `documentary.verify_evidence` enables a review
before writing. Direct research tries related coverage from the queue and
up to two RSS feeds. A feed summary alone cannot qualify a story. The reviewer
checks the central claim, quotes, dates, scope, units and uncertainty. For
claims flagged consequential the reviewer needs independent accounts. The
code also checks publishers, reported origins and overlapping text. These
checks are estimates of independence and can miss syndicated material.

Unsupported details and incomplete charts are left out of the writing brief.
An unsupported central claim puts the story on hold. The manager can request
one new opening before writing the body. The saved script includes the
accepted evidence and passages. Existing manual scripts keep their original
citations. Automated reviews can still miss context or reject valid paraphrases.

## Saturday production

When the dashboard opens, **Production checks** runs once after the queue
syncs. It checks the render drive, Kokoro, the selected renderer, FFmpeg
encoders, local YouTube setup and approved files. It repeats when the
queue changes and before production. **Check again** refreshes it on demand.
These checks make no network or model calls. The YouTube sign-in and
channel identity are verified separately when scheduling starts.

The online director prepares scene credits and spoken cues for local
motion shots. If the storyboard is sparse, the director can add relevant
alternative camera setups without changing narration. The laptop builds
original fallback images, three thumbnails and a source list in
`data/runs/<id>/prepared/`. A digest ties each cache to its approved
script. A missing or changed file triggers a rebuild of generated artwork.
Mismatched research or scripts stay out of production until repaired.
Charts use the verified dataset. Actual licensed footage and optional AI
inserts are still acquired during rendering. A sparse scene is a warning.
Final review checks the footage that made it into the edit.

The checks panel lists the last three local production attempts, their
duration, successful renders, confirmed schedules, failed assignments,
holds and operator pauses, stops or resumed batches. It recommends one
experiment based on saved audience data. The online worker receives no
channel metrics. For an optional click-through comparison, save a recent
English-language YouTube Studio export as `data/studio_ctr.csv` with
`Content` (YouTube video ID), `Impressions` and
`Impressions click-through rate (%)`. The comparison uses a file saved
within 14 days, at least three known documentaries with 500 impressions
each, and a gap of at least one percentage point below the sample median.
These are local experiment criteria. The dashboard reports missing data.

Start the local dashboard with `python -m yt_tier1_engine dashboard`. In Discover,
check the times in **Production queue**. **Render and schedule** authorizes
up to three public releases. It uses finished videos first, then approved
scripts, one at a time. It skips discovery, writing and Gemini shot planning.
Optional media providers can still be used during rendering. The combined
action checks caption coverage and audio, tries one correction on an
unapproved mix, and checks visual variety and thumbnail readability. The
editor compares new stock photos and clips to the last three available
shot records. A failed check can move the slot to another ready story.
Each passing video uploads privately with captions and a thumbnail before
YouTube schedules public release. The dashboard reads the saved YouTube ID
back from the channel and checks the release time before confirming the slot.
Resuming after a lost schedule response checks that same upload first.

For a local preview choose **Render only**. To release finished videos
without starting more renders use **Schedule rendered videos**. Neither
opening the dashboard nor syncing commits a release. Unfilled slots stay
open. The week resets on Saturday in India. Sunday at
11 am and Tuesday and Thursday at 5 pm follow New York daylight saving time.
Missed slots close. Midweek starts fill the remaining slots only.

Use the existing Gemini key, YouTube OAuth with caption access, local Kokoro
(`TTS_PROVIDER=kokoro`), FFmpeg and the normal rendering setup. Keep the computer
powered and online through scheduling. Windows requests idle sleep prevention
while the job runs. Closing the lid or stopping the server can interrupt it.

The preparation worker selects scored audience briefs, discovers more when needed
and uses the existing model fallback and usage controls. It requires supported reviewer
findings for packaging and every scene, checks originality, streams, thumbnail
files and caption alignment, and allows lower-risk single-source claims
with explicit attribution. Use the manual path for
anything requiring human review or different audience or disclosure settings.
Weekly uploads declare general audience and synthetic media.

Check the panel for each slot. Resume after a transient failure or delayed YouTube
processing. Three review holds end a run. If an upload is unconfirmed, inspect
Studio manually before taking further action. An uncertain upload stays blocked
to prevent duplicates. The SQLite schedule records the last confirmed state and
does not track subsequent manual edits in Studio.

### Production team and creative direction

Open Discover → **Production team** for the weekly roster, Gemini request count,
recent assignments, decisions, versions, and cumulative outcomes. The SQLite
`agent_work` table stores job history and timings. The interface shows the latest
60 entries. A task's completion measures execution, not factual quality or viewer
response. The manager is a local coordinator. Roles share existing Gemini calls,
local tools and authorized services. No new credentials are required.

The manager checks evidence coverage and originality, routes targeted corrections
through the existing reviewer, and holds unsupported scripts. Two Gate 1 holds
in the last five other decisions add more conservative drafting guidance.
Existing usage limits, approval checks and upload guards remain active.

Open a script or video and expand **Creative director**. New script packages
include estimated scene timing, shot briefs, camera and layout choices, sound
and transition notes, and up to three Shorts candidates with distinct evidence.
Edited shots use the narration clock in both renderers. Legacy fallback artwork
can still use zoom and layout. Sound and transition notes are guidance.
No Shorts are exported or published by this step.
Older scripts get a read-only preview. The team history starts with the first
weekly run after this upgrade.

The weekly manager skips topics without readable source excerpts before
spending quota on titles or narration. Manual summary-only drafts remain available.
The manager also holds titles that indicate cryptanalytic attack research.
In supervised production the writer delivers 8–24 scenes with cited narration
and a visual brief per scene. The director plans detailed shots after Gate 1.
If a draft has too few scenes, the manager first tries to cut long passages at
sentence boundaries while keeping the hook, charts and citations intact.
If validation still fails, the next attempt receives a targeted correction
within the existing three-attempt limit. Feedback from a story's own review
goes to the revision pass and future stories. It leaves that story's validated
writing checkpoints intact. Both quality gates still apply.

The Production team dashboard shows the manager and 16 specialists. Each has a
brief in `team.BRIEFS`. The scoring, research, packaging, writing and review
requests include the relevant briefs. Local roles run deterministic operations.
The manager records assignments, validation fields, decisions and handoffs.
During rehearsal the publisher only builds a private upload plan. Discovery,
live analytics, scheduling and remote backup remain outside a single-story test.

For QA, open `data/runs/<id>/visual_quality.json` and look under `shots`.
Counts reflect timeline appearances, including returns to the same asset.
Review sampled imagery for text artifacts and relevance. Passing technical
checks does not establish factual accuracy or the quality of generated art.

### Production supervisor

Open **Discover → Production team** to see the supervisor's review of the
manager and 16 specialists. Expand **Active corrections** to see which role
receives each change, individual video observations and the last verified
YouTube Help links. The first run also classifies earlier job records.

The supervisor runs inside weekly production and local rehearsals. It reviews
recorded outcomes and selected structured results without a separate model
call for every task. **Observed** means a task ran. **Passed** records an
explicit gate decision. Corrections use a fixed set of instructions. They
expire after three relevant successful checks or 30 days. Revisions use the
existing bounded editorial, evidence and storyboard requests. In particular,
the director gets the specific scene numbers with missing or repeated shots
and checks the revised plan again. Unresolved release issues can still hold a
story. An uncertain upload never triggers an automatic second upload.

A live 28-day refresh checks three official YouTube Help pages at most once
a week and reads the channel's own results. The only external material the
supervisor uses for coaching is a match to a known practice. Web pages
cannot change prompts directly, run code, override a gate or publish a video.
The dashboard shows which checks are current. Historical viewer data is
observational and cannot prove why a viewer left.

The documentary experiment starts with a baseline. It requires at least
two films with 100 reported US, GB, CA and AU views combined per film.
It can then test the opening, pacing or regional framing. A median 30-second
watch ratio below 65%, a drop of at least 8 percentage points or a target
share below half even after allowing for unknown geography can suggest a
test. A five-point median deficit in percentage viewed across at least three
trial and three baseline films pauses the experiment. These are internal
sampling choices. YouTube provides no guarantee of distribution or income.
Reports older than 14 days revert to baseline guidance.

The monthly target defaults to USD 2,000. Change
`STORYFOUNDRY_MONTHLY_GOAL_USD` in the local environment to adjust it.
For the optional **read-only** estimate of channel earnings in the previous
calendar month, authorize the extra scope once from the project directory.

```powershell
.\.venv\Scripts\python.exe -m yt_tier1_engine analytics --refresh --revenue
```

Normal weekly runs reuse an existing grant. Without permission or a reported
amount, the dashboard displays unavailable earnings. Only local SQLite and
the dashboard receive the amount. The weekly feedback Markdown and Gemini
prompts omit it. An offline sample never trains the supervisor.

### Automatic recovery and a local rehearsal

The weekly manager and the local rehearsal use `documentary.automation` in
`config/niche_config.yaml`. The rehearsal uses your existing API budget,
updates the selected local video's state and can approve both gates. It
does not reserve a release slot, publish, back up remotely or run cleanup.
Choose a discovered, researched or unfinished local story outside the weekly queue.

```powershell
.\.venv\Scripts\python.exe -m yt_tier1_engine test-production --video-id 21
```

- Discovery scores 12 candidates per batch. Missing or duplicated IDs get
  up to two more attempts. During direct-source research the manager may
  follow up to three relevant HTTPS articles on the same publisher's site.
  They do not count as independent sources.
- Check **Settings → Gemini usage → Today's requests by video, task and model**
  for failure categories and average request duration. Older failures have
  no recorded cause. Counts represent API attempts, so a successful reply
  can still fail the editorial checks. During supervised production, Search
  and ordinary generation have independent ten-minute cooldowns. When all
  Search models are cooling down, the researcher reads the source directly.
  If all text models are cooling down, only the first due to recover is tried.
- Review covers packaging and up to six items per batch. Failed claims can
  trigger up to three repair rounds. Revised copy must pass the evidence
  checks again. Incomplete or unsupported stories cannot auto-publish.
- Weekly planning uses `kokoro_words_per_minute` as an initial estimate.
  The manager measures actual local narration after evidence checks, then
  tries an insert-only expansion for a short script if the evidence allows.
  It checks the added material and measures again. The 10–12 minute range
  stays advisory. Watch for a duration warning on the team panel.
- While the worker remains open, transient production failures retry after
  30 and 120 seconds. A positive local daily cap can wait for local midnight
  if the slot is still viable. Provider quota resets are unpredictable.
  A stopped worker needs an explicit resume. Check YouTube Studio after an
  uncertain upload. The manager never automatically repeats that insert.
- Kokoro measurement has a five-minute inactivity limit. Individual media
  commands have deadlines. Valid FFmpeg segments are reused when inputs
  match. The visual checks compare chart values against the dossier, replace
  exact stock duplicates and score thumbnail contrast and title overlap.
  These checks cannot determine whether every visual is editorially appropriate.

### StoryFoundry studio and Shorts

Preview a finished local video without uploading or using AI credits.

```powershell
python -m yt_tier1_engine studio-preview --video-id 8 --count 3
```

Use an ID with a saved script, final MP4 and matching SRT. The default output
is `data/studio-preview/8/`. It includes channel artwork, sample cutaways,
three thumbnails, checks on the original master and captioned vertical edits.
Channel artwork stays local. Weekly production samples frames every three
seconds and checks for blank frames, prolonged freezes, excessive fallback
artwork and low thumbnail contrast. See `visual_quality.json` in the run folder.
These checks cannot judge factual accuracy or predict click-through rates.

In Discover, **Additional public Shorts** defaults to Off. Choose up to two
or three per upcoming documentary before starting the weekly job. This also
applies to upcoming stories already scheduled for that week. The first edit
plan is kept on retry. Each Short uses 15–59 seconds of the finished story
and releases 4, 21 or 27 hours after the parent. Fewer may qualify. An
uncertain insert stops retries for that story. Check YouTube Studio before
any manual recovery. A failed edit does not block the documentary backup.

Live analytics refresh checks up to 60 scheduled edits. Ranking can favor
question scenes when at least five stories have comparable pairs, each clip
has 100 views including 50 from the US, GB, CA or AU, the median retention
gap reaches eight percentage points and at least 80% of pairs agree. The
reverse signal restores standard ranking. This is observational evidence.
It never changes the approval gates, source material or publishing permissions.

### Controlling weekly production

The weekly panel shows elapsed time, the current step, and the active Gemini
model and attempt. Each Gemini attempt has a three-minute deadline. A timeout
advances to the next configured model if the task allows fallback. Single-attempt
reviews and optional expansion keep their request limits. A request already
sent to Google may consume quota even if its result is discarded.

**Pause** waits for a safe boundary. **Resume** continues in the same session.
**Stop production** ends the batch without shutting down the dashboard.
A render operation or private upload already in progress can finish first.
Existing YouTube schedules remain active. Opening the dashboard never starts
production. Use **Resume scheduling** to continue the current week's saved slots
after a stop or restart. The worker reuses matching checkpoints automatically
and blocks unconfirmed uploads for inspection in YouTube Studio.

### Automatic maintenance

Scheduling a weekly release refreshes the last 28 complete days of YouTube performance.
Preparation uses the latest saved report. A same-day report covering all uploads can be reused. If the API
is unavailable, production continues with any saved report. The dashboard's
manual refresh is still available. The laptop must be online for fresh data.

After a successful weekly GitHub backup, cleanup checks previously uploaded
projects, including older manual uploads. It verifies the local final video
and confirms that YouTube processed the matching StoryFoundry upload and that
it is public or scheduled. It removes only temporary scene clips listed in the
render manifest and duplicate staging files with identical local originals.
Final videos, original audio and visuals, scripts, captions, thumbnails and
database backups stay on disk. The weekly panel reports the space reclaimed.
No background timer runs while the laptop is off.

### Optional private GitHub backup

Create a private repository initialized with a README. Set
`STORYFOUNDRY_VAULT_REPO=owner/storyfoundry-vault` in the local ignored `.env`.
Set `STORYFOUNDRY_VAULT_AUTH=git` to use the owner's saved GitHub login through
Git Credential Manager. Alternatively, `STORYFOUNDRY_VAULT_TOKEN` takes priority
if set to a fine-grained token with Contents read/write for that repository alone.
Restart the dashboard after changing settings.
On batch completion, the laptop checks repository visibility and saves a ZIP
under `weekly/` containing the schedule, scripts with sources, credits, SRTs
and thumbnails. No MP4, raw database or OAuth files are backed up. Local files
remain in place. YouTube handles release independently of backup success.
GitHub Actions runs software tests on push, pull request or manual dispatch.

## MVP scope

The initial foundation includes:

- A Python package and SQLite-backed video state machine.
- A configurable niche profile.
- Topic ingestion from configured YouTube benchmarks and free feeds.
- Gemini-grounded research with source-linked, Pydantic-validated dossiers.
- Packaging-first, dossier-grounded script drafts with claim-linked scenes.
- Approved-script media assembly with scene-level TTS, licensed stock assets,
  generated evidence visuals, captions, and thumbnails.
- A CLI and local browser dashboard for topic submission, workflow actions, and
  dossier/script review.
- A local test suite with mocked APIs and no live service calls.

The CLI supports Gate 2 approval, private or unlisted uploads, and analytics feedback.
Research dossiers and script packages still require human review before any paid
production. Do not put API keys, OAuth tokens, or generated media in Git.

## Setup

Requires Python 3.11 or newer.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e .
python -m unittest discover -s tests -v
```

The SQLite database is created on demand at `data/pipeline.db`. Keep local
credentials and generated data out of Git.

## Ingest topics

```powershell
python -m yt_tier1_engine ingest --limit 10
python -m yt_tier1_engine queue
```

The CLI loads a project `.env` file automatically (process environment variables
take precedence). Configure `GEMINI_API_KEY` and `YOUTUBE_API_KEY` there or in the
process environment.
Benchmark-channel ingestion uses the YouTube Data API; feed ingestion can still
run without a YouTube key. SEC requests require an identifying `SEC_USER_AGENT`
contact string. Gemini scores candidates 1–10. Automated discovery requires
at least 7/10, a match in the US, UK (GB), Canada or Australia, a reason for
viewer interest and an original angle. These are editorial filters. They cannot
limit organic distribution by country or guarantee revenue. Manual and older
topics remain available. The audience brief stays separate from factual evidence.
Ingestion avoids duplicate source
URLs and targets the configured evergreen/trending ratio; if one type is
unavailable, it fills the requested limit from other eligible candidates when
possible and reports that the target mix could not be met.
The configured sources are the six benchmark channels, TechCrunch, Ars Technica,
Hacker News, and SEC EDGAR; academic arXiv feed ingestion is disabled. This
affects new ingestion only—older arXiv topics already in `data/pipeline.db`
remain queued and may still be selected for research.

## Run grounded research

```powershell
$env:GEMINI_API_KEY = "your-key"
python -m yt_tier1_engine ingest --limit 5
python -m yt_tier1_engine queue
python -m yt_tier1_engine research
```

Set `YOUTUBE_API_KEY` to include benchmark mining. Set `SEC_USER_AGENT` to an
identifying contact string for SEC requests. Ingestion also uses configured free
feeds, scores candidates with Gemini, and prints the IDs of queued videos.

The `research` command is the one-video live test: it selects the highest-scored
`DISCOVERED` topic (or accepts an explicit `--video-id`) and first tries Gemini
with native Google Search grounding. With multiple research models, each 429
switches to the next model after one second. A single model gets one retry.
If grounding exhausts all models on 429 or 503, it fetches the topic's primary source
with browser request headers and trafilatura, then uses `models.direct_research` for a
source-only dossier without Google Search. If the primary URL is blocked, the
RSS title and summary can still produce a clearly labeled summary-only draft;
every evidence item is marked uncorroborated and requires manual fact-checking.
It validates the structured result locally with Pydantic, stores
`data/runs/<video-id>/dossier.json`, and advances the video to `RESEARCHED`.
Model chains are ordered in `config/niche_config.yaml`. Topic scoring starts with
the high-throughput `gemini-3.5-flash-lite`; grounded research starts with the
stronger `gemini-3.8-flash`. For calls without Search, the client retries 429 errors
with bounded backoff, then advances through the remaining configured models.
Script generation uses its own configured chain with the same failover policy.
Other API errors do not trigger the direct-source fallback. Google Search
grounding may have separate quotas or billing from model RPM/RPD limits.
API-backed scoring and research can incur usage charges. Claims carry source
URLs, corroboration status, and uncertainty flags; model output is not a
substitute for editorial verification.

## Prepare for Gate 1

Select a story under Discover and click **Prepare for Gate 1**, or run

```powershell
python -m yt_tier1_engine prepare --video-id 1
```

This runs research, drafting and source review, then stops for human approval.
It allows single-source drafts and keeps their warnings. Retry with the same ID
to resume from saved research. SQLite checkpoints reuse validated packaging,
body and review responses when the prompt, schema and model settings match.

With saved article excerpts the reviewer uses one Gemini request to check the
script and packaging and propose small factual edits. Flagged scenes with
matching quotes and valid edits get at most one additional request together.
The same model sees the revised scenes and evidence without the first verdict.
Only supported revisions that pass local checks replace the original wording.
Open **Review script** to inspect unresolved flags, citations and **Rechecked edits**.
Matching text does not guarantee a correct interpretation. Set
`models.auto_correct: false` to keep the initial review only.
Older dossiers without excerpts, summary-only drafts and reviewer failures
require manual verification. Set `models.reviewer` to `null` in
`config/niche_config.yaml` to skip the extra request.

## Generate a script draft

```powershell
python -m yt_tier1_engine draft --video-id 1
python -m yt_tier1_engine draft --video-id 1 --allow-uncorroborated
```

`draft` requires a saved `RESEARCHED` dossier and `GEMINI_API_KEY`. It runs a
packaging pass first (three title options, three thumbnail concepts, and a
75–90-word hook), then a four-act documentary targeting 10–12 minutes.
The default estimate of 165 spoken words per minute gives a target of
1,650–1,980 words. Adjust `documentary.words_per_minute` in
`config/niche_config.yaml` if narration speed changes. Actual runtime varies.
Short drafts can use one optional Gemini call before review to insert sourced
scenes while preserving the opening and ending. This requires a reviewer, source
excerpts, at least four distinct non-chart facts, room within 24 scenes and
budget for review. Set `documentary.expand_short_drafts` to false to skip it.
An unavailable or invalid expansion leaves the original draft intact. Word count is
informational and shown during Gate 1 review; any non-empty narration can be
approved by a human if its script checks pass. Scene claim
references and source URLs are derived from the dossier; chart specifications
are copied from its verified datasets. The format rotates among case-study,
chronological, and comparison styles. Optional `data/weekly_feedback.md` informs
future drafts.

The output is `data/runs/<video-id>/script.json`; the database advances to
`PACKAGED`, not `SCRIPT_APPROVED`. Review and approve it in the local dashboard
before any future rendering workflow. This command does not start TTS or rendering.
If the dossier has some corroborated facts, uncorroborated facts in packaging
require `--allow-uncorroborated`. A dossier with no corroborated facts may
proceed automatically, but the saved package sets `fact_check_required` and
adds a Gate 1 review warning. The dashboard enables this option with a visible
single-source warning; fact-check the script before approval.

## Review a rendered video

Under **Video**, select a rendered item. Review the video, upload text,
citations and thumbnail options. Choose the intended audience and disclosure
for that specific video. Approval records the choices without uploading.
The following example is for a general-audience video with synthetic content.

```powershell
python -m yt_tier1_engine approve-video --video-id $videoId --made-for-kids no --synthetic-disclosure yes --thumbnail 2
python -m yt_tier1_engine upload --video-id $videoId --privacy private --dry-run
```

Existing CLI workflows can omit the audience flag to leave the designation
unset. Without a thumbnail selection the first available thumbnail is used.
The uploader adds chapters when caption text matches the script and supports
at least three chapters of ten seconds or more, starting at 00:00. Review
the preview before upload. Local checks cannot confirm channel eligibility.

## Connect a YouTube channel

Enable YouTube Data API v3 and YouTube Analytics API in the same Google
Cloud project. Configure Google Auth Platform and add your account as a
test user if the app is external and in testing. Create a Desktop app OAuth
client and save the downloaded JSON as `data/youtube_client_secrets.json`.
Keep the file private. From the project root on Windows, run

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[youtube]"
.\.venv\Scripts\python.exe -m yt_tier1_engine youtube-connect
```

Choose the account for your channel in the browser. The first connection
requests read-only YouTube and Analytics access. Check the channel name and
ID printed in the terminal. The command does not upload or change video
state. The token is saved locally in `data/youtube_token.json`. Override the
two locations with `YOUTUBE_CLIENT_SECRETS_PATH` and `YOUTUBE_TOKEN_PATH`.
Keep them separate and outside version control.

Live uploads request additional consent when needed. Caption insertion
requires the broader `youtube.force-ssl` scope. Dry runs skip authorization.
See [Google's Python quickstart](https://developers.google.com/youtube/v3/quickstart/python)
and [caption permissions](https://developers.google.com/youtube/v3/docs/captions/insert).

## Weekly YouTube feedback

Preview the report offline with fictional metrics in a separate file.

```powershell
python -m yt_tier1_engine analytics --days 28 --dry-run --output data/weekly_feedback.sample.md
```

For live reports, enable the YouTube Analytics API and YouTube Data API v3
in the OAuth project. Use the uploader's local desktop client and token paths
(`YOUTUBE_CLIENT_SECRETS_PATH` and `YOUTUBE_TOKEN_PATH`). The first analytics
request may prompt for YouTube and Analytics read access.

```powershell
python -m pip install -e ".[youtube]"
python -m yt_tier1_engine analytics --days 28
python -m yt_tier1_engine analytics --days 28 --refresh
```

Select an uploaded story under **Video** and click **Refresh YouTube data** to
update all uploads, equivalent to the second command. Opening the dashboard
only reads the local snapshot. The refresh writes `youtube_performance.json`
beside the database and updates weekly feedback for future scripts.
Lifetime views, likes and comments can arrive before Analytics reports watch
time, traffic sources or retention. The Analytics window ends yesterday.
The 30-second watch ratio uses the nearest available retention sample.
Use YouTube Studio for impressions and click-through rate.

The Script and Video tabs flag possible mismatches between the title, first
35 words and thumbnail text. These are local wording checks, not judgments
about viewer response. Review all three options before choosing a thumbnail.
Gate 1 highlights matching passages of 16 consecutive words across saved source
excerpts, earlier scenes and up to 30 previous scripts. A match can be a valid
quote. Check attribution, regional scope and original analysis even when there
are no matches. At Gate 2, review the visuals, licensing and disclosure choice.

The report covers the requested calendar days through yesterday for SQLite
videos marked `UPLOADED`. It ranks average percentage viewed and identifies
the largest drop between reported retention points. Both modes replace the
chosen output file (default `data/weekly_feedback.md`). Script generation
ignores sample reports. Reporting leaves the videos available for future runs.

## Local dashboard

```powershell
python -m yt_tier1_engine dashboard
```

Open the printed `127.0.0.1` address in your browser. The responsive creator
dashboard separates the workflow into Discover, Research, Script, and Video
tabs. The shield button opens connection readiness and the selected voice
provider; it shows only whether credentials are configured, never their values.
Research, script generation, and approved-video builds run as background jobs.
Review the dossier and script before approval; approval only advances to
`SCRIPT_APPROVED`. Rendering is a separate action on the Video tab, and the
resulting local MP4 and captions can be previewed or downloaded there.

Open **Settings** at `http://127.0.0.1:8765/#settings` for local tool,
credential presence and storage checks. Restart the server after editing
`.env`. Diagnostics do not authenticate with providers. **Back up database**
saves a verified SQLite snapshot to `backups/` beside the database. Copy
snapshots to separate storage to protect against drive failure. Back up
media and configuration separately.

While the dashboard runs, it checks at startup and hourly for today's
local SQLite snapshot. The first check each day creates a verified
`backups/daily-<database filename>-YYYY-MM-DD.sqlite3` beside the database.
Manual snapshots are independent. No copies are automatically deleted.

### Gemini usage and request limits

In **Settings → Gemini usage**, save a daily request limit shared by the
dashboard and CLI using this database. Blank means unlimited (default).
Zero pauses new Gemini requests. The count resets at local midnight.
Each scoring, research and drafting attempt reserves a slot before network
access. Failures, retries and model switches consume slots. A crash can
leave an interrupted reservation counted for the rest of the day.

Open Settings or run diagnostics to refresh today's breakdown and monthly
totals. Tracking starts with this version. The usage table stores counts
and task identifiers without prompts, responses or API keys. Token totals
cover only calls with usage metadata. This local cap does not control
other applications or Google billing.

Optional: define `GEMINI_RATES_INR` in the environment as a JSON object
mapping each exact model ID to a pair of input and output prices in INR
per million tokens. For example, the fictional rate entry
`{"example-model":[10,20]}` means ₹10 per million prompt tokens and ₹20
per million remaining tokens. Rates apply when requests complete. The
dashboard leaves today's estimate unavailable if any attempt lacks rates
or metadata. Estimates exclude search fees, cache discounts and pricing tiers.

The server binds only to loopback, uses same-origin checks for write requests,
and does not enable CORS. Use `--port` to select another local port, or
`--database`, `--config`, and `--output-dir` before the `dashboard` subcommand to
choose local data paths.

## Build an approved video

Install FFmpeg and ffprobe on `PATH` with H.264 (`libx264`) and MP3 (`libmp3lame`)
support. Python dependencies include Matplotlib and Pillow for generated visuals.
Pexels/Pixabay keys are optional: the builder first tries configured stock video
providers, then searches Wikimedia Commons for eligible landscape photos with
commercially usable attribution licenses. If neither source yields a suitable
asset, it generates a styled evidence card and continues. Review recorded
attribution and license terms before publishing. Configure `.env` as needed:

```text
RENDER_ENGINE=ffmpeg
BG_MUSIC_PATH=
TTS_PROVIDER=kokoro
KOKORO_LANG=a
KOKORO_VOICE=af_heart
ELEVENLABS_API_KEY=
ELEVENLABS_VOICE_ID=
CARTESIA_API_KEY=
CARTESIA_VOICE_ID=
PEXELS_API_KEY=
PIXABAY_API_KEY=
```

`TTS_PROVIDER` accepts `mock`, `kokoro`, `elevenlabs`, or `cartesia` and defaults
to `mock` when unset to avoid unexpected generation. Mock creates silent scene
MP3s for assembly testing; it is not publishable narration. Kokoro runs locally
without a voice API key. Install the optional dependencies with:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install torch --index-url https://download.pytorch.org/whl/cpu
python -m pip install -e ".[kokoro]"
```

The Kokoro extra installs PyTorch and model dependencies, so it is a sizeable
download. The currently published Kokoro/Misaki packages require Python 3.12 or
older, so use the Python 3.12 virtual environment above if your system Python is
3.13. PyTorch is capped below 2.16 because the current English phonemizer
dependencies still use `torch.jit.script`. Its first run downloads model weights
and may take time; the 82M model is Apache-2.0 licensed upstream. The default
`KOKORO_LANG=a` and
`KOKORO_VOICE=af_heart` select American English. For British English, use
`KOKORO_LANG=b` and a compatible British voice such as `bf_emma`. Install
eSpeak-NG on Windows for English out-of-domain phonemization fallback (see the
[Kokoro Windows installation instructions](https://github.com/hexgrad/kokoro#windows-installation)).
Kokoro voice generation itself has no per-request API charge, but other workflow
services such as Gemini may still incur costs; a free voice does not make the
entire production pipeline cost-free. For paid providers, set their API key and
voice ID, then explicitly select that provider.

`RENDER_ENGINE` accepts `ffmpeg` (default) or `remotion`; shell variables take
precedence over the root `.env` file. The Remotion option keeps Python in charge
of research, script preparation, audio, and visual assets, then renders those
assets with the local Remotion/React composition:

```powershell
cd remotion
npm install
cd ..
$env:RENDER_ENGINE = "remotion"
python -m yt_tier1_engine build --video-id 1
```

For a fresh Remotion run, ingest and queue candidates, research and draft one
video ID, review and approve its script in the dashboard, then build it:

```powershell
$env:RENDER_ENGINE = "remotion"
python -m yt_tier1_engine ingest --limit 10
python -m yt_tier1_engine queue
$videoId = 1 # Replace with the selected ID from the queue.
python -m yt_tier1_engine research --video-id $videoId
python -m yt_tier1_engine draft --video-id $videoId
# Review and approve Gate 1 in the dashboard before rendering.
python -m yt_tier1_engine build --video-id $videoId
```

The Remotion project renders a 1920×1080, 30-fps MP4 with animated dossier
charts, scene transitions, Ken Burns motion, and SRT-synced captions. Long
scenes use the same narration throughout. Both engines alternate the main
visual and a locally illustrated takeaway every 5–8 seconds in scenes lasting
at least 10 seconds. The images overlap for a 0.4-second dissolve. FFmpeg
remains the default.

To preview a single scene with cached narration and local visuals, run

```powershell
python -m yt_tier1_engine preview-scene --video-id 4 --scene-id 4 --seconds 16 --engine remotion
```

Use `--engine ffmpeg` for the default renderer. Omit `--seconds` for the
entire scene. A shortened preview redistributes visual changes across the
requested duration. Preview files go under
`data/runs/<video-id>/previews/<engine>_<scene-id>/`. Repeating the command
replaces the preview. It leaves the final video and approval status intact
and requires no Gemini or speech generation calls.

Existing rendered videos are not modified by this setting. Set
`BG_MUSIC_PATH` to an owned or properly licensed local music file to add a quiet
music bed that is reduced while narration plays. Node.js 20+ and a working
Chromium installation are needed for Remotion; on first use, if Remotion reports
that its browser is missing, run
`cd remotion; npx remotion browser ensure` and retry. The default FFmpeg path is
unchanged.

Approve a packaged script in the dashboard, then run:

```powershell
python -m yt_tier1_engine build --video-id 1
```

This writes `data/runs/<id>/final.mp4` (1920×1080, 30 fps, H.264 CRF 20 with
AAC 192 kb/s), one cached `audio/scene_<id>.mp3` per scene, `captions.srt`, and
three distinct 1280×720 PNG thumbnails. Default captions are script-synced to
the generated scene audio durations. Optional transcription can use
faster-whisper:

```powershell
python -m pip install -e ".[whisper]"
python -m yt_tier1_engine build --video-id 1 --whisper-captions
```

The first faster-whisper run may download a model. Stock clips are selected at
landscape 1080p or higher; photos from Wikimedia Commons must be landscape and
at least 1280 pixels wide. Source, license, attribution, and commercial-use
status are recorded in SQLite `asset_licenses`. `commercial_ok` reflects the
identified license only—review the source and license conditions before
publishing. The video advances to `RENDERED` only after the MP4 streams,
captions, and all thumbnails pass verification.

## Initial development order

1. Validate ingestion and grounded research when project quotas are available.
2. Review a dossier and a generated script package for quality.
3. Build and review one complete video behind the script-approval gate.
4. Implement automated quality checks before considering uploads.

The channel focus and publishing assumptions in `config/niche_config.yaml` are
starting hypotheses, not guarantees of audience reach, monetization, or revenue.
