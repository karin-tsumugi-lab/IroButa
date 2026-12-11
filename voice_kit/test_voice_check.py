import io
import json
import math
from pathlib import Path
import struct
import tempfile
import unittest
import wave
from contextlib import redirect_stderr, redirect_stdout

import irobuta_voice_check as vcheck


def _write_pcm16_wav(path: Path, samples: list[float], sr: int = 48000, channels: int = 1) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(sr)
        if channels == 1:
            pcm = [max(-32768, min(32767, int(round(s * 32767.0)))) for s in samples]
        else:
            pcm = []
            for s in samples:
                v = max(-32768, min(32767, int(round(s * 32767.0))))
                for _ in range(channels):
                    pcm.append(v)
        w.writeframes(struct.pack(f"<{len(pcm)}h", *pcm))


def _write_float32_wav(path: Path, samples: list[float], sr: int = 48000) -> None:
    data_bytes = struct.pack(f"<{len(samples)}f", *samples)
    fmt_chunk = struct.pack("<4sIHHIIHH", b"fmt ", 16, 3, 1, sr, sr * 4, 4, 32)
    data_chunk = struct.pack("<4sI", b"data", len(data_bytes)) + data_bytes
    riff_size = 4 + len(fmt_chunk) + len(data_chunk)
    header = struct.pack("<4sI4s", b"RIFF", riff_size, b"WAVE")
    path.write_bytes(header + fmt_chunk + data_chunk)


def _synth_voice(
    sr: int = 48000,
    dur_s: float = 10.5,
    f0_base: float = 210.0,
    f0_mod: float = 35.0,
    sib_amp: float = 0.04,
    air_amp: float = 0.03,
) -> list[float]:
    n = int(sr * dur_s)
    out = [0.0] * n
    phase = 0.0
    two_pi = 2.0 * math.pi
    for i in range(n):
        t = i / sr
        f0 = f0_base + f0_mod * math.sin(two_pi * 0.7 * t)
        phase += two_pi * f0 / sr
        # Fundamental + low harmonics + controlled sibilance/air tones
        s = (
            0.35 * math.sin(phase)
            + 0.14 * math.sin(2.0 * phase)
            + 0.06 * math.sin(3.0 * phase)
            + sib_amp * math.sin(two_pi * 6200.0 * t)
            + air_amp * math.sin(two_pi * 10500.0 * t)
        )
        out[i] = max(-0.9, min(0.9, s))
    return out


class VoiceCheckTests(unittest.TestCase):
    def test_clean_wideband_voice_grades_a(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav_path = Path(tmp) / "good.wav"
            _write_pcm16_wav(wav_path, _synth_voice(f0_base=210.0, f0_mod=40.0, sib_amp=0.03, air_amp=0.025))
            res = vcheck.analyze_file(wav_path)
            self.assertEqual(res["diagnosis"]["bandwidth_class"], "14kHz")
            self.assertEqual(res["diagnosis"]["grade"], "A")
            self.assertGreaterEqual(res["diagnosis"]["score"], 85)
            # <forceful> must always be warned
            avoid_tags = [a["tag"] for a in res["diagnosis"]["avoid_tags"]]
            self.assertTrue(any("<forceful>" in t for t in avoid_tags))

    def test_high_sibilance_voice_warns_whisper(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav_path = Path(tmp) / "sibilant.wav"
            _write_pcm16_wav(wav_path, _synth_voice(f0_base=240.0, f0_mod=35.0, sib_amp=0.22, air_amp=0.03))
            res = vcheck.analyze_file(wav_path)
            self.assertGreater(res["metrics"]["bands"]["sib45"], -15.0)
            self.assertIn(res["diagnosis"]["grade"], ("B", "C"))
            self.assertIn("<whisper>", res["diagnosis"]["avoid_tags"][0]["tag"])

    def test_narrowband_4khz_voice_grades_c(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav_path = Path(tmp) / "narrow.wav"
            _write_pcm16_wav(wav_path, _synth_voice(sr=8000, dur_s=10.5, sib_amp=0.0, air_amp=0.0), sr=8000)
            res = vcheck.analyze_file(wav_path)
            self.assertEqual(res["diagnosis"]["bandwidth_class"], "4kHz")
            self.assertEqual(res["diagnosis"]["grade"], "C")

    def test_low_male_register_uses_sub_plus_low_body_and_supports_float32_wav(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav_path = Path(tmp) / "male_float32.wav"
            _write_float32_wav(wav_path, _synth_voice(f0_base=125.0, f0_mod=22.0, sib_amp=0.025, air_amp=0.025))
            res = vcheck.analyze_file(wav_path)
            self.assertEqual(res["diagnosis"]["bandwidth_class"], "14kHz")
            self.assertIn("低〜中低音", res["diagnosis"]["voice_register"])
            self.assertEqual(res["diagnosis"]["grade"], "A")
            self.assertTrue(any("60–180 Hz" in h for h in res["diagnosis"]["settings_hints"]))

    def test_cli_directory_ranking_json_and_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write_pcm16_wav(root / "a_good.wav", _synth_voice(sib_amp=0.03, air_amp=0.025), channels=2)
            _write_pcm16_wav(root / "b_sib.wav", _synth_voice(sib_amp=0.25, air_amp=0.025), channels=1)

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = vcheck.main([str(root)])
            self.assertEqual(rc, 0)
            out = buf.getvalue()
            self.assertIn("複数候補 比較ランキング", out)
            self.assertIn("a_good.wav", out)
            self.assertIn("b_sib.wav", out)

            jbuf = io.StringIO()
            with redirect_stdout(jbuf):
                rc_json = vcheck.main([str(root), "--json"])
            self.assertEqual(rc_json, 0)
            payload = json.loads(jbuf.getvalue())
            self.assertEqual(len(payload), 2)
            self.assertGreater(payload[0]["diagnosis"]["score"], payload[1]["diagnosis"]["score"])

            err = io.StringIO()
            with redirect_stderr(err):
                rc_bad = vcheck.main([str(root / "nonexistent.wav")])
            self.assertEqual(rc_bad, 1)
            self.assertIn("ERROR:", err.getvalue())


if __name__ == "__main__":
    unittest.main()
