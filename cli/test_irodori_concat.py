import contextlib
import io
from pathlib import Path
import shutil
import tempfile
import unittest
import wave

from irobuta_cli.core import SCHEMA_VERSION, atomic_json
from irobuta_cli.jobs import inside
from irobuta_cli.worker import execute
from irobuta_generate import load_inputs
from irodori_concat import main as concat_main


def write_dummy_wav(path: Path, frames: int = 4800, rate: int = 48000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        wf.writeframes(b"\x08\x00" * frames)


class ChapterConcatV5Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.scenario = self.root / "scenario.json"
        self.settings = self.root / "settings.json"
        self.out = self.root / "joined.wav"

        atomic_json(
            self.scenario,
            {
                "schema": SCHEMA_VERSION,
                "speakers": {
                    "n": {
                        "name": "地の文",
                        "kind": "narrator",
                        "voice_caption": "落ち着いた女性の声。",
                    }
                },
                "segments": [
                    {"id": "start", "segment_type": "separator", "pause_after_ms": 20},
                    {"id": "a", "speaker_id": "n", "text": "第一章の最初の発話です。"},
                    {"id": "b", "speaker_id": "n", "text": "第一章の次の発話です。"},
                    {"id": "boundary", "segment_type": "separator", "pause_after_ms": 100},
                    {"id": "c", "speaker_id": "n", "text": "第二章の発話です。"},
                    {"id": "end", "segment_type": "separator", "pause_after_ms": 30},
                ],
            },
        )
        atomic_json(self.settings, {"pause": 0.05})

    def generate_chapter(self, name: str, ids: str) -> Path:
        chapter = self.root / name
        doc, voices, requests = load_inputs(self.scenario, self.settings, selected=ids)
        job_dir = chapter / "job"
        manifest = execute(
            doc,
            voices,
            job_dir,
            lambda _req, dst: write_dummy_wav(dst, frames=4800),
            engine={"mock": True},
        )
        shutil.copyfile(inside(job_dir, manifest["combined"]["file"]), chapter / "result.wav")
        atomic_json(
            chapter / "plan.json",
            {
                "requests": requests,
                "execution": doc["execution"],
                "diagnostics": doc["diagnostics"],
                "settings": doc["effective_settings"],
            },
        )
        atomic_json(
            chapter / "pipeline.json",
            {"status": "complete", "execution": doc["execution"]},
        )
        return chapter

    def test_joins_v5_chapters_with_boundary_pauses(self):
        ch1 = self.generate_chapter("ch1", "a,b")
        ch2 = self.generate_chapter("ch2", "c")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = concat_main([
                "--scenario",
                str(self.scenario),
                "--out",
                str(self.out),
                str(ch1),
                str(ch2),
            ])
        self.assertEqual(rc, 0)
        self.assertIn("CONCAT_READY", buf.getvalue())
        with wave.open(str(self.out), "rb") as wf:
            # ch1: leading 20ms (960) + a (4800) + gap 50ms (2400) + b (4800) = 12960
            # inter-chapter boundary: 100ms (4800)
            # ch2: c (4800) + trailing 30ms (1440) = 6240
            # Total = 12960 + 4800 + 6240 = 24000 frames
            self.assertEqual(wf.getnframes(), 24000)

    def test_rejects_missing_or_reordered_chapters(self):
        ch1 = self.generate_chapter("ch1", "a")
        ch2 = self.generate_chapter("ch2", "c")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = concat_main([
                "--scenario",
                str(self.scenario),
                "--out",
                str(self.out),
                str(ch1),
                str(ch2),
            ])
        self.assertEqual(rc, 1)
        self.assertIn("ERROR:", err.getvalue())

    def test_rejects_non_v5_schema_and_stale_chapter_project(self):
        ch1 = self.generate_chapter("ch1", "a,b")
        ch2 = self.generate_chapter("ch2", "c")
        # Stale project.json in ch1 whose segment `a` text no longer matches `--scenario`
        atomic_json(
            ch1 / "project.json",
            {
                "scenario": {
                    "schema": SCHEMA_VERSION,
                    "segments": [
                        {"id": "a", "segment_type": "speech", "speaker_id": "n", "text": "書き換え前の古い本文"},
                        {"id": "b", "segment_type": "speech", "speaker_id": "n", "text": "第一章の次の発話です。"},
                    ],
                }
            },
        )
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = concat_main(["--scenario", str(self.scenario), "--out", str(self.out), str(ch1), str(ch2)])
        self.assertEqual(rc, 1)
        self.assertIn("一致しません", err.getvalue())

        bad_scen = self.root / "bad_scen.json"
        atomic_json(bad_scen, {"schema_version": 1, "segments": []})
        err2 = io.StringIO()
        with contextlib.redirect_stderr(err2):
            rc2 = concat_main(["--scenario", str(bad_scen), "--out", str(self.out), str(ch1), str(ch2)])
        self.assertEqual(rc2, 1)
        self.assertIn(SCHEMA_VERSION, err2.getvalue())


if __name__ == "__main__":
    unittest.main()
