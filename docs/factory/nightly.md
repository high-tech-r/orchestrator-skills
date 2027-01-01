# Phase 5 — Nightly autonomous batches (experimental, opt-in)

Nightly operation is a host-side extension of the existing Docker Worker
Launcher. It does not install a service, create an account, enable paid usage,
approve gates, merge, push, deploy, or schedule anything by default. No model
calls are made by the scheduler or report generator. The Docker backend remains
mandatory for unattended operation.

## Authorization and safety

Before arming, finish [Docker live acceptance](docker.md): verify image build,
account-free smoke, both subscription logins, actual small feature execution,
permission denial, container stop and scope verification. Confirm approved
egress restrictions and disabled paid usage. The operator's acceptance evidence
is an attestation (not machine-verified test proof). Never let a worker invent
its own approval or evidence. Use one private factory root under WSL Linux,
and trusted launcher code outside the worker workspace. The same single-writer
launcher lock prevents overlapping manual/nightly runs.

An operator can approve **1–7 consecutive nights** at once, starting within 30
days. The schedule uses an explicit IANA time zone and local window (15 minutes
to 12 hours). A night is identified by its local start date, even after
midnight. Ambiguous/nonexistent DST boundary times are refused. Example: Japan,
22:00–06:00, 3 nights. Copy the [schedule template](../../templates/factory/nightly-schedule.example.json)
and fill in actual dates.

The exact plan and Docker config are frozen in the private approval receipt;
the complete scheduler manifest (including provider, scope, Tier, dependencies,
Gate 1 evidence, concurrency and base) is hash-pinned. Changing the original
plan/config files does not change the approved copy; manifest drift refuses
launch. To change or extend an approval, explicitly arm again. The approval
expires automatically after its last window. Store no secrets in the plan,
evidence, or schedule.

Use the approved [launcher plan](launcher.md), but all resume_evidence values
must be null: blocked jobs may only resume via separate operator-approved
manual launcher invocation. Max starts and pending-review limit are per batch;
the nightly limit is the smaller of approved batch duration and remaining
window time. At most one batch is attempted for each local start date, even
after re-arming or supervisor death. Failure is never a reason to retry within
that night. Within the same multi-night approval, previous failed task attempts
and provider holds persist; independent pending work on the other provider may
continue the following night. Incomplete/failed nightly receipts require human
reconciliation and re-arming. New tasks or provider changes require new approval.

## Commands (operator only)

Set ROOT to the same private scheduler root used by the existing launcher.
Run from the trusted Orchestrator-skills checkout. The commands below are
not executed by installation; only run arm after actual acceptance.

```bash
python3 scripts/factory_nightly.py --root "$ROOT" arm \
  --schedule /absolute/approved-nightly.json \
  --plan /absolute/approved-launch.json \
  --docker-config /absolute/factory-docker.json \
  --docker-acceptance-evidence "PATH/ID of reviewed live acceptance receipt" \
  --isolated-environment-confirmed --subscription-only-confirmed

# A single tick checks the clock and approved window. No action outside it.
python3 scripts/factory_nightly.py --root "$ROOT" tick

# Pause future launches AND request stop of current nightly workers.
python3 scripts/factory_nightly.py --root "$ROOT" pause

# Morning report: use the date the night started, not the morning date.
python3 scripts/factory_nightly.py --root "$ROOT" report --night YYYY-MM-DD
python3 scripts/factory_nightly.py --root "$ROOT" report --night YYYY-MM-DD --json
```

Re-arm explicitly after inspecting shutdown, worktree, leases, outstanding
approvals and billing. Re-arming does not clear a night's durable intent or
force a retry. Stop is cooperative with supervisor polling: it verifies actual
container state and preserves scratch. Wall-clock cutoff is checked before
claim/start, after Docker snapshot/create preflight, and at supervision polls,
in addition to monotonic time limits. Blocking Docker/Git/auth calls, host
suspension and OS scheduling can delay actual termination; no hard real-time
guarantee. If daemon or supervisor dies, inspect container ID/receipts and
reconcile leases; never assume expiry stopped a worker.

## Optional WSL2 systemd user timer (not installed/enabled automatically)

On a running WSL2 distribution with systemd user session, copy the two
templates from templates/factory/systemd after operator acceptance. Example
instance is sample; one instance per factory root. EnvironmentFile must use
absolute canonical Linux paths, no shell substitutions. Do not put secrets
in it. The service runs as the current user, not root.

```bash
mkdir -p "$HOME/.config/systemd/user" "$HOME/.config/orchestrator-factory"
cp templates/factory/systemd/factory-nightly@.service "$HOME/.config/systemd/user/"
cp templates/factory/systemd/factory-nightly@.timer "$HOME/.config/systemd/user/"
# Edit the file below with your actual absolute paths.
cat > "$HOME/.config/orchestrator-factory/sample.env" <<'ENV'
FACTORY_SCRIPT=/home/YOUR_USER/projects/orchestrator-skills/scripts/factory_nightly.py
FACTORY_ROOT=/home/YOUR_USER/factory-sample
ENV
chmod 600 "$HOME/.config/orchestrator-factory/sample.env"
systemd-analyze calendar '*-*-* *:00/5:00'
systemctl --user daemon-reload
# Enable only after reviewing the configuration and actual Docker acceptance.
systemctl --user enable --now factory-nightly@sample.timer
systemctl --user list-timers factory-nightly@sample.timer
journalctl --user -u factory-nightly@sample.service
```

The timer checks every five minutes; the Python schedule enforces timezone,
date window, intent, pause and approval. It does not replay missed nights.
No persistent catch-up, restarts or permission elevation. A concurrent manual
launcher produces a visible lock refusal. To disable future kicks:
```bash
python3 scripts/factory_nightly.py --root "$ROOT" pause
systemctl --user disable --now factory-nightly@sample.timer
```
Wait for the active batch to stop; inspect receipts and actual containers.
Stopping the timer alone does not stop an active service. If stopping the
service itself, it sends SIGINT to the supervisor and allows cleanup; a hard
kill still requires explicit reconciliation.

If `systemctl --user` answers `Failed to connect to bus`, the user manager is not
running; this happened on the WSL2 machine used for testing. Starting it also starts
every other enabled user service, so check `~/.config/systemd/user` first. The cron
alternative below needs no user manager.

### Alternative: user crontab

Tested on WSL2 on 2027-01-01. `tick` itself enforces the window, so the entry only
has to call it every five minutes. Use absolute paths; `%` must be written `\%`.
Check that cron is running (`systemctl is-active cron`), then add one line with
`crontab -e`, keeping any existing lines:
```
*/5 * * * * /usr/bin/python3 -B /home/YOUR_USER/orchestrator-skills/scripts/factory_nightly.py --root /home/YOUR_USER/factory-sample/factory tick >> /home/YOUR_USER/factory-sample/cron.log 2>&1
```
To stop: run `pause`, then remove that line with `crontab -e`. Do not use the systemd
timer and cron together for one factory root.

WSL systemd services do not keep the WSL instance alive by themselves. Windows
must remain awake, Docker Desktop/WSL must remain available and the user
systemd session must run. Alternatively use Windows Task Scheduler to invoke
the same fixed WSL command periodically (no second timer required). Do not
enable wake/linger/Windows task or change power settings without operator
approval. A missed execution is not reported as success. See Microsoft's
[WSL systemd guidance](https://learn.microsoft.com/windows/wsl/systemd) and
[systemd timer documentation](https://www.freedesktop.org/software/systemd/man/latest/systemd.timer.html).

## Morning report

Private ROOT/nightly/windows/YYYY-MM-DD.json records durable launch intent,
window, execution state, observed worker starts (unknown if not recorded),
provider holds, outcomes, selected tasks, SHA, changed paths, dependencies,
recorded Gate 2 evidence flag and specific next actions. Derived Markdown is
saved alongside it; use report to regenerate from authoritative JSON.
No raw secrets, prompts, CLI logs, leases, or arbitrary worker claims are
copied into the morning report. Logs remain private under ROOT/runs/RUN_ID.
A missing date says no run recorded; a starting receipt means completion
unconfirmed, NOT that a worker is still alive. Submitted = review pending;
accepted = separately recorded Gate 2/Tier review, not merged. The report
does not execute tests or imply that reported tests passed. Actual test
evidence needs independent verification at the submitted SHA. No changes to
central project_status.yaml or backlog.html in this prototype.

## Acceptance

Automated tests use actual disposable Git repositories, synthetic clocks and
fake Docker/CLI processes. Check midnight and DST boundaries, expired dates,
duplicate intents, shared lock, manifest drift, immutable approved plan,
pause, wall-clock cutoff, provider holds and failed attempts across nights,
incomplete receipts, no approval bypass and report correctness.
On WSL2, batches started by hand and one batch started by cron ran with real Codex
workers in practice repositories (see [live-verification.md](live-verification.md)).
The systemd timer, sleep/wake behavior, nightly (`tick`) runs of several hours, an exhausted allowance
and several consecutive nights remain unverified. Verify each before relying on it.

Phase 6 adds private asset status summaries to morning receipts when an asset store exists. Asset generation is not launched by the nightly timer. Do not include asset features in a coding plan; dependent code tasks wait for accepted and repinned asset checkpoints. See [assets.md](assets.md).
