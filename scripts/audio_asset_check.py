"""Mechanical quality gate for supplied PCM WAV files, not an audio generator.

No network, no API billing, no third-party libraries. Source provenance, listening
quality, loop seams and correctness of the narration require manual/AI review.
"""
from __future__ import annotations

import argparse
from array import array
import hashlib
import json
import math
from pathlib import Path
import sys
import wave

MAX_BYTES = 128 * 1024 * 1024


def dbfs(value: float) -> float | None:
    return round(20 * math.log10(value), 3) if value > 0 else None


def samples(data: bytes, width: int):
    if width == 1:
        return (v - 128 for v in data)
    if width in (2, 4):
        values = array("h" if width == 2 else "i")
        if values.itemsize != width:
            raise ValueError("unsupported platform sample width")
        values.frombytes(data)
        if sys.byteorder != "little":
            values.byteswap()
        return values
    if width == 3:
        return (int.from_bytes(data[i:i+3], "little", signed=True)
                for i in range(0, len(data), 3))
    raise ValueError("unsupported PCM sample width")


def check(path: Path, *, seconds_min: float, seconds_max: float, channels: int,
          sample_rate: int, min_rms_dbfs: float, max_peak_dbfs: float) -> dict:
    if (not all(math.isfinite(x) for x in (seconds_min, seconds_max, min_rms_dbfs, max_peak_dbfs))
            or not 0 < seconds_min <= seconds_max <= 600
            or channels not in (1, 2) or not 8000 <= sample_rate <= 192000
            or not -120 <= min_rms_dbfs <= max_peak_dbfs <= 0):
        raise ValueError("invalid audio acceptance specification")
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
        raise ValueError("expected bounded regular WAV file")
    with path.open("rb") as source:
        digest = hashlib.sha256()
        size = 0
        while chunk := source.read(65536):
            size += len(chunk)
            if size > MAX_BYTES:
                raise ValueError("audio file exceeds size limit")
            digest.update(chunk)
        source.seek(0)
        with wave.open(source, "rb") as reader:
            actual_channels = reader.getnchannels()
            rate = reader.getframerate()
            width = reader.getsampwidth()
            frames = reader.getnframes()
            if (actual_channels not in (1, 2) or width not in (1, 2, 3, 4)
                    or not 8000 <= rate <= 192000 or frames <= 0
                    or frames * actual_channels * width > MAX_BYTES
                    or frames / rate > 600 or reader.getcomptype() != "NONE"):
                raise ValueError("unsupported or oversized PCM WAV")
            duration = frames / rate
            full = 1 << (width * 8 - 1)
            peak, power, count, clipped = 0, 0, 0, 0
            remaining = frames
            while remaining:
                requested = min(4096, remaining)
                chunk = reader.readframes(requested)
                if len(chunk) != requested * width * actual_channels:
                    raise ValueError("truncated WAV data")
                for sample in samples(chunk, width):
                    peak = max(peak, abs(sample))
                    power += sample * sample
                    count += 1
                    if sample in (-full, full - 1):
                        clipped += 1
                remaining -= requested
    peak_value = peak / full
    rms_value = math.sqrt(power / count) / full
    peak_db = dbfs(peak_value)
    rms = dbfs(rms_value)
    failures = []
    if not seconds_min <= duration <= seconds_max:
        failures.append("duration_out_of_range")
    if actual_channels != channels:
        failures.append("channel_count_mismatch")
    if rate != sample_rate:
        failures.append("sample_rate_mismatch")
    if clipped or peak_value > 10 ** (max_peak_dbfs / 20):
        failures.append("peak_or_clipping")
    if rms_value < 10 ** (min_rms_dbfs / 20):
        failures.append("silent_or_below_rms_threshold")
    return {"status": "failed" if failures else "checked", "sha256": digest.hexdigest(),
            "metrics": {"duration_seconds": round(duration, 6), "channels": actual_channels,
                        "sample_rate": rate, "sample_width_bytes": width, "peak_dbfs": peak_db,
                        "rms_dbfs": rms, "clipped_samples": clipped},
            "failures": failures, "listening_review_required": True}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--seconds-min", required=True, type=float)
    parser.add_argument("--seconds-max", required=True, type=float)
    parser.add_argument("--channels", required=True, type=int)
    parser.add_argument("--sample-rate", required=True, type=int)
    parser.add_argument("--min-rms-dbfs", required=True, type=float)
    parser.add_argument("--max-peak-dbfs", required=True, type=float)
    args = parser.parse_args()
    try:
        result = check(args.input, seconds_min=args.seconds_min, seconds_max=args.seconds_max,
                       channels=args.channels, sample_rate=args.sample_rate,
                       min_rms_dbfs=args.min_rms_dbfs, max_peak_dbfs=args.max_peak_dbfs)
    except (OSError, EOFError, ValueError, wave.Error):
        result = {"status": "failed", "sha256": None, "metrics": None,
                  "failures": ["invalid_or_unsupported_wav"], "listening_review_required": True}
    print(json.dumps(result))
    return 0 if result["status"] == "checked" else 1


if __name__ == "__main__":
    sys.exit(main())
