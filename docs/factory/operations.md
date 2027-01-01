# Operations Manager — Phase 10 (experimental)

Keep existing monitoring authoritative. UptimeRobot remains the external production availability monitor and alert sender; Factory only reads its existing monitor state. No monitor creation, pause, deletion, alert changes, direct production requests, SSH, cloud changes, deployment, paid AI use, or automatic remediation. Independent from coding workers and all other modules except core.

## Design

UptimeRobot v3 GET /monitors → allowlisted monitor ID/status mapping → private incident ledger → unapproved repair candidates → existing requirements/design/Gate 1 → operator-approved worktree manifest → existing worker/test/review/deployment gates. The final handoff is manual. Neither a monitor DOWN status nor a proposed fix proves a code problem. DNS, cloud tunnel, connectivity, maintenance or upstream outages may be the cause. Do not automatically restart or deploy production. No credentials in worker contexts.

Official [API overview](https://uptimerobot.com/api/) and [v3 docs](https://uptimerobot.com/api/v3/) state API access is included in Free, with up to 50 monitors, five-minute checks and 10 API requests/minute. [v3 migration](https://uptimerobot.com/blog/introducing-the-uptimerobot-v3-api/) documents GET /monitors and bearer authentication; [schema reference](https://skmtc.dev/uptimerobot/apis/uptimerobot-api/docs/monitors/get) describes data/nextLink and status enum. Confirm current plan/response in live acceptance. A single fixed GET with limit=50 every 300 seconds per ledger, no auto-retries, no redirects, no proxies, no pagination follow-up; 429 honors Retry-After. Use just one poller per account, and coordinate any other API clients. More than 50 monitors or paginated result is explicitly unsupported, not false downtime. No new subscription needed for this integration under current terms.

Only ID and enumerated status are parsed; all URLs, passwords, custom headers, monitor names and body fields are dropped. Do not expose response bodies or keys to agents. Map explicitly reviewed numeric monitor IDs to neutral check IDs and repository slugs. DOWN is alert, UP is ok, other states including LOOKS_DOWN, PAUSED, STARTED, unknown status, missing monitor or provider error are unknown. Two observations of the same definitive state at least 300 s apart, at most 900 s apart, open or recover a single incident. Unknown, interrupted poll or stale gap breaks the chain, never closes the incident. No incident duplicate while open; new incident after confirmed recovery has a distinct ID. This is status polling, not complete incident-history collection: short outages between polls may be missed. Reports show stale/unknown after 15 minutes; existing UptimeRobot alerts continue independently. Poll exit 0 means complete observations, not all systems healthy; 2 means refused/incomplete. API failure persists unknown, not DOWN.

## Install and setup

```bash
python3 -B scripts/factory_modules.py configure --profile operations --output "$HOME/factory-ops.yaml"
python3 -B scripts/factory_modules.py install --config "$HOME/factory-ops.yaml" --bundle "$HOME/factory-ops-runtime"
python3 -B scripts/factory_modules.py verify --bundle "$HOME/factory-ops-runtime"
```

Copy [example config](../../templates/factory/operations.example.json) to a private operator location and replace dummy IDs/slugs. Omit optional external checks until a trusted collector exists. The key is **read-only** from the UptimeRobot dashboard Integrations & API > API. Do not use an account write key, do not paste the key into chat/project files, and do not give it to AI workers. The CLI confirmation is operator attestation, not proof of key privilege. A dedicated OS identity and private state are required. The runner uses TLS and a fixed host, no proxy or redirect. Use separate credentials and OS environment from development workers. Install does not access a provider or configure monitoring.

```bash
CLI="$HOME/factory-ops-runtime/scripts/factory_operations.py"
mkdir -p "$HOME/factory-ops-state"
chmod 700 "$HOME/factory-ops-state"
ROOT="$HOME/factory-ops-state/default"
python3 -B "$CLI" --root "$ROOT" init --config /absolute/private/operations.json
# In a trusted terminal, enter read-only key without shell history:
read -rs UPTIMEROBOT_API_KEY; export UPTIMEROBOT_API_KEY
python3 -B "$CLI" --root "$ROOT" poll --read-only-key-confirmed
unset UPTIMEROBOT_API_KEY
python3 -B "$CLI" --root "$ROOT" report
```

Verify monitor mappings, live response, account privilege, expected states and absence of secret fields in ledger. Use a separate disposable test monitor for DOWN/UP acceptance rather than breaking production. Timer templates are optional user-systemd examples; review paths, permissions, unit semantics and WSL2 user-systemd availability first. Use a private owner-only EnvironmentFile at ~/.config/factory-ops/default.env (UPTIMEROBOT_API_KEY=...); never commit it, keep directory mode 0700/file 0600. Copy reviewed units to ~/.config/systemd/user/ and explicitly enable factory-ops@default.timer only after live acceptance and operator approval. Disable/stop timer before changing state or upgrading; no auto enable. On WSL2 suspended/off, Factory polling stops; UptimeRobot itself continues independently. Service timeout is 60 seconds; interrupted polls retain cooldown. Do not attach production keys to the Docker worker image.

## Other monitoring and remediation

Trusted collectors for local redacted application error counts, existing CVE tools such as quiet-cve, dependency scanners, or other availability monitors can submit [normalized observation](../../templates/factory/operations-observation.example.json): exact check ID, Unix epoch seconds (replace 0 with actual collection time), and enum ok/alert/unknown. Only externally configured check IDs are allowed. Observations must be fresh (within five minutes), strictly spaced at least five minutes, and come from a trusted operator; use unknown for missing or incomplete source data. No raw logs, stack traces, customer data, CVE payloads, prompt text or attachment URLs accepted. This is a normalized intake contract, not an implemented log scraper, vulnerability scanner, webhook server or AI root-cause analyzer; integrate and verify collectors separately.

```bash
python3 -B "$CLI" --root "$ROOT" ingest --observation /absolute/private/normalized.json --operator-confirmation
python3 -B "$CLI" --root "$ROOT" report
```

Report produces JSON with source health, timestamps, historical incidents and repair_candidates for active incidents. Candidate IDs deduplicate work in one ledger; preserve root identity if using multiple ledgers. They are not valid scheduler manifests, GitHub issues, or worktrees. Review evidence/actual symptoms, assign scope and priority, use the existing requirements/design Skills, and approve the specific Gate 1 design and manifest using [worktree scheduler](worktrees.md). No monitor data grants authority. Root-cause analysis can use independently approved sanitized evidence via existing subscription-backed agents; no raw log or direct API sending. Recovery marks observed status only, not release or fix success. If a code task is already approved, monitor recovery does not cancel it.

Max 500 incidents per ledger; archive after quiescing and reconcile open candidates before rotating. No silent incident eviction. Config is pinned in state and owner-only; create a new ledger for config changes, never edit live state. The state/flags are not a malicious same-user boundary. On skipped/missing polls, stale reports are explicit. No real account/API/key, production server, WSL2 timer or external collector tested as part of this POC; unit tests use synthetic responses and local filesystem.

