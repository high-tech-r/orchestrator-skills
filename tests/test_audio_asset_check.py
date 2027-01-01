"""Synthetic non-musical PCM fixtures; no generated music or paid calls."""
from pathlib import Path
import struct
import sys
import tempfile
import unittest
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import audio_asset_check as audio


class AudioCheckTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "test.wav"

    def fixture(self, sample=1000, channels=2, rate=8000):
        with wave.open(str(self.path), "wb") as writer:
            writer.setnchannels(channels)
            writer.setsampwidth(2)
            writer.setframerate(rate)
            writer.writeframes(struct.pack("<h", sample) * rate * channels)

    def check(self, **overrides):
        args = dict(seconds_min=0.9, seconds_max=1.1, channels=2, sample_rate=8000,
                    min_rms_dbfs=-40, max_peak_dbfs=-1)
        args.update(overrides)
        return audio.check(self.path, **args)

    def test_valid_pcm_requires_listening(self):
        self.fixture()
        out = self.check()
        self.assertEqual(out["status"], "checked")
        self.assertEqual(out["metrics"]["duration_seconds"], 1)
        self.assertEqual(out["metrics"]["channels"], 2)
        self.assertEqual(out["metrics"]["sample_rate"], 8000)
        self.assertTrue(out["listening_review_required"])
        self.assertEqual(len(out["sha256"]), 64)

    def test_silence_fails(self):
        self.fixture(0)
        self.assertIn("silent_or_below_rms_threshold", self.check()["failures"])

    def test_clipping_fails(self):
        self.fixture(32767)
        self.assertIn("peak_or_clipping", self.check()["failures"])

    def test_wrong_channels_and_rate(self):
        self.fixture(channels=1, rate=16000)
        out = self.check()
        self.assertEqual(out["failures"], ["channel_count_mismatch", "sample_rate_mismatch"])

    def test_duration_mismatch(self):
        self.fixture()
        self.assertIn("duration_out_of_range", self.check(seconds_min=2, seconds_max=3)["failures"])

    def test_invalid_or_truncated_file(self):
        self.fixture()
        self.path.write_bytes(self.path.read_bytes()[:-2])
        with self.assertRaises(ValueError):
            self.check()

    def test_bad_spec(self):
        self.fixture()
        with self.assertRaises(ValueError):
            self.check(seconds_max=float("nan"))

if __name__ == "__main__":
    unittest.main()
