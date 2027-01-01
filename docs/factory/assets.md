# Phase 6 — Subscription multimedia asset pipeline (experimental)

The factory now handles **images, original instrumental BGM, sound effects,
ambience and synthetic narration** as explicit asset features. It reuses the
existing asset-generate/audio-generate Skills, mechanical PCM WAV check,
worktree coordinator and Gate/Tier workflow. No generation API, paid fallback,
provider substitution, automatic purchases, network requests or automatic
approval. No asset generated merely by registering a job.

## Actual generation capability

As checked 2026-12-29, official [image generation documentation](https://learn.chatgpt.com/docs/image-generation)
describes built-in imagegen in Codex CLI/desktop/IDE and included Codex usage
limits. It does not establish verified headless file acquisition in this
factory. Official [Sound help](https://help.openai.com/en/articles/20001764-generating-sound-in-chatgpt-and-codex)
documents original instrumental music, effects, ambience, synthetic speech and
stereo in paid ChatGPT web/desktop, subject to usage limits; no Sound API.
No verified headless Sound export route is assumed. **Generation and download
remain operator-mediated** for both media types. The adapter is deliberately
offline and only ingests real files returned through approved built-in
subscription workflows. Account/surface provenance is an operator attestation,
not automatic billing verification. Disable paid extra usage. If UI does not
return a downloadable file, mark deferred; don't substitute placeholder
media, programmatic music or an external model. No actual asset generation
was requested/performed for this framework change.

## Pipeline

1. First reuse existing authorized assets where possible. Only request missing
   original content. Keep project art direction, existing conversion pipeline
   and provenance documents authoritative.
2. Operator approves exact feature/base/target, prompt, spec, references and
   rights notes. Asset feature is separate from code feature. The scheduler
   records dependencies; pending assets do not stop independent code tasks.
3. Request a prompt packet. Send it to ChatGPT's built-in generation manually;
   for image use interactive Codex with explicit imagegen or ChatGPT UI.
   Only explicitly approved image references may be attached. Sound uses
   text-only input; original music, effects, ambience or synthetic narration;
   no protected music reconstruction, artist imitation, singing or voice
   cloning. Do not reconstruct protected game artwork. No automatic attachment.
4. Download actual file into private staging; optionally convert through an
   approved project tool (e.g. PCM WAV or non-interlaced PNG). Record original
   SHA and conversion note. Store candidate with generated file SHA, source
   session reference and subscription attestation; do not send local path to
   unrelated services. Mechanical check fails rather than claiming unknown
   formats valid. At most three candidate imports per asset; the software
   cannot enforce the number of generations in ChatGPT UI.
5. Human visually inspects/listens, checks copyright and consistency, then
   approves the **exact file SHA** with review evidence. Reject if wrong; a new
   request is explicit, never automatic.
6. Publish only when all assets in feature are approved. Trusted coordinator
   claims asset's feature worktree, copies validated new files to exact paths,
   stages and checks real Git blob SHA against approved bytes, commits and
   submits for Gate 2/Tier review. Refuse existing targets, ignored files, Git
   clean/LFS filters that change bytes, scope drift, or changed candidate.
   No auto merge/push, no shared backlog mutation. If error after claim,
   keep workspace and lease/checkpoint evidence for manual reconciliation.
7. Once independently accepted, dependent code task still needs the accepted
   asset commit in its base history and an explicit repin/Gate 1 confirmation.
   The nightly report includes asset status without raw prompts, reference paths,
   source session IDs or logs. Unrelated work continues.

## Scheduler manifest

Set kind to asset and provider to chatgpt for this feature, never include it in
a code launch plan. Existing tasks without kind remain implementation. For
example, add these task entries to a new approved scheduler manifest (replace
bases, paths and evidence with actual values):
```json
{
  "max_parallel": 2,
  "tasks": [
    {"id": "F-201", "kind": "asset", "base": "<full SHA>", "tier": "B",
     "provider": "chatgpt", "depends_on": [], "paths": ["assets/new"],
     "resources": [], "gate1_evidence": "Reviewed asset design"},
    {"id": "F-202", "base": "<full SHA>", "tier": "B", "provider": "codex",
     "depends_on": ["F-201"], "paths": ["src/game"],
     "resources": [], "gate1_evidence": "Reviewed implementation design"}
  ]
}
```
Normal scheduler claim/launcher never claims asset tasks. Only the dedicated
publisher claims them; Tier S design approval and S/A acceptance remain
mandatory. Existing review queue continues to defer image/audio generation
jobs rather than pretending they ran. If an asset manifest needs a different
base/scope after initialization, obtain new approval and use a new factory
batch; no automatic repin/retry of asset publisher failures.

## Asset manifest

Keep in a private path; example [template](../../templates/factory/assets.example.json).
Each item includes ID, feature, kind, exact new path, original prompt,
rights notes, approved references and spec. Image references (0–5) use
absolute canonical local path and SHA256, checked before emitting prompt
packet; no audio reference input. Assets must be approved together by feature.

```bash
python3 scripts/factory_assets.py --root "$ROOT" init --manifest /absolute/approved-assets.json
python3 scripts/factory_assets.py --root "$ROOT" request --asset A-001
# Send prompt + approved reference images in subscription UI; download actual result.
python3 scripts/factory_assets.py --root "$ROOT" ingest --asset A-001 \
  --input /absolute/downloaded.png --surface chatgpt_web \
  --session-ref "private source identifier" --subscription-only-confirmed
# If download unavailable, instead:
python3 scripts/factory_assets.py --root "$ROOT" defer --asset A-001 --reason "Usage cap or file unavailable"
# Inspect actual candidate, review provenance and mechanical metrics:
python3 scripts/factory_assets.py --root "$ROOT" approve --asset A-001 \
  --sha256 "$CHECKED_SHA" --evidence "Visual quality, specifications and rights independently reviewed"
# Or reject with same SHA/evidence, then explicitly request another candidate.
python3 scripts/factory_assets.py --root "$ROOT" report
python3 scripts/factory_assets.py --root "$ROOT" publish --feature F-201 --max-pending-reviews 3
python3 scripts/factory_scheduler.py --root "$ROOT" report
```

For WAV use actual downloadable or locally converted PCM WAV, surface
chatgpt_web/chatgpt_desktop. If converted, supply both --original and --conversion
(note explaining conversion) on ingest. Codex interactive is supported for
images only until Sound CLI behavior is verified. Actual audio generation and
format conversion are outside this offline script; no alternate model/provider.
Source session ref and rights notes are private. The repository receives only
approved media plus normal commit; keep project-specific provenance docs
updated through the existing approved workflow, not automatic global edits.

The private candidate store is ROOT/assets/candidates/A-xxx/N/asset.png or
asset.wav, and ROOT/assets/state.json holds checks and review records.
No raw data or credentials are sent by the wrapper. Do not edit receipts or
give workers access to the asset store. Failed imports preserved; crash during
ingest leaves an explicit ingesting state, not reuse: the operator runs
`abandon --asset A-xxx --evidence "..."`, which rejects that candidate and allows a
new request.
Candidate attempts are bounded; private store is not disk-quota enforced.

## Mechanical quality gates

- PNG: 64 MiB file, 4096×4096 max, static non-interlaced 8-bit RGB/RGBA;
  actual decoded dimensions, valid signature/chunks/CRC/zlib/pixel length,
  valid filters, visible pixels, actual alpha where requested. Palette,
  APNG, color-key transparency, interlaced, JPEG/WebP and other formats
  explicitly unsupported; use approved conversion and recheck. Not a full
  visual/semantic validator. Alpha required means at least one partially or
  fully transparent pixel and at least one visible pixel.
- PCM WAV: reuse [audio gate](audio.md), 128 MiB / 600 s max, sample rate,
  channels, duration, clipping/peak, RMS. Not true peak/LUFS, loop seam,
  speech correctness, composition or audio quality certification.
- User review: verify actual look/content, sound/voice/narration/loop, style,
  rights, and original provenance; publish only exact approved SHA.
- Existing Gate 2 and project tests still required. This is not a music
  generator, legal rights verifier or substitute for human review.

Tested with real temporary Git repositories and synthetic non-musical PNG/WAV
fixtures, no subscription calls or new project assets. User WSL2/Docker
acceptance, actual UI download formats, headless generation and integration
into a real project remain unverified. Future automatic adapters must use a
verified subscription-native interface, same spec/receipt gate and no API
fallback. Do not scrape private endpoints or bypass account limits.
