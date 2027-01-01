# Control Center — Phase 11 (experimental)

A Japanese local operator dashboard with real state projections and a module selection/plan/config-download screen. Standalone optional core-only module, no JavaScript framework or Python packages. It doesn't replace existing CLI gates, authorize anything, launch workers, connect to UptimeRobot, poll providers, install modules, change state or deploy. No mock data shown by default.

## Start in WSL2/Linux

From the trusted framework branch, under a dedicated trusted operator account:

```bash
python3 -B scripts/factory_modules.py configure --profile control_center --output "$HOME/factory-control.yaml"
python3 -B scripts/factory_modules.py install --config "$HOME/factory-control.yaml" --bundle "$HOME/factory-control-runtime"
python3 -B scripts/factory_modules.py verify --bundle "$HOME/factory-control-runtime"

mkdir -m 700 "$HOME/factory-control-config"
(umask 077; printf '%s\n' '{"schema":1,"sources":[]}' > "$HOME/factory-control-config/dashboard.json")
python3 -B "$HOME/factory-control-runtime/scripts/factory_control_center.py" --config "$HOME/factory-control-config/dashboard.json" --port 8765
```

Open http://127.0.0.1:8765/ (use exactly this address), login with username factory and the random session password printed on the trusted terminal. Stop with Ctrl-C. Restart generates a new password. Refresh is manual. WSL2 Windows localhost forwarding is environment-dependent; verify separately. No ability to bind to LAN or other interfaces. Do not expose via Cloudflare Tunnel, port forward, reverse proxy, remote server or public Internet. HTTP is loopback only; Basic auth is not a replacement for TLS or multi-user identity. Protect terminal and browser sessions and separate the operator from AI workers/local untrusted users. The server does not authenticate an OS process; same-user/root access is outside this boundary.

## Sources

Edit the private configuration before launch; restart after editing. The exact example is [control-center.example.json](../../templates/factory/control-center.example.json). Remove unused entries. Each source has a stable neutral ASCII id, a recognized kind and an absolute canonical regular JSON file path. At most 40 entries. No scan, arbitrary file endpoint, browser-side path, URL, or raw log exposure. Each file and its parent must be owned by the controller, owner-only (e.g. 0600 file and 0700 parent), no symlink/hardlink. Files that do not satisfy this are unavailable, including not-yet-created receipts. Do not weaken permissions of another account or copy unreviewed secrets into the dashboard account. Separate principals may provide specifically approved sanitized state via a separately designed export; not implemented here.

| kind | source | projection |
|---|---|---|
| tasks | coordinator state.json | task id, recorded status, provider/Tier, design/review candidates |
| worker | explicit runs/<id>/report.json | run and task receipt status |
| nightly | explicit nightly/windows/YYYY-MM-DD.json | night and task receipt status |
| assets | assets/state.json | asset id/status, review candidates |
| release | release state.json | release id, phase/platform |
| deployment | deployment state.json | change id/phase |
| infrastructure | IaC state.json | change id/phase |
| operations | ops state.json | neutral check id, monitored state and active incident flag; stale or interrupted observation is unknown |

No prompt, lease, evidence, raw log, source path, environment, token, provider body, commit diff or external URL is projected. IDs come from trusted configuration/records and must not embed secrets. Source mtime is a record update, not a health check; worker receipts can be stale and independent reads are not a cross-module atomic snapshot. Dated nightly/worker files are explicitly selected, not auto-discovered. Module state schemas/signatures are not fully revalidated by this view; rely on the authoritative CLI for decisions. Failed reads show unavailable and unknown enums show unknown. Dashboard totals count task states separately from worker/nightly receipts; approval candidates are informational, not authorization or counts of distinct actual review jobs. Multiple ledgers may describe the same feature; choose sources accordingly. UptimeRobot stale logic mirrors Phase 10; actual provider status is only as recent as observed data.

## Module selection

The UI reads the built-in catalog and presets, lets the user choose optional modules, and calls the existing resolver for dependency closure; mandatory added modules appear in the plan. Download factory.yaml (strict JSON syntax). The config is not an installation, permission grant or a runtime activation. Review via CLI and install a new bundle side-by-side. Core always included. Existing profiles unchanged except full includes new modules. The control_center profile selects only core and the dashboard.

```bash
python3 -B scripts/factory_modules.py plan --config /absolute/reviewed/factory.yaml
python3 -B scripts/factory_modules.py install --config /absolute/reviewed/factory.yaml --bundle /absolute/new-private-bundle
```

No endpoint for arbitrary commands, file writes, approvals, provider calls, Git mutations, browser-supplied paths, timer enable, or production execution. Web actions are GET fixed assets/catalog/dashboard and same-origin POST module plan only. Session password, exact loopback Host, POST Origin check, no cross-origin permissions, no redirects, CSP, no cache, bounded reads and request bodies. Treat the process as trusted local single-operator UI, not an Internet-facing service. UI output uses text nodes, not raw HTML. Run existing workflow/approval commands in separate trusted terminals. Real operator authentication, multi-user RBAC, signed approvals, live worker discovery, cross-principal export and remote management remain future work.

## Verification

Run stdlib tests via python3 -B -m unittest discover -s tests -v. Tests start a real local HTTP server with fake private state, assert authentication/Host/Origin refusal, fixed routes, secret exclusion, source failures, module dependency planning and independent selective installation. No live external providers or Windows/WSL2/browser acceptance is implied.
