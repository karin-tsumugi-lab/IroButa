import copy
import io
import json
from pathlib import Path
import tempfile
import unittest
import wave

from irobuta_cli.core import SCHEMA_VERSION, atomic_json
from irobuta_cli.planner import PlanError, build_plan
from irobuta_cli.ruby_bridge import apply_ruby_to_scenario
from irobuta_cli.worker import execute, execute_preflight
from irobuta_generate import load_inputs, main as cli_main, verify_authored_recovery, write_segment_archive


def write_dummy_wav(path: Path, seconds: float = 0.25, rate: int = 48000) -> None:
    frames = max(1, int(rate * seconds))
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        wf.writeframes(b"\x10\x00" * frames)


def sample_v5_scenario() -> dict:
    return {
        "schema": SCHEMA_VERSION,
        "source": "朝の日差しが差し込む。\nおはようございます。あと五分だけ、なんておっしゃってもダメですわ。\nええ、起きますとも。",
        "speakers": {
            "narrator": {
                "name": "地の文",
                "kind": "narrator",
                "voice_caption": "落ち着いた明瞭な声の成人女性。やや低めで聞き取りやすい。",
                "default_style": "穏やかで一定のテンポを保った丁寧な朗読調。",
            },
            "alice": {
                "name": "アリス",
                "kind": "character",
                "bio": "冷静で少し皮肉屋な専属メイド",
                "voice_caption": "透明感のある落ち着いた若い女性の声。",
                "default_style": "端正で礼儀正しい話し方。",
            },
        },
        "segments": [
            {
                "id": "t0001",
                "speaker_id": "narrator",
                "text": "朝の日差しが差し込む。",
            },
            {
                "id": "t0010",
                "speaker_id": "alice",
                "text": "おはようございます。あと五分だけ、なんておっしゃってもダメですわ。",
                "tts_text": "[gentle, teasing]おはようございます。[pause]<whisper>あと五分だけ、</whisper>[soft breathy giggle]なんておっしゃってもダメですわ。",
                "style": "耳元で優しくからかうように、ゆったりと息を含ませて話す。",
                "pause_after_ms": 800,
                "added_ruby": [],
                "notes": ["[空間] right_close", "[効果音] 直後に衣擦れ音"],
            },
            {
                "id": "t0020",
                "speaker_id": "alice",
                "text": "ええ、起きますとも。",
                "tts_text": "[calm]ええ、起きますとも。",
                "continuation": True,
            },
        ],
    }


class PlannerAndWorkerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ref_wav = self.root / "alice_ref.wav"
        write_dummy_wav(self.ref_wav, seconds=1.0)

    def test_plan_design_and_hybrid_clone_caption_separation(self):
        scenario = sample_v5_scenario()
        # Pure VoiceDesign with empty `{}` settings
        plan = build_plan(scenario, {})
        self.assertEqual(len(plan["requests"]), 3)

        r1 = plan["requests"][1]
        self.assertEqual(r1["id"], "t0010")
        self.assertEqual(
            r1["request"]["voice_caption"],
            "透明感のある落ち着いた若い女性の声。",
        )
        self.assertEqual(
            r1["request"]["style_caption"],
            "端正で礼儀正しい話し方。\n耳元で優しくからかうように、ゆったりと息を含ませて話す。",
        )
        self.assertNotIn("ref_wav", r1["request"])

        # Hybrid Clone for `alice` + VoiceDesign for `narrator`
        hybrid_settings = {
            "reading": "cast",
            "voices": {"alice_v": str(self.ref_wav)},
            "speakerVoices": {"alice": "alice_v", "narrator": "design"},
        }
        hplan = build_plan(scenario, hybrid_settings)
        hr0, hr1 = hplan["requests"][0], hplan["requests"][1]
        # Narrator stays VoiceDesign
        self.assertNotIn("ref_wav", hr0["request"])
        self.assertTrue(hr0["request"]["voice_caption"])
        # Alice uses Clone (`ref_wav` set, `voice_caption` MUST be None per upstream constraint, `style_caption` kept!)
        self.assertEqual(hr1["request"]["ref_wav"], str(self.ref_wav.resolve()))
        self.assertIsNone(hr1["request"]["voice_caption"])
        self.assertIn("耳元で優しくからかうように", hr1["request"]["style_caption"])

    def test_rejects_legacy_v3_schema_and_fields(self):
        with self.assertRaises(PlanError) as ctx1:
            build_plan({"schema_version": 1, "speakers": {}, "segments": []}, {})
        self.assertEqual(ctx1.exception.diagnostics[0]["code"], "E_SCHEMA")

        bad_seg = sample_v5_scenario()
        bad_seg["segments"][0]["emotion"] = "joy"
        with self.assertRaises(PlanError) as ctx2:
            build_plan(bad_seg, {})
        self.assertTrue(any(d["code"] == "E_LEGACY_FIELD" for d in ctx2.exception.diagnostics))

        bad_spk = sample_v5_scenario()
        bad_spk["speakers"]["alice"]["acting_description"] = "旧キー"
        with self.assertRaises(PlanError) as ctx3:
            build_plan(bad_spk, {})
        self.assertTrue(any(d["code"] == "E_LEGACY_FIELD" for d in ctx3.exception.diagnostics))

    def test_continuation_defaults_off_and_chains_when_marked(self):
        scenario = sample_v5_scenario()
        # Make t0010 have no explicit pause_after_ms
        del scenario["segments"][1]["pause_after_ms"]

        # Default continuationMode is "off": ignores `continuation: true`, keeps normal 280ms gap, emits I_CONTINUATION_DISABLED
        plan_off = build_plan(scenario, {})
        self.assertEqual(plan_off["settings"]["continuationMode"], "off")
        self.assertIsNone(plan_off["requests"][2]["continuation_from"])
        self.assertEqual(plan_off["requests"][1]["pause_after_ms"], 280)
        self.assertTrue(any(d["code"] == "I_CONTINUATION_DISABLED" for d in plan_off["diagnostics"]))

        # When continuationMode is explicitly "marked", chaining + pause suppression + selection guard activate
        plan_a = build_plan(scenario, {"continuationMode": "marked"})
        r10_a, r20_a = plan_a["requests"][1], plan_a["requests"][2]
        self.assertEqual(r20_a["continuation_from"], "t0010")
        # Default pause suppressed before continuation to avoid double pause
        self.assertEqual(r10_a["pause_after_ms"], 0)

        # Mutate preceding segment text -> follower's fingerprint MUST change!
        mutated = copy.deepcopy(scenario)
        mutated["segments"][1]["tts_text"] = "[gentle]おはようございます、ご主人様。"
        plan_b = build_plan(mutated, {"continuationMode": "marked"})
        self.assertNotEqual(plan_a["requests"][1]["fingerprint"], plan_b["requests"][1]["fingerprint"])
        self.assertNotEqual(plan_a["requests"][2]["fingerprint"], plan_b["requests"][2]["fingerprint"])

        # Selecting `t0020` alone without its predecessor `t0010` must fail cleanly
        with self.assertRaises(PlanError) as ctx_sel:
            build_plan(scenario, {"continuationMode": "marked"}, selected="t0020")
        self.assertEqual(ctx_sel.exception.diagnostics[0]["code"], "E_CONTINUATION_DEPENDENCY")

        # Selecting `t0010,t0020` together succeeds and keeps identical fingerprints
        sub_plan = build_plan(scenario, {"continuationMode": "marked"}, selected="t0010,t0020")
        self.assertEqual(sub_plan["requests"][1]["fingerprint"], r20_a["fingerprint"])

        # Cross-speaker `continuation: true` must fail under marked mode
        cross = sample_v5_scenario()
        cross["segments"][1]["continuation"] = True  # alice after narrator
        with self.assertRaises(PlanError) as ctx_cross:
            build_plan(cross, {"continuationMode": "marked"})
        self.assertEqual(ctx_cross.exception.diagnostics[0]["code"], "E_CONTINUATION")

    def test_ruby_and_v5_tag_preservation_and_mock_scoring(self):
        scenario = {
            "schema": SCHEMA_VERSION,
            "speakers": {
                "alice": {
                    "name": "アリス",
                    "kind": "character",
                    "voice_caption": "落ち着いた若い女性の声。",
                }
            },
            "segments": [
                {
                    "id": "s1",
                    "speaker_id": "alice",
                    "text": "今日と明日、紅魔館であと五分だけ待ちます。",
                    "tts_text": "<emphasis>今日</emphasis><whisper>と明日、</whisper>[pause][[rb:紅魔館 > こうまかん]]であと<soft>五分</soft>だけ待ちます。",
                    "added_ruby": [
                        {"start": 0, "end": 2, "surface": "今日", "reading": "きょう", "selection": "kana"},
                        {"start": 3, "end": 5, "surface": "明日", "reading": "あした", "selection": "auto"},
                        {"start": 12, "end": 14, "surface": "五分", "reading": "ごふん", "selection": "auto"},
                    ],
                }
            ],
        }

        # Mock scorer: forces "明日" -> low score (kana), "五分" -> high score (kanji)
        def mock_scorer(plain_text, repl_text, start, end, reading):
            # Ensure v5 tags were completely stripped before scoring!
            self.assertNotIn("<", plain_text)
            self.assertNotIn("[", plain_text)
            return 0.50 if reading == "あした" else 0.95

        converted, decisions = apply_ruby_to_scenario(
            scenario,
            mode="auto_select",
            threshold=0.80,
            single_token_threshold=0.80,
            scorer=mock_scorer,
        )
        self.assertEqual(
            converted["segments"][0]["tts_text"],
            "<emphasis>きょう</emphasis><whisper>とあした、</whisper>[pause]こうまかんであと<soft>五分</soft>だけ待ちます。",
        )
        self.assertEqual(len(decisions), 1)

    def test_end_to_end_worker_execution_with_continuation_and_recovery(self):
        scenario = sample_v5_scenario()
        scenario["segments"][0]["added_ruby"] = [
            {"start": 2, "end": 5, "surface": "日差し", "reading": "ひざし", "selection": "auto"}
        ]
        scen_path = self.root / "scenario.json"
        set_path = self.root / "settings.json"
        atomic_json(scen_path, scenario)
        atomic_json(set_path, {"continuationMode": "marked"})

        document, voices, requests = load_inputs(scen_path, set_path)
        recovered = self.root / "recovered"
        job_dir = recovered / "job"
        atomic_json(recovered / "project.json", document)

        seen_calls = []

        def fake_infer(request_dict, destination):
            seen_calls.append(dict(request_dict))
            write_dummy_wav(destination, seconds=0.4)

        manifest = execute(
            document,
            voices,
            job_dir,
            fake_infer,
            engine={"mock": True},
            ruby_scorer=lambda *_: 0.42,
        )
        self.assertEqual(manifest["status"], "complete")
        self.assertEqual(len(seen_calls), 3)
        self.assertIn("ひざし", seen_calls[0]["text"])
        self.assertEqual(len(manifest.get("ruby_decisions", [])), 1)
        # 1st & 2nd calls are independent; 3rd call (`t0020`) has continuation_wav + original_text!
        self.assertIsNone(seen_calls[0].get("continuation_wav"))
        self.assertIsNone(seen_calls[1].get("continuation_wav"))
        self.assertTrue(Path(seen_calls[2]["continuation_wav"]).is_file())
        self.assertEqual(seen_calls[2]["original_text"], requests[1]["request"]["text"])

        verified_manifest = verify_authored_recovery(recovered, document, requests)
        self.assertEqual(verified_manifest["status"], "complete")
        seg_zip = self.root / "segments.zip"
        write_segment_archive(seg_zip, job_dir, verified_manifest)
        self.assertTrue(seg_zip.is_file())

    def test_preflight_and_cli_dry_run(self):
        scenario = sample_v5_scenario()
        scenario["segments"][0]["added_ruby"] = [
            {"start": 2, "end": 5, "surface": "日差し", "reading": "ひざし", "selection": "auto"}
        ]
        scen_path = self.root / "scen_pf.json"
        set_path = self.root / "set_pf.json"
        atomic_json(scen_path, scenario)
        atomic_json(set_path, {})

        # CLI --dry-run
        buf = io.StringIO()
        import contextlib

        with contextlib.redirect_stdout(buf):
            rc = cli_main(["--scenario", str(scen_path), "--settings", str(set_path), "--dry-run"])
        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["model"], "Aratako/Irodori-TTS-v5-Small")
        self.assertEqual(len(payload["ruby_pending"]), 1)

        # Worker execute_preflight
        doc, voices, _ = load_inputs(scen_path, set_path, ruby_preflight=True)
        pf_job = self.root / "pf_job"
        pf_manifest = execute_preflight(
            doc,
            voices,
            pf_job,
            scorer=lambda *_: 0.42,
            engine={"mock": True},
        )
        self.assertEqual(pf_manifest["status"], "preflight_complete")
        self.assertEqual(pf_manifest["ruby_review"]["flagged_count"], 1)

    def test_unpropagated_authored_ruby_warning(self):
        scenario = {
            "schema": SCHEMA_VERSION,
            "speakers": {
                "narrator": {
                    "name": "地の文",
                    "kind": "narrator",
                    "voice_caption": "落ち着いた声。",
                }
            },
            "segments": [
                {
                    "id": "t0010",
                    "speaker_id": "narrator",
                    "text": "｜曾《かつ》て｜叢《くさむら》の中から出た。｜叢中《そうちゅう》の声を聞く。",
                },
                {
                    "id": "t0020",
                    "speaker_id": "narrator",
                    "text": "曾ての友は元の叢に隠れた。叢中の気配がある。",
                },
                {
                    "id": "t0030",
                    "speaker_id": "narrator",
                    "text": "曾ての記憶が叢から蘇り、叢中で消えた。",
                    "added_ruby": [
                        {"start": 0, "end": 1, "surface": "曾", "reading": "かつ", "selection": "kana"},
                        {"start": 6, "end": 7, "surface": "叢", "reading": "くさむら", "selection": "kana"},
                    ],
                    "tts_text": "かつての記憶がくさむらから蘇り、そうちゅうで消えた。",
                },
            ],
        }
        plan = build_plan(scenario, {})
        warnings = [d for d in plan["diagnostics"] if d["code"] == "W_RUBY_UNPROPAGATED"]
        t20_warnings = [w for w in warnings if w["segment_id"] == "t0020"]
        t30_warnings = [w for w in warnings if w["segment_id"] == "t0030"]
        # t0020 misses 曾, 叢, 叢中 (and single-char 叢 does not double-trigger inside 叢中 or skip 叢 itself)
        self.assertEqual(len(t20_warnings), 3)
        # t0030 has added_ruby for 曾・叢 and tts_text kana expansion for 叢中 -> 0 warnings!
        self.assertEqual(t30_warnings, [])

        # Confirm single-char surface `叢` is NOT triggered when it only appears as part of another kanji compound `叢林`
        compound_only = copy.deepcopy(scenario)
        compound_only["segments"][1]["text"] = "叢林の奥へ進んだ。"
        compound_only["segments"] = compound_only["segments"][:2]
        plan2 = build_plan(compound_only, {})
        self.assertEqual(
            [d for d in plan2["diagnostics"] if d["code"] == "W_RUBY_UNPROPAGATED"],
            [],
        )

    def test_partial_selection_skips_unselected_clone_voice_lookup(self):
        scenario = sample_v5_scenario()
        # `alice` uses a clone voice file that does NOT exist on a remote worker when only `narrator` (design) is selected
        settings = {
            "reading": "cast",
            "voices": {"alice_v": "voices/missing_unselected.wav"},
            "speakerVoices": {"alice": "alice_v", "narrator": "design"},
        }
        plan = build_plan(scenario, settings, base=self.root, voices={}, selected="t0001")
        self.assertEqual([r["id"] for r in plan["requests"]], ["t0001"])
        self.assertEqual(plan["voices"], {})

    def test_apply_output_headroom_prevents_clipping_and_preserves_linear_scaling(self):
        from irobuta_cli.worker import apply_output_headroom

        # Normal peak (0.90): fixed -3.0 dB attenuation (~-3.92 dBFS), no extra ceiling clamp
        scaled_norm, info_norm = apply_output_headroom([0.0, 0.45, -0.90])
        self.assertAlmostEqual(info_norm["applied_gain_db"], -3.0, places=2)
        self.assertAlmostEqual(max(abs(v) for v in scaled_norm), 0.90 * (10.0 ** (-3.0 / 20.0)), places=5)
        self.assertLess(info_norm["output_peak_db"], -3.5)

        # Typical v5 SilentCipher slight overshoot (1.0015): fixed -3.0 dB brings it to -2.99 dBFS with no extra clamp
        scaled_v5, info_v5 = apply_output_headroom([0.0, 1.0015, -0.5])
        self.assertAlmostEqual(info_v5["applied_gain_db"], -3.0, places=2)
        self.assertLess(max(abs(v) for v in scaled_v5), 0.72)

        # Severe overshooting float32 peak (1.45, +3.23 dBFS): additional linear scaling clamps peak cleanly to -1.0 dBFS
        scaled_hot, info_hot = apply_output_headroom([0.0, 0.725, -1.45])
        self.assertAlmostEqual(info_hot["raw_peak"], 1.45, places=4)
        self.assertAlmostEqual(info_hot["output_peak_db"], -1.0, places=2)
        self.assertAlmostEqual(max(abs(v) for v in scaled_hot), 10.0 ** (-1.0 / 20.0), places=5)
        # Linear ratio between samples must remain exact (no nonlinear distortion)
        self.assertAlmostEqual(abs(scaled_hot[2] / scaled_hot[1]), 2.0, places=5)


if __name__ == "__main__":
    unittest.main()
