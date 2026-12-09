import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

import irobuta_voice_kit as vkit

CLI_DIR = Path(__file__).resolve().parent.parent / 'cli'
if str(CLI_DIR) not in sys.path:
    sys.path.insert(0, str(CLI_DIR))
from irobuta_cli.planner import build_plan


class VoiceKitTests(unittest.TestCase):
    def test_parse_seeds_deduplicates_and_validates(self):
        self.assertEqual(vkit.parse_seeds('101, 202, 101, 303'), [101, 202, 303])
        for bad in ('', '-1', 'abc'):
            with self.assertRaises(ValueError):
                vkit.parse_seeds(bad)

    def test_resolve_job_prefix_uses_out_dir_when_omitted(self):
        self.assertEqual(vkit.resolve_job_prefix(None, Path('outputs/voice_try02')), 'voice_try02')
        self.assertEqual(vkit.resolve_job_prefix('custom-job', Path('outputs/voice_try02')), 'custom-job')
        self.assertEqual(vkit.resolve_job_prefix(None, None), 'vkit')

    def test_all_12_presets_separate_voice_and_style_and_validate_with_planner(self):
        self.assertEqual(len(vkit.PRESETS), 12)
        for key, info in vkit.PRESETS.items():
            self.assertTrue(info['voice_caption'].strip(), key)
            self.assertTrue(info['style_caption'].strip(), key)
            sc = vkit.build_sample_scenario(info['text'], info['voice_caption'], info['style_caption'])
            cfg = vkit.build_sample_settings(info['voice_caption'], has_style=True, seed=101, steps=40)
            plan = build_plan(sc, cfg)
            self.assertEqual(plan['requests'][0]['request']['voice_caption'], info['voice_caption'])
            self.assertEqual(plan['requests'][0]['request']['style_caption'], info['style_caption'])

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = vkit.main(['--list-presets'])
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        for key in vkit.PRESETS:
            self.assertIn(f'[{key}]', out)

    def test_dry_run_builds_sequential_reuse_plan_and_accepts_caption_alias(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = vkit.main([
                '--preset', 'whisper_sister',
                '--seeds', '10,20,30',
                '--out', 'outputs/voice_try02',
                '--new', '--gpu', 'T4',
                '--dry-run',
            ])
        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload['status'], 'dry_run_ok')
        self.assertEqual(payload['preset'], 'whisper_sister')
        self.assertEqual(payload['model'], vkit.DEFAULT_MODEL)
        self.assertEqual(payload['job_prefix'], 'voice_try02')
        cands = payload['candidates']
        self.assertEqual(len(cands), 3)
        self.assertTrue(cands[0]['new_runtime'])
        self.assertFalse(cands[0]['skip_prepare'])
        self.assertFalse(cands[0]['stop_after_download'])
        self.assertFalse(cands[1]['new_runtime'])
        self.assertTrue(cands[1]['skip_prepare'])
        self.assertTrue(cands[2]['stop_after_download'])

        # Explicit --voice-caption + --style-caption dry-run
        buf2 = io.StringIO()
        with redirect_stdout(buf2):
            rc2 = vkit.main([
                '--voice-caption', '透明感のある若い女性の声。',
                '--style-caption', '耳元で優しく囁くように。',
                '--dry-run',
            ])
        self.assertEqual(rc2, 0)
        p2 = json.loads(buf2.getvalue())
        self.assertEqual(p2['voice_caption'], '透明感のある若い女性の声。')
        self.assertEqual(p2['style_caption'], '耳元で優しく囁くように。')

    def test_dry_run_rejects_invalid_model_via_v5_planner(self):
        from irobuta_cli.planner import PlanError
        with self.assertRaises(PlanError):
            vkit.main([
                '--preset', 'female_narrator',
                '--model', 'Invalid/Model-Name',
                '--dry-run',
            ])

        # Arbitrary steps in 1..120 must be accepted, while 0 or 121 fail
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = vkit.main(['--preset', 'female_narrator', '--steps', '25', '--dry-run'])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(buf.getvalue())['steps'], 25)
        from contextlib import redirect_stderr
        for bad_step in ('0', '121'):
            with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
                vkit.main(['--preset', 'female_narrator', '--steps', bad_step, '--dry-run'])

    def test_adopt_checks_all_destinations_before_writing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'sample.wav').write_bytes(b'sample')
            (root / 'candidates.json').write_text(
                json.dumps({'candidates': [{'seed': 3, 'wav': 'sample.wav'}]}),
                encoding='utf-8',
            )
            wav = root / 'voice.wav'
            meta = wav.with_suffix('.voice_meta.json')
            for settings in (wav, meta):
                for overwrite in (False, True):
                    with self.assertRaises(ValueError):
                        vkit.adopt_candidate(root, 3, wav, write_settings=settings, overwrite=overwrite)
                    self.assertFalse(wav.exists())
            meta.write_bytes(b'previous')
            with self.assertRaises(FileExistsError):
                vkit.adopt_candidate(root, 3, wav, write_settings=root / 'settings.json')
            self.assertFalse(wav.exists())
            self.assertFalse((root / 'settings.json').exists())
            self.assertEqual(meta.read_bytes(), b'previous')

    def test_adopt_shared_and_cast_modes_pass_v5_build_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_dir = root / 'try01'
            out_dir.mkdir()
            wav_file = out_dir / 'candidate_02_seed202.wav'
            wav_file.write_bytes(b'RIFF_DUMMY_WAV')
            summary = {
                'voice_caption': 'テスト用の声質説明',
                'style_caption': 'テスト用の話し方',
                'sample_text': 'テスト試聴文',
                'model': vkit.DEFAULT_MODEL,
                'steps': 40,
                'candidates': [
                    {'index': 1, 'seed': 101, 'status': 'complete', 'wav': 'candidate_01_seed101.wav'},
                    {'index': 2, 'seed': 202, 'status': 'complete', 'wav': 'candidate_02_seed202.wav'},
                ],
            }
            (out_dir / 'candidates.json').write_text(json.dumps(summary), encoding='utf-8')
            target_wav = root / 'works' / 'my_book' / 'voices' / 'narrator.wav'
            target_settings = root / 'works' / 'my_book' / 'settings.json'
            with redirect_stdout(io.StringIO()):
                rc = vkit.main([
                    '--from-out', str(out_dir),
                    '--adopt', '202',
                    '--save-to', str(target_wav),
                    '--write-settings', str(target_settings),
                ])
            self.assertEqual(rc, 0)
            self.assertEqual(target_wav.read_bytes(), b'RIFF_DUMMY_WAV')
            settings_doc = json.loads(target_settings.read_text(encoding='utf-8'))
            self.assertEqual(settings_doc['voices']['voice_a'], 'voices/narrator.wav')
            self.assertEqual(settings_doc['voiceMode'], 'clone')
            self.assertEqual(settings_doc['continuationMode'], 'off')
            self.assertTrue(settings_doc['style'])

            # Validate adopted shared settings.json with planner
            sc_shared = vkit.build_sample_scenario('テストの発話文です。', 'テスト用', '優しく')
            plan_shared = build_plan(sc_shared, settings_doc, base=target_settings.parent)
            self.assertIn('ref_wav', plan_shared['requests'][0]['request'])
            self.assertIsNone(plan_shared['requests'][0]['request']['voice_caption'])

            # Cast mode (--speaker-id alice)
            alice_wav = root / 'works' / 'my_book' / 'voices' / 'alice.wav'
            cast_settings = root / 'works' / 'my_book' / 'settings_cast.json'
            with redirect_stdout(io.StringIO()):
                rc2 = vkit.main([
                    '--from-out', str(out_dir),
                    '--adopt', '202',
                    '--save-to', str(alice_wav),
                    '--speaker-id', 'alice',
                    '--write-settings', str(cast_settings),
                ])
            self.assertEqual(rc2, 0)
            cast_doc = json.loads(cast_settings.read_text(encoding='utf-8'))
            self.assertEqual(cast_doc['reading'], 'cast')
            self.assertEqual(cast_doc['speakerVoices'], {'alice': 'alice'})
            self.assertEqual(cast_doc['voices'], {'alice': 'voices/alice.wav'})

            # Overwrite protection
            with self.assertRaises(FileExistsError):
                vkit.main([
                    '--from-out', str(out_dir),
                    '--adopt', '202',
                    '--save-to', str(target_wav),
                ])


if __name__ == '__main__':
    unittest.main()
