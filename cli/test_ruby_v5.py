"""Unit tests for v5 tag-stripped ruby span remapping, threshold routing, and CLI propagation."""
from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest

from irobuta_cli.core import SCHEMA_VERSION, atomic_json
from irobuta_cli.ruby_core import (
    DEFAULT_RUBY_THRESHOLD,
    DEFAULT_SINGLE_TOKEN_THRESHOLD,
    RubySpan,
    RubySyntaxError,
    score_ruby_span,
    strip_v5_tags_and_remap_span,
)
from irobuta_cli.worker import execute_preflight
from irobuta_generate import load_inputs, main as cli_main


class V5RubyCalibrationTests(unittest.TestCase):
    def test_calibrated_thresholds(self):
        self.assertEqual(DEFAULT_RUBY_THRESHOLD, 0.9124)
        self.assertEqual(DEFAULT_SINGLE_TOKEN_THRESHOLD, 0.8269)
        self.assertLessEqual(DEFAULT_SINGLE_TOKEN_THRESHOLD, DEFAULT_RUBY_THRESHOLD)

    def test_strip_v5_tags_and_remap_span_positions(self):
        # Plain text passes through unchanged
        plain = "おはようございます、ご主人様。"
        self.assertEqual(strip_v5_tags_and_remap_span(plain, 11, 14), (plain, 11, 14))

        # Leading inline tag + middle pause + nested scopes + pixiv ruby coexistence
        tagged = (
            "[gentle, teasing]おはようございます、[pause]"
            "<slow><whisper>[[rb:紅魔館 > こうまかん]]の昨夜</whisper></slow>と"
            "<emphasis>夜更かし</emphasis>です。"
        )
        pos_sakuya = tagged.index("昨夜")
        clean, s_start, s_end = strip_v5_tags_and_remap_span(
            tagged, pos_sakuya, pos_sakuya + 2
        )
        self.assertEqual(
            clean,
            "おはようございます、[[rb:紅魔館 > こうまかん]]の昨夜と夜更かしです。",
        )
        self.assertEqual(clean[s_start:s_end], "昨夜")

        pos_yofukashi = tagged.index("夜更かし")
        clean2, y_start, y_end = strip_v5_tags_and_remap_span(
            tagged, pos_yofukashi, pos_yofukashi + 4
        )
        self.assertEqual(clean2[y_start:y_end], "夜更かし")

    def test_strip_v5_tags_and_remap_span_rejects_invalid_targets(self):
        tagged_inline = "[calm]昨[pause]夜です。"
        # Out of bounds
        with self.assertRaises(ValueError):
            strip_v5_tags_and_remap_span(tagged_inline, -1, 2)
        with self.assertRaises(ValueError):
            strip_v5_tags_and_remap_span(tagged_inline, 2, 2)

        # Span pointing solely inside an inline tag
        with self.assertRaises(RubySyntaxError):
            strip_v5_tags_and_remap_span(tagged_inline, 0, 6)

        # Span straddling an inline tag inserted in the middle of a surface word
        s_start = tagged_inline.index("昨")
        e_end = tagged_inline.index("夜") + 1
        with self.assertRaises(RubySyntaxError):
            strip_v5_tags_and_remap_span(tagged_inline, s_start, e_end)

    def test_score_ruby_span_direct_tagged_call_and_token_threshold_switch(self):
        tagged = "[exasperated]もっとも、<whisper>昨夜も夜更かし</whisper>と<soft>懇ろ</soft>です。"
        seen_calls = []

        class MockTokenAwareScorer:
            def score_span(self, plain, repl, s, e, reading):
                seen_calls.append((plain, plain[s:e], repl))
                if plain[s:e] == "昨夜":
                    return 0.80, 1  # <= 0.8269 (single token -> kana)
                if plain[s:e] == "夜更かし":
                    return 0.84, 1  # > 0.8269 (single token -> kanji), even though <= 0.9124
                if plain[s:e] == "懇ろ":
                    return 0.90, 2  # <= 0.9124 (multi token -> kana)
                raise AssertionError(f"Unexpected span: {plain[s:e]}")

        scorer = MockTokenAwareScorer()

        p1 = tagged.index("昨夜")
        s1, kana1 = score_ruby_span(
            tagged,
            RubySpan("昨夜", "さくや", p1, p1 + 2, True),
            scorer,
            DEFAULT_RUBY_THRESHOLD,
            DEFAULT_SINGLE_TOKEN_THRESHOLD,
        )
        self.assertEqual(s1, 0.80)
        self.assertTrue(kana1)

        p2 = tagged.index("夜更かし")
        s2, kana2 = score_ruby_span(
            tagged,
            RubySpan("夜更かし", "よふかし", p2, p2 + 4, True),
            scorer,
            DEFAULT_RUBY_THRESHOLD,
            DEFAULT_SINGLE_TOKEN_THRESHOLD,
        )
        self.assertEqual(s2, 0.84)
        self.assertFalse(kana2)

        p3 = tagged.index("懇ろ")
        s3, kana3 = score_ruby_span(
            tagged,
            RubySpan("懇ろ", "ねんごろ", p3, p3 + 2, True),
            scorer,
            DEFAULT_RUBY_THRESHOLD,
            DEFAULT_SINGLE_TOKEN_THRESHOLD,
        )
        self.assertEqual(s3, 0.90)
        self.assertTrue(kana3)

        # Verify scorer never saw raw tags
        for plain, surf, repl in seen_calls:
            self.assertEqual(plain, "もっとも、昨夜も夜更かしと懇ろです。")
            self.assertNotIn("[", repl)
            self.assertNotIn("<", repl)
            self.assertIn(surf, plain)

    def test_default_thresholds_propagate_to_cli_and_preflight(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scen_path = root / "scenario.json"
            set_path = root / "settings.json"
            text = "昨夜も懇ろな夜更かしをしました。"
            atomic_json(
                scen_path,
                {
                    "schema": SCHEMA_VERSION,
                    "speakers": {
                        "alice": {
                            "name": "アリス",
                            "kind": "character",
                            "voice_caption": "落ち着いた女性の声。",
                        }
                    },
                    "segments": [
                        {
                            "id": "t0010",
                            "speaker_id": "alice",
                            "text": text,
                            "tts_text": f"[calm]<whisper>{text}</whisper>",
                            "added_ruby": [
                                {"start": 0, "end": 2, "surface": "昨夜", "reading": "さくや", "selection": "auto"},
                                {"start": 3, "end": 5, "surface": "懇ろ", "reading": "ねんごろ", "selection": "auto"},
                                {"start": 6, "end": 10, "surface": "夜更かし", "reading": "よふかし", "selection": "auto"},
                            ],
                        }
                    ],
                },
            )
            atomic_json(set_path, {})

            doc, voices, _ = load_inputs(scen_path, set_path, ruby_preflight=True)
            self.assertEqual(doc["ruby_filter"]["threshold"], 0.9124)
            self.assertEqual(doc["ruby_filter"]["single_token_threshold"], 0.8269)

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli_main(["--scenario", str(scen_path), "--settings", str(set_path), "--dry-run"])
            self.assertEqual(rc, 0)
            dry_payload = json.loads(buf.getvalue())
            self.assertEqual(dry_payload["ruby_filter"]["threshold"], 0.9124)
            self.assertEqual(dry_payload["ruby_filter"]["single_token_threshold"], 0.8269)

            class CalibratedBoundaryScorer:
                def score_span(self, plain, repl, s, e, reading):
                    return {
                        "昨夜": (0.5921, 1),     # <= 0.8269 -> kana
                        "懇ろ": (0.9118, 2),     # <= 0.9124 -> kana
                        "夜更かし": (0.8340, 1), # > 0.8269 -> kanji
                    }[plain[s:e]]

            pf_job = root / "pf_job"
            manifest = execute_preflight(
                doc, voices, pf_job, scorer=CalibratedBoundaryScorer(), engine={"mock": True}
            )
            self.assertEqual(manifest["status"], "preflight_complete")
            self.assertEqual(manifest["ruby_review"]["flagged_count"], 2)
            self.assertEqual(
                [item["surface"] for item in manifest["ruby_review"]["flagged_items"]],
                ["昨夜", "懇ろ"],
            )


if __name__ == "__main__":
    unittest.main()
