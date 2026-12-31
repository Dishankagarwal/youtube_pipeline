# Online preparation

The private [StoryFoundry vault](https://github.com/Dishankagarwal/storyfoundry-vault/actions/workflows/storyfoundry.yml) runs the preparation workflow. When enabled, GitHub schedules checks at 03:17 and 15:17 UTC (08:47 and 20:47 India time). GitHub may delay a scheduled job. No Windows task is installed.

| Queue | Begin below | Refill to |
| --- | ---: | ---: |
| Eligible topics | 10 | 12 |
| Research with readable source text | 10 | 12 |
| Reviewed scripts | 7 | 10 |

A pass attempts up to six research assignments and two scripts. Only direct web sources are used. The runner estimates narration duration and leaves media rendering, voice synthesis and YouTube authorization to the laptop.

The reviewer checks the central claim against saved article text before drafting. Missing evidence can trigger a bounded search of the queue and two RSS feeds. Consequential claims require two independent accounts. A held story stays out of the approved reserve. The dashboard shows reasons for holds and average requests per approved script under **Online preparation history**. A pass that reaches its internal time or request limit saves progress for the next run. Provider outages and failed saves still surface as errors.

## Operating limits

- One run at a time. The job timeout is 15 minutes. Preparation checks its own ten-minute deadline between operations. At two runs per day the scheduled ceiling is 930 runner minutes in a 31-day month. Manual runs and other repositories consume additional allowance.
- The production queue reserves up to 24 Gemini attempts per pass and 48 per UTC day. The reservation includes retries and survives a stopped job. A full inventory makes zero Gemini requests. The isolated probe uses one additional request when manually dispatched. Local Gemini activity has separate counters.
- These are application limits. Before enabling, check the [GitHub spending controls](https://github.com/settings/billing/budgets) for Actions and confirm the Gemini project and Worker have no paid overages. Keep the schedule disabled if unsure. Disabling the schedule leaves manual dispatch available and does not cancel a running job.

## Deployment and verification

From the project root in PowerShell, use the installed Python environment and Git Credential Manager. The vault must be private, match the pinned repository ID and have Actions enabled. The deployer needs write access to repository contents, workflows and Actions variables. The job receives a temporary repository token and a short-lived identity scoped to this workflow.

1. In Cloudflare, use the Worker named `storyfoundry-gemini`. Store `GEMINI_API_KEY` under **Settings → Variables and Secrets** as a **Secret**. Keep it out of GitHub. Anyone able to change the Worker code must be trusted with that secret.
2. Set `CLOUDFLARE_ACCOUNT_ID` and a temporary account-scoped Workers Scripts edit token named `CLOUDFLARE_WORKERS_TOKEN` in the local ignored `.env`. The deployer preserves the existing encrypted binding. The separate image generation token is unrelated. Revoke the deployment token after setup and remove it from the local file when no longer needed.
3. Build and verify the Worker, then publish the allowlisted files. The vault update is a fast-forward and preserves existing weekly backups. The deployment writes only the public endpoint to the Actions variable `STORYFOUNDRY_GATEWAY`.

```powershell
$env:PYTHONPATH = "src"
Push-Location cloud/gateway
npm.cmd ci --ignore-scripts
npm.cmd test
npm.cmd run build
Pop-Location
.\.venv\Scripts\python.exe cloud/deploy_gateway.py
.\.venv\Scripts\python.exe cloud/deploy_vault.py deploy
.\.venv\Scripts\python.exe cloud/deploy_vault.py probe
```

4. Check the probe's result in Actions. Then run `resume` and check its result. The probe simulates a provider outage, saves a fixture and checks one live Gemini response. The next runner restores the fixture, verifies a single import across two syncs, and tests the full-queue guard. These checks never fill the production queue.
5. Use `enable` or `disable` as the last argument to `cloud/deploy_vault.py` to set the Actions variable `STORYFOUNDRY_ONLINE`. The scheduler requires `true`. A manual **Run workflow → prepare** starts a real pass independently of that variable.

## Dashboard and recovery

**Review last week** is a manual desktop action. The existing preparation
workflow reads the latest selection from `preparation/coaching.json` before
writing. It accepts only a date, a known experiment and known lesson names.
Detailed reports, revenue and YouTube tokens remain on the laptop. The
deployer initializes an empty selection once and preserves subsequent reviews.
A missing, invalid or expired selection leaves standard preparation available.
No extra schedule or Cloudflare permission is required.

Use `STORYFOUNDRY_CLOUD_SYNC=1`, `STORYFOUNDRY_VAULT_REPO=Dishankagarwal/storyfoundry-vault` and `STORYFOUNDRY_VAULT_AUTH=git` in the local ignored `.env`. Restart the dashboard after changing these settings. Opening the page imports reviewed packages, and **Sync approved scripts** retries on demand. The local four-second status refresh makes no GitHub calls. A completed render triggers a separate sync so the online reserve can be replenished.

The private vault keeps versioned preparation data in `preparation/queue.json.gz`. The test fixture uses `check.json.gz`. Only source URL hashes go back to `consumed.json` during sync. New local IDs are assigned on import. Existing matching stories retain their original state. A failed receipt write can be retried safely.

A missing, corrupt or oversized queue stops preparation. Pause the workflow and restore the affected file from its most recent valid private Git revision. Preserve current consumed hashes and verify the daily reservation before resuming. Never substitute a desktop database for online state.
