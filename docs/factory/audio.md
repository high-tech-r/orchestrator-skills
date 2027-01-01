# Audio assets (original BGM, SE, ambience and narration)

Official OpenAI [Help](https://help.openai.com/ja-jp/articles/20001764-generating-sound-in-chatgpt-and-codex) and [release notes](https://help.openai.com/en/articles/6825453-chatgpt-release-notes) confirm paid ChatGPT web/desktop sound generation for creative projects, instrumental music, sound effects, ambience and synthetic speech in high-fidelity stereo as of 2026-12-29. It is subject to usage limits and is not available through the API. On 2027-01-02 a non-interactive Codex CLI run on WSL2 called the built-in Sound tool and its WAV file was fetched and passed this check. Availability depends on the plan.

## Pipeline

Approved asset requirement -> reuse existing asset or prepare an original prompt -> an approved generator (Codex Sound, or another tool) -> file acquisition -> mechanical WAV check -> listening review -> project's existing asset transformation and integration tests -> gate evidence. The [asset workflow](assets.md) can run these steps with one command. The review batch continues to defer audio_generation. There is no fallback to another provider and no automatic purchase. Simple sound effects written as a program are normal code work, not generated assets.

Audio specification should include purpose, category (bgm / sfx / ambience / narration), timing and duration range, channel count, expected sample rate, peak and RMS acceptance thresholds selected for the purpose, output format, loop behavior, character/voice requirements, and reference/rights notes. Sound supports original instrumental music and synthetic speech for projects; do not reconstruct protected music, request singer imitation, voice cloning or copyrighted melodies. Reuse user-provided existing tracks only with the appropriate rights. For consistent voice or music, record original generation prompt and source; do not promise audio-input conditioning.

## Mechanical PCM WAV check

Python standard library, no external dependencies. Example thresholds below are illustrative, not universal mixing standards (adjust for the asset):

```bash
python3 scripts/audio_asset_check.py --input /absolute/approved-effect.wav \
  --seconds-min 0.2 --seconds-max 2.0 --channels 2 --sample-rate 48000 \
  --min-rms-dbfs -50 --max-peak-dbfs -1
```

A validated file reports measured duration, channels, sample rate, sample width, peak and RMS dBFS, clipped sample count, SHA-256 and failures. Exit 0/checked is the **mechanical** gate only; listening_review_required is always true. Exit 1 means invalid, unsupported or failed. Bound: 128 MiB, PCM WAV 8/16/24/32 bit, mono/stereo, 8–192 kHz, 600s max; unsupported formats (including float WAV) fail explicitly rather than being claimed verified. Convert via the project's existing approved conversion workflow when appropriate. Full-scale sample count is a simple clipping indicator, not true-peak/LUFS measurement or mastering. Loop transition quality, content, subjective mix, correct narration and provenance remain independent human/AI checks. Verify the approved SHA at integration. Synthetic non-musical fixture tests cover silence, clipping, truncation, wrong format properties, duration and valid PCM.

In an existing project, keep its audio folder, audio scripts/tests and asset provenance document; do not overwrite an approved BGM or SE as part of a speculative generation. The generic framework does not depend on Flutter, Flame or a particular game.
