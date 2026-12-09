"""Non-GPU regression tests for IroButa v5 `fast/speak_pipeline.py`."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

FAST_DIR = Path(__file__).resolve().parent.parent
CLI_DIR = FAST_DIR.parent / 'cli'
for d in (FAST_DIR, CLI_DIR):
    if str(d) not in sys.path:
        sys.path.insert(0, str(d))

import speak_pipeline as p
from irobuta_cli.planner import build_plan
from irobuta_cli.v5_tags import V5TagSyntaxError


class FastPipelineV5Tests(unittest.TestCase):
    def test_script_converts_to_canonical_irobuta_schema_v5_and_passes_cli_planner(self):
        script = (
            '[style: 優しくからかうように]\n'
            '[gentle, teasing]やれやれですわね。[pause]<whisper>内緒ですよ。</whisper>\n\n'
            'それでは設定を確認いたします。'
        )
        sc = p.load_scenario(script)
        self.assertEqual(sc['schema'], 'IrobutaSchemaV5.0')
        self.assertEqual(sc['speakers']['assistant']['kind'], 'character')
        self.assertEqual([x['id'] for x in sc['segments']], ['t0001', 't0002'])
        self.assertEqual(sc['segments'][0]['style'], '優しくからかうように')
        self.assertEqual(sc['segments'][0]['text'], 'やれやれですわね。内緒ですよ。')
        self.assertIn('<whisper>内緒ですよ。</whisper>', sc['segments'][0]['tts_text'])
        self.assertNotIn('tts_text', sc['segments'][1])

        # Verify output of --emit-json is 100% compatible with official CLI `build_plan`
        plan = build_plan(
            sc,
            {
                'voiceMode': 'design',
                'reading': 'shared',
                'baseVoiceCaption': '落ち着いた若い女性の声。',
                'style': True,
            },
        )
        self.assertEqual(len(plan['requests']), 2)
        self.assertEqual(plan['requests'][0]['request']['style_caption'], '優しくからかうように')

    def test_legacy_v3_json_and_non_ascii_inline_tags_rejected(self):
        with self.assertRaises(ValueError):
            p.load_scenario(json.dumps({'schema_version': 1, 'speakers': {}, 'segments': []}))
        with self.assertRaises(V5TagSyntaxError):
            p.script_to_scenario('[日本語タグ] テスト発話です。')
        with self.assertRaises(V5TagSyntaxError):
            p.script_to_scenario('<whisper>閉じ忘れの発話です。')
        with self.assertRaisesRegex(ValueError, 'added_ruby / tts_parts'):
            p.load_scenario(json.dumps({
                'schema': 'IrobutaSchemaV5.0',
                'speakers': {'a': {'name': 'A', 'kind': 'character'}},
                'segments': [{'id': 't1', 'speaker_id': 'a', 'text': '漢字', 'added_ruby': [{'start': 0, 'end': 2, 'surface': '漢字', 'reading': 'かんじ', 'selection': 'kana'}]}],
            }))

    def test_v5_tag_safe_long_split_is_lossless_and_tag_balanced(self):
        tagged = (
            '<whisper>' + 'あいうえおかきくけこさしすせそ。' + '</whisper>'
            + '[pause]'
            + 'たちつてとなにぬねのはひふへほ。' * 6
        )
        parts = p.split_text(tagged, limit=60)
        self.assertEqual(''.join(parts), tagged)
        self.assertGreaterEqual(len(parts), 2)
        for piece in parts:
            # Every split piece must independently pass v5 tag balance check!
            p.parse_v5_tags(piece)

    def test_short_merge_respects_pause_separator_and_continuation(self):
        sc = p.script_to_scenario('[style: 穏やかに]\nはい。\n\n[style: 穏やかに]\nそれでは始めましょう。')
        units = p.plan_units(sc)
        self.assertEqual(len(units), 1)
        self.assertEqual(units[0]['text'], 'はい。それでは始めましょう。')

        sc_paused = p.script_to_scenario('はい。\n\nそれでは始めましょう。')
        sc_paused['segments'][0]['pause_after_ms'] = 400
        self.assertEqual(len(p.plan_units(sc_paused)), 2)

        sc_cont = p.script_to_scenario('準備はよろしいですか。\n\nでは参ります。')
        sc_cont['segments'][1]['continuation'] = True
        self.assertEqual(len(p.plan_units(sc_cont)), 2)

    def test_build_requests_separates_voice_and_style_for_clone_vs_design(self):
        sc = p.script_to_scenario('[style: 柔らかく]\n[soft inhale]おはようございます。\n\n[style: 優しく]\n続いてどうぞ。', default_style='丁寧な口調')
        sc['segments'][1]['continuation'] = True
        units = p.plan_units(sc)

        # Default continuation_mode='off' disables continuation and omits legacy max_ref_seconds
        clone_reqs = p.build_requests(units, ref_wav='voice.wav', default_style='丁寧な口調')
        self.assertIsNone(clone_reqs[0]['voice_caption'])
        self.assertEqual(clone_reqs[0]['ref_wav'], 'voice.wav')
        self.assertEqual(clone_reqs[0]['style_caption'], '丁寧な口調\n柔らかく')
        self.assertNotIn('max_ref_seconds', clone_reqs[0])
        self.assertFalse(clone_reqs[1]['continuation'])

        marked_reqs = p.build_requests(units, ref_wav='voice.wav', continuation_mode='marked')
        self.assertTrue(marked_reqs[1]['continuation'])

        design_reqs = p.build_requests(units, voice_caption='澄んだ声の女性。', default_style='丁寧な口調')
        self.assertEqual(design_reqs[0]['voice_caption'], '澄んだ声の女性。')
        self.assertNotIn('ref_wav', design_reqs[0])

    def test_speaker_synthesize_uses_continuation_wav_kwarg(self):
        seen_kwargs = []

        class FakeSamplingRequest:
            def __init__(self, **kw):
                seen_kwargs.append(kw)
                self.kw = kw

        class FakeAudio:
            def detach(self):
                return self
            def cpu(self):
                return self
            def float(self):
                return self
            def view(self, *_a):
                return self
            def numpy(self):
                return FakeArr()

        class FakeArr:
            size = 2
            def all(self):
                return True

        fake_np = type('FakeNP', (), {
            'isfinite': staticmethod(lambda _: FakeArr()),
        })
        fake_rt_mod = type('FakeRTMod', (), {'SamplingRequest': FakeSamplingRequest})
        fake_tts_pkg = type('FakePkg', (), {'inference_runtime': fake_rt_mod})

        sp = object.__new__(p.Speaker)
        sp.runtime = type('RT', (), {
            'synthesize': staticmethod(lambda _req: type('Res', (), {'audios': [FakeAudio()], 'sample_rate': 48000})())
        })()
        with patch.dict(sys.modules, {'numpy': fake_np, 'irodori_tts': fake_tts_pkg, 'irodori_tts.inference_runtime': fake_rt_mod}):
            sp.synthesize({'text': 'はい。', 'num_steps': 40, 'seed': 314, 'continuation': True},
                          continuation_wav='prev.wav', original_text='先行文')
        self.assertEqual(seen_kwargs[0]['continuation_wav'], 'prev.wav')
        self.assertNotIn('original_wav', seen_kwargs[0])


class FakeRuntimeV5Tests(unittest.TestCase):
    def test_audio_concat_pause_and_continuation_suppression(self):
        try:
            import numpy as np
            import soundfile as sf
        except ImportError:
            self.skipTest('numpy / soundfile が利用できません')

        class FakeSpeaker:
            def __init__(self, *_a, **_kw):
                self.calls = []
            def synthesize(self, request, *, continuation_wav=None, original_text=None):
                self.calls.append((request, continuation_wav, original_text))
                return np.ones(800, dtype=np.float32) * 0.1, 8000

        sc = p.script_to_scenario('これは一つ目の発話です。\n\nこちらは継続する二つ目の発話です。')
        sc['segments'][1]['continuation'] = True
        with tempfile.TemporaryDirectory() as td:
            with patch.object(p, 'Speaker', FakeSpeaker):
                path = p.run(json.dumps(sc, ensure_ascii=False), ref_wav='dummy.wav', out_dir=td)
            with sf.SoundFile(str(path)) as full:
                # continuation without explicit pause suppresses inter-utterance gap -> 800 + 800 frames
                self.assertEqual(full.frames, 1600)
            self.assertTrue((Path(td) / 'chunk_001.wav').exists())
            self.assertTrue((Path(td) / 'chunk_002.wav').exists())


if __name__ == '__main__':
    unittest.main()
