# Phase 7 — Release Manager (opt-in, experimental)

## Scope and safety boundary

Separate operator-owned release ledger, not a coding worker or extension to its permissions. Consume a **merged, independently reviewed release candidate** (exact Git commit) after existing requirements/Gate 1/Gate 2, required human reviews, security CI and regression checks. Do not treat `submitted`, `accepted`, a model report, or a successful build as release approval. No automatic push, tag creation, deployment, Cloudflare, 3D or paid AI fallback. No project pipeline, permission settings, CI, app store or user account settings are changed by installing this feature.

The first adapter starts, checks and requests cancellation of **Codemagic REST API v3** builds (iOS TestFlight and Android Play internal testing). Android can use Codemagic independently of the existing local APK workflow. Native Android/Gradle/Play adapters are future extension points; not implemented. The production path deliberately uses a separate operator approval and **manual promotion of the same tested build** in App Store Connect / Play Console; it does not rebuild or upload a new binary or call production APIs. A release receipt records what the operator actually observes, not an automatic store check. Store review, first-time setup and public availability are outside this adapter.

One private Linux/WSL2 release ledger per repository/platform/Codemagic app (no duplicate roots, no shared worker identity; restrict OS access). Version/build ID and tag reservation are durable within that ledger; the operator must reconcile actual store and Codemagic history before reserving a new number, including previous manual builds. A positive integer build number increases globally per ledger (stricter than iOS permits); marketing versions use x.y.z. No automatic version bump in the app or Git tag creation. Review the version, release notes (including localized copy) and workflow at the exact commit. Workflow SHA256 is pinned; release notes are ledger-only, not automatically published. Only one approved/unresolved release at a time per ledger. No transparent retry after any uncertain POST; a failed build might already have uploaded an artifact.

## Configure dedicated Codemagic workflows (operator)

Use actual existing signing/integration settings, scoped credentials and verified SDK/build commands for that project. Create **separate internal-only** YAML workflows in its reviewed `codemagic.yaml`, IDs exactly `factory-ios-testflight` and `factory-android-internal`. No automatic triggers. Do not expose the release auth, store signing keys, service account, CI control, or release state to workers; configure secrets on the release runner/Codemagic only. The Codemagic key is a CI service credential, not an AI API key. Disable paid overage for AI as before; Codemagic build minutes may cost money. Before approval check available minutes, team billing, machine type, timeout and permissions; set maximum build duration and spending controls in Codemagic. Neither the ledger nor a ChatGPT subscription covers those charges. Never use a webhook/worker to manufacture approval.

Copy the reviewed `templates/factory/release-guard.sh` into the project as a tracked trusted script. Build only from a protected immutable tag (GitHub ruleset restricting creation/update/delete to trusted operators; verify remote restriction yourself). API-started Codemagic builds ignore normal branch/trigger filters; therefore require protected tags, review the exact workflow, and run the guard FIRST. Never enable production publishing in these workflows. The following are partial configuration snippets to integrate into the actual working YAML; **not** complete drop-in workflows:

```yaml
workflows:
  factory-ios-testflight:
    name: Factory iOS internal testing
    max_build_duration: 30
    # Existing trusted environment/signing, SDK and test/build scripts required.
    scripts:
      - name: Verify release pin
        script: bash scripts/release-guard.sh ios
      # Run actual tests, build signed IPA using FACTORY_VERSION and FACTORY_BUILD_NUMBER,
      # verify binary version/package/signing, capture evidence; failures must stop publishing.
    # Configure artifacts for exact signed IPA.
    publishing:
      app_store_connect:
        auth: integration
        submit_to_testflight: true
        beta_groups:
          - YOUR_INTERNAL_TEST_GROUP
        submit_to_app_store: false
  factory-android-internal:
    name: Factory Android internal testing
    max_build_duration: 30
    scripts:
      - name: Verify release pin
        script: bash scripts/release-guard.sh android
      # Run actual tests, build signed AAB using FACTORY_VERSION and FACTORY_BUILD_NUMBER,
      # verify actual manifest version/package/signing, capture evidence; failures stop publishing.
    # Configure artifacts for exact signed AAB.
    publishing:
      google_play:
        credentials: $GOOGLE_PLAY_SERVICE_ACCOUNT_CREDENTIALS
        track: internal
```

Do not add release promotion, production credentials, App Store submission or `GOOGLE_PLAY_TRACK=production` to the internal workflow. Existing app signing and package IDs, iOS build configuration, release notes, version options, Android applicationId and SDK must be confirmed per project. For Flutter, adapt existing `flutter build ipa` / `flutter build appbundle` commands with `--build-name "$FACTORY_VERSION" --build-number "$FACTORY_BUILD_NUMBER"`; verify actual signed artifact metadata independently. Merely running the input guard does not verify a signed artifact. The first Google Play upload may require manual setup. Keep release secrets out of build logs/artifacts and use least privilege (where store roles cannot enforce track separation, use dedicated restricted accounts, reviewed workflows and protected tags).

## Prepare and dispatch one approved release

From trusted framework checkout, choose a new absolute root outside any repository, worker mount, Git metadata and existing factory state. Prepare private plan from `templates/factory/release-plan.example.json`. Android sets `platform=android` and `workflow_id=factory-android-internal`. Calculate the workflow hash with `git show "$SHA:codemagic.yaml" | sha256sum` (use a valid full SHA and check the Git command actually succeeded; `set -o pipefail`). The release tag is `factory-release/...` and must already exist locally and on approved GitHub origin, pointing at the approved commit. The manager only reads Git; it verifies clean checkout, origin, local and remote peeled tag SHA, and workflow digest before API calls. This does not prove remote tag protection or Codemagic repository association—operator must verify both. API/build-time pin guard is defense in depth, not a substitute for protection of workflow itself.

```bash
R="$HOME/private-release-yumewan-ios"   # distinct for each app/platform
P="$HOME/projects/yumewan"              # trusted clean release checkout
python3 scripts/factory_release.py --root "$R" init --plan /absolute/reviewed-plan.json
# Later releases in the SAME ledger: prepare --plan /absolute/next-reviewed-plan.json
python3 scripts/factory_release.py --root "$R" report
# Operator confirms Gate 2, required reviews, CI, actual store history/version,
# tag protection, exact reviewed test-only workflow, signing and budget:
python3 scripts/factory_release.py --root "$R" approve-test --id RELEASE_ID \
  --evidence 'reference to actual reviewed release acceptance receipt' --human-confirmation
```

Approval applies to the frozen plan and expires in 24 hours. The evidence argument is an operator attestation, not machine-verified proof; use nonsecret receipt references. No network calls by init/prepare/approval. For dispatch, inject `CODEMAGIC_API_TOKEN` only in the isolated release-runner environment (not command line, plan, logs or model worker). API requests use fixed HTTPS host, reject redirects, bounded responses and timeouts; no provider-overrides or configurable URLs. With private-repo SSH/HTTPS access on the host, not in workers:

```bash
python3 scripts/factory_release.py --root "$R" start --id RELEASE_ID --repo "$P"
python3 scripts/factory_release.py --root "$R" poll --id RELEASE_ID
python3 scripts/factory_release.py --root "$R" report
# While running, request cancel then poll to verify actual state:
python3 scripts/factory_release.py --root "$R" cancel --id RELEASE_ID
```

One durable dispatch intent precedes POST; `starting`/`start_uncertain` after interruption or error never retries. `reconcile --id ... --build-id ... --evidence ... --human-confirmation` is for operator matching Codemagic app, workflow, exact tag/commit, build number and release ID against the provider; use `reconcile-no-build` only after positively establishing no build and no store side effects. If a recorded build ID turns out to be wrong or deleted, `reconcile` also corrects it while `running`/`cancel_requested`, and `withdraw` ends the record after you confirmed that no build is active. `reconcile-no-build` withdraws the reservation; allocate a new larger build number if needed. A cancel request is not proof of cancellation or reversal of an upload. `poll` reads the exact ID and known provider status. `finished` maps to `build_finished` ONLY, including if cancellation was too late. Failed/canceled/skipped/timeout map to `build_failed`; inspect actual store state before authorizing any follow-up. Unknown status or transient errors fail visibly, do not release the reservation. Do not delete or recreate ledger to retry. Back up the private ledger and reconcile after crashes.

## Exact-build production handoff

In the store console and Codemagic, verify actual package/bundle ID, marketing version, build number, source tag/commit, artifact/signature, internal distribution, physical device QA and release notes. Use the tested build itself. No direct transition from build finish to production. Human checks are explicitly recorded:

```bash
python3 scripts/factory_release.py --root "$R" confirm-test --id RELEASE_ID \
  --evidence 'internal distribution receipt + exact-build device QA evidence' --human-confirmation
python3 scripts/factory_release.py --root "$R" approve-production --id RELEASE_ID \
  --evidence 'human approval of exact internal build + release notes + rollout plan' --human-confirmation
# Operator promotes the SAME build in App Store Connect / Google Play Console.
# Only after actual observation:
python3 scripts/factory_release.py --root "$R" record-store --id RELEASE_ID \
  --status store_submitted --evidence 'store review/submission receipt reference' --human-confirmation
python3 scripts/factory_release.py --root "$R" record-store --id RELEASE_ID \
  --status released --evidence 'observed public release receipt reference' --human-confirmation
```

Production approval is a handoff, not a publishing API or proof of store acceptance. `withdraw` records operator abandonment without reversing store changes; if already submitted, first verify cancellation/withdrawal in store. For a bad public release, use the store's halt/staged rollout controls where supported and prepare a corrective higher-version build; mobile clients already updated cannot necessarily be rolled back. Never automatically roll back DB or downgrade build code.

## Nightly and existing skills

Existing requirements/design/test/consistency/review skills remain authoritative. Nightly workers cannot create release authorization. Once actual WSL/Docker/CLI and Codemagic acceptance is complete, a trusted release operator may separately schedule a **specific, pre-approved** `start` followed by periodic `poll`; the 24-hour approval, single writer, one dispatch and no duplicate enforce the bounds. No timer or CI is installed by this phase; no automatic merge or automatic release based on morning reports. Human production promotion remains mandatory. Review release `report` alongside the existing morning report. Existing Yumewan trial pins the previous framework commit, so do not silently update it; review and repin separately when ready. This phase also applies to PrintBuddy and ChampGrow after app-specific verification.

## Acceptance and limitations

Unit tests mock provider network and test the ledger, exact workflow ID/payload, source pin, approval expiry, duplicate/version protection, durable uncertain intent, cancel, independent test verification and production handoff. Real Codemagic API credentials/status, signing, upload, exact artifacts, TestFlight and Google Play behavior, actual costs, protected tag settings, WSL and nightly execution are unverified. Before use, run one disposable test app per platform, validate successful/failed/ambiguous build and cancellation, confirm no production side effects, then test with one reviewed real internal release. No live calls have been performed by implementation.

Official references: [Builds API](https://docs.codemagic.io/rest-api/builds/), [Jenkins API integration / v3 payload](https://docs.codemagic.io/integrations/jenkins-integration/), [build statuses](https://docs.codemagic.io/yaml-running-builds/build-statuses/), [first release pipeline](https://docs.codemagic.io/yaml-quick-start/first-signed-build/), [Google Play publishing](https://docs.codemagic.io/yaml-publishing/google-play/).
