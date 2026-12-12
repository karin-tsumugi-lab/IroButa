from array import array
import io
import json
import math
from pathlib import Path
import struct
import tempfile
import unittest
import wave
import zipfile
from contextlib import redirect_stderr, redirect_stdout

import irodori_mix as amix


def make_pcm16_wav_bytes(sr: int, ch: int, duration_s: float, freq: float, amp: float) -> bytes:
    n = int(sr * duration_s)
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as w:
        w.setnchannels(ch)
        w.setsampwidth(2)
        w.setframerate(sr)
        frames = bytearray()
        for i in range(n):
            val = int(round(math.sin(2.0 * math.pi * freq * i / sr) * amp * 32767.0))
            val = max(-32768, min(32767, val))
            for _ in range(ch):
                frames += struct.pack('<h', val)
        w.writeframes(bytes(frames))
    return buf.getvalue()


def make_float32_wav_bytes(sr: int, ch: int, duration_s: float, freq: float, amp: float) -> bytes:
    n = int(sr * duration_s)
    pcm = bytearray()
    for i in range(n):
        v = math.sin(2.0 * math.pi * freq * i / sr) * amp
        for _ in range(ch):
            pcm += struct.pack('<f', v)
    fmt_chunk = struct.pack('<HHIIHH', 3, ch, sr, sr * ch * 4, ch * 4, 32)
    data_chunk = b'data' + struct.pack('<I', len(pcm)) + pcm
    riff_size = 4 + 8 + len(fmt_chunk) + len(data_chunk)
    return b'RIFF' + struct.pack('<I', riff_size) + b'WAVEfmt ' + struct.pack('<I', len(fmt_chunk)) + fmt_chunk + data_chunk


class AudioMixTests(unittest.TestCase):
    def test_existing_output_is_rejected_before_reading_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = root / 'result.wav'
            original = make_pcm16_wav_bytes(48000, 1, 0.01, 440.0, 0.5)
            out.write_bytes(original)

            with self.assertRaises(FileExistsError):
                amix.run_mix(root / 'missing_plan.json', out)
            self.assertEqual(out.read_bytes(), original)

    def test_wav_writer_does_not_overwrite_an_output_created_during_processing(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'mixed.wav'
            original = make_pcm16_wav_bytes(48000, 1, 0.01, 440.0, 0.5)
            out.write_bytes(original)
            silence = array('f', [0.0])

            with self.assertRaises(FileExistsError):
                amix.write_stereo_wav16(out, silence, silence, 48000)
            self.assertEqual(out.read_bytes(), original)

    def test_read_16bit_and_32bit_float_wav(self):
        raw16 = make_pcm16_wav_bytes(48000, 1, 0.25, 440.0, 0.5)
        sr, ch, l16, r16, desc = amix.read_wav_bytes(raw16, 'test16.wav')
        self.assertEqual((sr, ch), (48000, 1))
        self.assertEqual(len(l16), len(r16))
        self.assertIn('16bit-PCM', desc)

        raw32f = make_float32_wav_bytes(44100, 2, 0.25, 440.0, 0.01)
        sr2, ch2, l32, r32, desc2 = amix.read_wav_bytes(raw32f, 'test32f.wav')
        self.assertEqual((sr2, ch2), (44100, 2))
        self.assertIn('32bit-float', desc2)
        stats = amix.measure_levels(l32, r32, sr2)
        self.assertAlmostEqual(stats['peak_db'], -40.0, delta=0.5)

    def test_category_gain_respects_max_gain_cap(self):
        # Very quiet foley (-60 dBFS) must be capped at +24 dB instead of boosting noise by +26 dB
        quiet_stats = {'peak_db': -50.0, 'rms_db': -62.0, 'active_rms_db': -60.0, 'max_200ms_db': -58.0}
        gain_db, capped = amix.compute_category_gain(quiet_stats, 'foley', target_tts_rms_db=-18.0)
        self.assertEqual(gain_db, 24.0)
        self.assertTrue(capped)

    def test_init_plan_and_full_mix_with_insert_and_ducked_overlay(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_dir = root / 'run01'
            run_dir.mkdir()
            with zipfile.ZipFile(run_dir / 'segments.zip', 'w') as zf:
                zf.writestr('audio/t0010_extra_def_2.wav', make_pcm16_wav_bytes(48000, 1, 0.4, 350.0, 0.5))
                zf.writestr('audio/t0010_abc_1.wav', make_pcm16_wav_bytes(48000, 1, 0.4, 300.0, 0.5))
            (run_dir / 'plan.json').write_text(json.dumps({
                'requests': [
                    {'id': 't0010', 'segment_id': 't0010', 'pause_after_ms': 280},
                    {'id': 't0010_extra', 'segment_id': 't0010_extra', 'pause_after_ms': 0},
                ],
                'execution': {'leading_pause_ms': 0, 'trailing_pause_ms': 0},
            }), encoding='utf-8')
            scenario_path = root / 'scenario.json'
            scenario_path.write_text(json.dumps({
                'schema_version': 1,
                'speakers': {'n': {'name': '語り手', 'kind': 'narrator'}},
                'segments': [
                    {'id': 't0010', 'speaker_id': 'n', 'text': '一文目。', 'emotion': 'neutral',
                     'notes': ['[効果音] 直後にノック音']},
                    {'id': 't0010_extra', 'speaker_id': 'n', 'text': '二文目。', 'emotion': 'neutral'},
                ],
            }), encoding='utf-8')

            # Create 32-bit float SE and 44.1kHz stereo ambience
            sfx_dir = root / 'sfx'
            sfx_dir.mkdir()
            (sfx_dir / 'knock.wav').write_bytes(make_float32_wav_bytes(48000, 1, 0.2, 800.0, 0.05))
            (sfx_dir / 'rain.wav').write_bytes(make_float32_wav_bytes(44100, 2, 0.3, 220.0, 0.02))

            plan_path = root / 'mix_plan.json'
            with redirect_stdout(io.StringIO()):
                rc = amix.main([
                    '--init-plan', str(plan_path),
                    '--run-dir', str(run_dir),
                    '--scenario', str(scenario_path),
                ])
            self.assertEqual(rc, 0)
            plan = json.loads(plan_path.read_text(encoding='utf-8'))
            self.assertEqual(plan['utterances'][0]['notes'], ['[効果音] 直後にノック音'])
            self.assertEqual(plan['utterances'][0]['file'], 'audio/t0010_abc_1.wav')
            self.assertEqual(plan['utterances'][1]['file'], 'audio/t0010_extra_def_2.wav')

            # Add an inserted SE and a ducked ambience overlay
            plan['utterances'][0]['insert_after'] = [
                {'wav': 'sfx/knock.wav', 'category': 'action', 'pre_gap_ms': 100, 'post_gap_ms': 100}
            ]
            plan['overlays'] = [
                {'wav': 'sfx/rain.wav', 'category': 'ambience', 'start_id': 't0010', 'end_id': 't0010_extra',
                 'loop': True, 'duck_db': -4.0, 'fade_in_ms': 50, 'fade_out_ms': 50}
            ]
            plan_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding='utf-8')

            # Dry-run
            dry_buf = io.StringIO()
            with redirect_stdout(dry_buf):
                rc_dry = amix.main(['--plan', str(plan_path), '--dry-run'])
            self.assertEqual(rc_dry, 0)
            dry_out = json.loads(dry_buf.getvalue())
            self.assertEqual(dry_out['status'], 'dry_run_ok')
            self.assertEqual(len(dry_out['tracks']), 2)
            self.assertEqual(dry_out['total_duration_seconds'], 1.2)

            # Full mix
            out_wav = root / 'mixed.wav'
            mix_buf = io.StringIO()
            with redirect_stdout(mix_buf):
                rc_mix = amix.main(['--plan', str(plan_path), '--out', str(out_wav)])
            self.assertEqual(rc_mix, 0)
            self.assertTrue(out_wav.is_file())
            with wave.open(str(out_wav), 'rb') as w:
                self.assertEqual(w.getnchannels(), 2)
                self.assertEqual(w.getframerate(), 48000)
                self.assertAlmostEqual(w.getnframes() / 48000, 1.2, delta=0.05)

    def test_binaural_spatial_creates_ild_itd_and_movement(self):
        raw = make_pcm16_wav_bytes(48000, 1, 0.2, 1000.0, 0.5)
        sr, _, l_in, r_in, _ = amix.read_wav_bytes(raw, 'tone.wav')

        # right_close: right ear must be significantly louder than left ear (ILD + head shadow)
        l_rc, r_rc = amix.apply_binaural_spatial(l_in, r_in, sr, 'right_close')
        rms_l = math.sqrt(sum(v * v for v in l_rc) / len(l_rc))
        rms_r = math.sqrt(sum(v * v for v in r_rc) / len(r_rc))
        self.assertGreater(amix.lin_to_db(rms_r) - amix.lin_to_db(rms_l), 8.0)

        # move_left_to_right: first quarter louder on left, last quarter louder on right
        l_mv, r_mv = amix.apply_binaural_spatial(l_in, r_in, sr, 'move_left_to_right')
        q = len(l_mv) // 4
        self.assertGreater(sum(v * v for v in l_mv[:q]), sum(v * v for v in r_mv[:q]))
        self.assertGreater(sum(v * v for v in r_mv[-q:]), sum(v * v for v in l_mv[-q:]))

    def test_head_shadow_has_monotonic_rolloff_without_comb_notch(self):
        sr = 48000
        far_rms_by_freq: list[float] = []
        # Test intermediate pan ('left_mid' -> right ear is far ear) where dry+2nd-order LPF previously notched
        for freq in (400.0, 1500.0, 3200.0, 7000.0):
            raw = make_pcm16_wav_bytes(sr, 1, 0.15, freq, 0.5)
            _, _, l_in, r_in, _ = amix.read_wav_bytes(raw, f'{freq}.wav')
            # Zero proximity so we measure pure head-shadow frequency response
            _, r_far = amix.apply_binaural_spatial(
                l_in, r_in, sr, {'pan_start': -0.60, 'pan_end': -0.60, 'proximity': 0.0}
            )
            steady = r_far[200:]
            rms = math.sqrt(sum(v * v for v in steady) / len(steady))
            far_rms_by_freq.append(rms)

        self.assertGreater(far_rms_by_freq[0], far_rms_by_freq[1])
        self.assertGreater(far_rms_by_freq[1], far_rms_by_freq[2])
        self.assertGreater(far_rms_by_freq[2], far_rms_by_freq[3])

    def test_equal_power_movement_has_no_center_loudness_bulge(self):
        sr = 48000
        raw = make_pcm16_wav_bytes(sr, 1, 0.4, 440.0, 0.5)
        _, _, l_in, r_in, _ = amix.read_wav_bytes(raw, 'move440.wav')
        l_mv, r_mv = amix.apply_binaural_spatial(
            l_in, r_in, sr, {'pan_start': 0.85, 'pan_end': -0.85, 'proximity': 0.0}
        )
        n = len(l_mv)
        edge_slice = range(64, int(n * 0.15))
        center_slice = range(int(n * 0.45), int(n * 0.55))
        edge_power = sum(0.5 * (l_mv[i] ** 2 + r_mv[i] ** 2) for i in edge_slice) / len(edge_slice)
        center_power = sum(0.5 * (l_mv[i] ** 2 + r_mv[i] ** 2) for i in center_slice) / len(center_slice)
        diff_db = abs(10.0 * math.log10(center_power / edge_power))
        self.assertLess(diff_db, 0.4)

    def test_true_stereo_input_preserves_phase_without_mono_collapse(self):
        sr = 48000
        n = int(sr * 0.1)
        # Anti-phase stereo signal: 0.5*(L+R) would annihilate to 0.0 if collapsed to mono
        l_in = array('f', (0.5 * math.sin(2.0 * math.pi * 440.0 * i / sr) for i in range(n)))
        r_in = array('f', (-v for v in l_in))
        err_buf = io.StringIO()
        with redirect_stderr(err_buf):
            out_l, out_r = amix.apply_binaural_spatial(l_in, r_in, sr, 'right_close')
        self.assertIn('WARNING', err_buf.getvalue())
        rms_l = math.sqrt(sum(v * v for v in out_l) / n)
        rms_r = math.sqrt(sum(v * v for v in out_r) / n)
        self.assertGreater(rms_r, 0.25)
        self.assertGreater(rms_l, 0.10)

    def test_strict_spatial_validation_and_dry_run_reporting(self):
        with self.assertRaises(ValueError):
            amix.parse_spatial_spec('unknown_preset')
        with self.assertRaises(ValueError):
            amix.parse_spatial_spec({'pan_start': 0.5, 'typo_key': 1.0})
        with self.assertRaises(ValueError):
            amix.parse_spatial_spec({'pan_start': True})
        with self.assertRaises(ValueError):
            amix.parse_spatial_spec({'preset': 'right_close', 'proximity_eq': 1})

        # Single pan_start without pan_end or preset should stay static at pan_start
        cfg = amix.parse_spatial_spec({'pan_start': 0.75})
        self.assertEqual(cfg['pan_start'], 0.75)
        self.assertEqual(cfg['pan_end'], 0.75)

        # Idempotency check: re-parsing an already normalized spec must succeed and return identical values
        for preset_name in amix.SPATIAL_PRESETS:
            once = amix.parse_spatial_spec(preset_name)
            twice = amix.parse_spatial_spec(once)
            self.assertEqual(once, twice)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wav_path = root / 'u1.wav'
            se_path = root / 'se1.wav'
            wav_path.write_bytes(make_pcm16_wav_bytes(48000, 1, 0.2, 440.0, 0.4))
            se_path.write_bytes(make_pcm16_wav_bytes(48000, 1, 0.15, 800.0, 0.3))
            bad_plan = root / 'bad_plan.json'
            bad_plan.write_text(json.dumps({
                'utterances': [{'id': 't0010', 'file': str(wav_path), 'position': {'bad_key': 1}}],
            }), encoding='utf-8')
            with self.assertRaises(ValueError):
                amix.run_mix(bad_plan, None, dry_run=True)

            good_plan = root / 'good_plan.json'
            good_plan.write_text(json.dumps({
                'utterances': [
                    {
                        'id': 't0010',
                        'file': str(wav_path),
                        'position': 'right_close',
                        'insert_after': [
                            {'wav': str(se_path), 'category': 'foley', 'position': 'left_mid'},
                        ],
                    },
                    {
                        'id': 't0020',
                        'file': str(wav_path),
                        'position': {'preset': 'left_close', 'pan_start': -0.80},
                    },
                ],
            }), encoding='utf-8')
            dry_buf = io.StringIO()
            with redirect_stdout(dry_buf):
                rc = amix.run_mix(good_plan, None, dry_run=True)
            self.assertEqual(rc, 0)
            rep = json.loads(dry_buf.getvalue())
            self.assertEqual(
                rep['utterance_positions'],
                {'t0010': 'right_close', 't0020': {'preset': 'left_close', 'pan_start': -0.80}},
            )

            # Full non-dry-run mix path must also succeed without double-parse errors
            out_wav = root / 'spatial_mixed.wav'
            mix_buf = io.StringIO()
            with redirect_stdout(mix_buf):
                rc_full = amix.run_mix(good_plan, out_wav, dry_run=False)
            self.assertEqual(rc_full, 0)
            self.assertTrue(out_wav.is_file())

    def test_close_preset_applies_front_pinna_presence_and_micro_motion(self):
        sr = 48000
        # 1a. Default right_close (proximity_eq=False) preserves flat near-ear tonal balance (no coloration EQ)
        raw_1k = make_pcm16_wav_bytes(sr, 1, 0.2, 1000.0, 0.4)
        raw_3k2 = make_pcm16_wav_bytes(sr, 1, 0.2, 3200.0, 0.4)
        _, _, l1, r1, _ = amix.read_wav_bytes(raw_1k, '1k.wav')
        _, _, l3, r3, _ = amix.read_wav_bytes(raw_3k2, '3k2.wav')
        _, flat_r1 = amix.apply_binaural_spatial(l1, r1, sr, 'right_close')
        _, flat_r3 = amix.apply_binaural_spatial(l3, r3, sr, 'right_close')
        flat_rms_1k = math.sqrt(sum(v * v for v in flat_r1[400:]) / (len(flat_r1) - 400))
        flat_rms_3k2 = math.sqrt(sum(v * v for v in flat_r3[400:]) / (len(flat_r3) - 400))
        self.assertLess(abs(amix.lin_to_db(flat_rms_3k2) - amix.lin_to_db(flat_rms_1k)), 0.8)

        # 1b. Opt-in proximity_eq=True applies near-ear 3.2 kHz frontal pinna presence boost
        _, out_r1 = amix.apply_binaural_spatial(l1, r1, sr, {'preset': 'right_close', 'proximity_eq': True})
        _, out_r3 = amix.apply_binaural_spatial(l3, r3, sr, {'preset': 'right_close', 'proximity_eq': True})
        rms_1k = math.sqrt(sum(v * v for v in out_r1[400:]) / (len(out_r1) - 400))
        rms_3k2 = math.sqrt(sum(v * v for v in out_r3[400:]) / (len(out_r3) - 400))
        self.assertGreater(amix.lin_to_db(rms_3k2) - amix.lin_to_db(rms_1k), 1.5)

        # 2. Micro-motion gently modulates far/near ratio over 1.2s, while micro_motion=0.0 stays strictly static
        raw_long = make_pcm16_wav_bytes(sr, 1, 1.2, 600.0, 0.4)
        _, _, ll, rl, _ = amix.read_wav_bytes(raw_long, 'long.wav')
        ml, mr = amix.apply_binaural_spatial(ll, rl, sr, 'right_close')
        sl, sr_fixed = amix.apply_binaural_spatial(ll, rl, sr, {'preset': 'right_close', 'micro_motion': 0.0})

        def ild_db_in(l_ch: array, r_ch: array, slc: slice) -> float:
            rms_l = math.sqrt(sum(v * v for v in l_ch[slc]) / (slc.stop - slc.start))
            rms_r = math.sqrt(sum(v * v for v in r_ch[slc]) / (slc.stop - slc.start))
            return amix.lin_to_db(rms_r) - amix.lin_to_db(rms_l)

        w_start = slice(int(sr * 0.05), int(sr * 0.20))
        w_peak = slice(int(sr * 0.82), int(sr * 0.97))
        self.assertGreater(abs(ild_db_in(ml, mr, w_peak) - ild_db_in(ml, mr, w_start)), 0.30)
        self.assertLess(abs(ild_db_in(sl, sr_fixed, w_peak) - ild_db_in(sl, sr_fixed, w_start)), 0.01)

        # 3. Crossing pan=0 with high proximity ('move_right_to_left') has no step discontinuity
        raw_cross = make_pcm16_wav_bytes(sr, 1, 0.3, 3200.0, 0.4)
        _, _, lc, rc, _ = amix.read_wav_bytes(raw_cross, 'cross.wav')
        cl, cr = amix.apply_binaural_spatial(lc, rc, sr, 'move_right_to_left')
        mid = len(cl) // 2
        max_step_l = max(abs(cl[i] - cl[i - 1]) for i in range(mid - 200, mid + 200))
        max_step_r = max(abs(cr[i] - cr[i - 1]) for i in range(mid - 200, mid + 200))
        # Pure 3.2 kHz sine at amp ~0.55 has max natural sample-to-sample step ~ 0.55 * 2*pi*3200/48000 ≈ 0.23
        self.assertLess(max_step_l, 0.30)
        self.assertLess(max_step_r, 0.30)

    def test_twin_simultaneous_whispers_sync_frontier_and_headroom(self):
        sr = 48000
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Left speaker: 0.8s @ 400Hz; Right speaker: 0.3s @ 900Hz synced +100ms; Next speaker: 0.2s @ 600Hz
            (root / 'left.wav').write_bytes(make_pcm16_wav_bytes(sr, 1, 0.8, 400.0, 0.5))
            (root / 'right.wav').write_bytes(make_pcm16_wav_bytes(sr, 1, 0.3, 900.0, 0.5))
            (root / 'next.wav').write_bytes(make_pcm16_wav_bytes(sr, 1, 0.2, 600.0, 0.5))

            plan_path = root / 'twin_plan.json'
            plan_path.write_text(json.dumps({
                'target_tts_rms_db': -18.0,
                'simultaneous_tts_atten_db': -2.0,
                'utterances': [
                    {'id': 'u_left', 'file': 'left.wav', 'position': 'left_close', 'pause_after_ms': 200},
                    {
                        'id': 'u_right',
                        'file': 'right.wav',
                        'position': 'right_close',
                        'sync_with_id': 'u_left',
                        'start_offset_ms': 100,
                        'pause_after_ms': 200,
                    },
                    {'id': 'u_next', 'file': 'next.wav', 'position': 'center', 'pause_after_ms': 0},
                ],
            }), encoding='utf-8')

            # 1. Dry-run reports overlap and preserves frontier: max(0.8+0.2, 0.1+0.3+0.2) + 0.2 = 1.2s
            dry_buf = io.StringIO()
            with redirect_stdout(dry_buf):
                self.assertEqual(amix.run_mix(plan_path, None, dry_run=True), 0)
            dry_rep = json.loads(dry_buf.getvalue())
            self.assertAlmostEqual(dry_rep['total_duration_seconds'], 1.2, delta=0.01)
            self.assertEqual(len(dry_rep['utterance_overlaps']), 1)
            self.assertEqual(dry_rep['utterance_overlaps'][0]['id'], 'u_right')
            self.assertEqual(dry_rep['utterance_overlaps'][0]['overlaps_with'], 'u_left')

            # 2. Full render succeeds and places active signal in both L and R during overlap [0.15s..0.35s]
            out_wav = root / 'twin_out.wav'
            with redirect_stdout(io.StringIO()):
                self.assertEqual(amix.run_mix(plan_path, out_wav, dry_run=False), 0)
            _, _, out_l, out_r, _ = amix.read_wav_file(out_wav)
            ov_slice = slice(int(sr * 0.15), int(sr * 0.35))
            solo_slice = slice(int(sr * 0.55), int(sr * 0.75))
            rms_ov_l = math.sqrt(sum(v * v for v in out_l[ov_slice]) / (ov_slice.stop - ov_slice.start))
            rms_ov_r = math.sqrt(sum(v * v for v in out_r[ov_slice]) / (ov_slice.stop - ov_slice.start))
            rms_solo_l = math.sqrt(sum(v * v for v in out_l[solo_slice]) / (solo_slice.stop - solo_slice.start))
            rms_solo_r = math.sqrt(sum(v * v for v in out_r[solo_slice]) / (solo_slice.stop - solo_slice.start))
            # During overlap both ears are loud; during left solo (after right ended), left >> right
            self.assertGreater(rms_ov_l, 0.08)
            self.assertGreater(rms_ov_r, 0.08)
            self.assertGreater(rms_solo_l, rms_solo_r * 2.2)

            # 3. Invalid sync_with_id (forward or unknown reference) is rejected cleanly
            bad_sync = root / 'bad_sync.json'
            bad_sync.write_text(json.dumps({
                'utterances': [
                    {'id': 'u1', 'file': 'left.wav', 'sync_with_id': 'u2'},
                    {'id': 'u2', 'file': 'right.wav'},
                ],
            }), encoding='utf-8')
            with self.assertRaises(ValueError):
                amix.run_mix(bad_sync, None, dry_run=True)

    def test_v5_init_plan_from_irobuta_output_multipart_and_notes(self):
        sr = 48000
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_dir = root / 'run01'
            run_dir.mkdir()
            wav_bytes = make_pcm16_wav_bytes(sr, 1, 0.25, 440.0, 0.3)
            with zipfile.ZipFile(run_dir / 'segments.zip', 'w') as zf:
                zf.writestr('audio/t0010#1_aaaa1111bbbb_11112222.wav', wav_bytes)
                zf.writestr('audio/t0010#2_cccc3333dddd_33334444.wav', wav_bytes)
                zf.writestr('audio/t0020_eeee5555ffff_55556666.wav', wav_bytes)

            cli_plan = {
                'requests': [
                    {'id': 't0010#1', 'segment_id': 't0010', 'part_index': 1, 'part_count': 2, 'pause_after_ms': 0},
                    {'id': 't0010#2', 'segment_id': 't0010', 'part_index': 2, 'part_count': 2, 'pause_after_ms': 600},
                    {'id': 't0020', 'segment_id': 't0020', 'part_index': 1, 'part_count': 1, 'pause_after_ms': 0},
                ],
                'execution': {'leading_pause_ms': 100, 'trailing_pause_ms': 200},
            }
            (run_dir / 'plan.json').write_text(json.dumps(cli_plan), encoding='utf-8')
            scenario_path = root / 'scenario.json'
            scenario_path.write_text(json.dumps({
                'schema': 'IrobutaSchemaV5.0',
                'speakers': {'alice': {'name': 'アリス', 'kind': 'character'}},
                'segments': [
                    {
                        'id': 't0010',
                        'speaker_id': 'alice',
                        'text': '前半です。後半です。',
                        'tts_text': '前半です。後半です。',
                        'tts_parts': ['前半です。', '後半です。'],
                        'notes': ['[空間] right_close', '[効果音] 直後に衣擦れ音'],
                    },
                    {
                        'id': 't0020',
                        'speaker_id': 'alice',
                        'text': '続いて囁きます。',
                        'continuation': True,
                    },
                ],
            }), encoding='utf-8')

            plan_out = root / 'mix_plan.json'
            with redirect_stdout(io.StringIO()):
                rc = amix.init_plan(plan_out, run_dir, scenario_path)
            self.assertEqual(rc, 0)
            mix_doc = json.loads(plan_out.read_text(encoding='utf-8'))
            self.assertEqual([u['id'] for u in mix_doc['utterances']], ['t0010#1', 't0010#2', 't0020'])
            # Notes attached only on the final part of t0010
            self.assertNotIn('notes', mix_doc['utterances'][0])
            self.assertEqual(mix_doc['utterances'][1]['notes'], ['[空間] right_close', '[効果音] 直後に衣擦れ音'])
            self.assertEqual(mix_doc['leading_pause_ms'], 100)
            self.assertEqual(mix_doc['trailing_pause_ms'], 200)

            out_wav = root / 'mixed_v5.wav'
            with redirect_stdout(io.StringIO()):
                self.assertEqual(amix.run_mix(plan_out, out_wav, dry_run=True), 0)
                self.assertEqual(amix.run_mix(plan_out, out_wav, dry_run=False), 0)
            self.assertTrue(out_wav.is_file())

    def test_default_hpf_preserves_low_freq_se_and_explicit_hpf_warns_on_attenuation(self):
        sr = 48000
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Voice at 440Hz, low-frequency SE (40Hz) like clock thump / ear-cupping
            (root / 'voice.wav').write_bytes(make_pcm16_wav_bytes(sr, 1, 0.4, 440.0, 0.3))
            (root / 'low_se.wav').write_bytes(make_pcm16_wav_bytes(sr, 1, 0.5, 40.0, 0.2))

            # 1. Default (hpf_hz=0.0): no attenuation and no warning
            plan_default = root / 'plan_default.json'
            plan_default.write_text(json.dumps({
                'utterances': [{'id': 't1', 'file': 'voice.wav'}],
                'overlays': [{'wav': 'low_se.wav', 'category': 'ambience', 'start_id': 't1', 'end_id': 't1'}],
            }), encoding='utf-8')
            buf1 = io.StringIO()
            err1 = io.StringIO()
            with redirect_stdout(buf1), redirect_stderr(err1):
                self.assertEqual(amix.run_mix(plan_default, None, dry_run=True), 0)
            rep1 = json.loads(buf1.getvalue())
            tr1 = rep1['tracks'][0]
            self.assertEqual(tr1['hpf_hz'], 0.0)
            self.assertEqual(tr1['source_raw_active_rms_db'], tr1['source_active_rms_db'])
            self.assertNotIn('warnings', rep1)
            self.assertEqual(err1.getvalue(), '')

            # 2. Explicit hpf_hz=120.0 on 40Hz signal: >=6dB attenuation triggers warning in JSON and stderr
            plan_hpf = root / 'plan_hpf.json'
            plan_hpf.write_text(json.dumps({
                'utterances': [{'id': 't1', 'file': 'voice.wav'}],
                'overlays': [
                    {'wav': 'low_se.wav', 'category': 'ambience', 'start_id': 't1', 'end_id': 't1', 'hpf_hz': 120.0}
                ],
            }), encoding='utf-8')
            buf2 = io.StringIO()
            err2 = io.StringIO()
            with redirect_stdout(buf2), redirect_stderr(err2):
                self.assertEqual(amix.run_mix(plan_hpf, None, dry_run=True), 0)
            rep2 = json.loads(buf2.getvalue())
            tr2 = rep2['tracks'][0]
            self.assertEqual(tr2['hpf_hz'], 120.0)
            self.assertGreaterEqual(tr2['hpf_attenuation_db'], 6.0)
            self.assertGreater(tr2['source_raw_active_rms_db'], tr2['source_active_rms_db'] + 6.0)
            self.assertIn('hpf_warning', tr2)
            self.assertEqual(len(rep2['warnings']), 1)
            self.assertIn('WARNING:', err2.getvalue())

    def test_inspect_timeline_energy_and_binaural_single_ear_balance(self):
        sr = 48000
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 12s stereo WAV: 0-5s silent, 5-10s right-ear-only 600Hz tone, 10-12s silent
            n_total = sr * 12
            buf = io.BytesIO()
            with wave.open(buf, 'wb') as w:
                w.setnchannels(2)
                w.setsampwidth(2)
                w.setframerate(sr)
                frames = bytearray()
                for i in range(n_total):
                    if sr * 5 <= i < sr * 10:
                        rv = int(round(math.sin(2.0 * math.pi * 600.0 * i / sr) * 0.4 * 32767.0))
                    else:
                        rv = 0
                    frames += struct.pack('<hh', 0, rv)
                w.writeframes(bytes(frames))
            se_path = root / 'ear_r.wav'
            se_path.write_bytes(buf.getvalue())

            out_buf = io.StringIO()
            with redirect_stdout(out_buf):
                rc = amix.main(['--inspect', str(se_path), '--inspect-chunk-sec', '5'])
            self.assertEqual(rc, 0)
            text = out_buf.getvalue()
            self.assertIn('L/Rバランス', text)
            self.assertIn('アクティブ区間目安', text)
            self.assertIn('5.0s-10.0s', text)
            self.assertIn('エネルギー分布 (5秒刻み・両ch合算RMS)', text)

    def test_se_track_validation_rejects_unknown_category_invalid_hpf_and_bad_chunk(self):
        sr = 48000
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            voice = root / 'v.wav'
            se = root / 's.wav'
            voice.write_bytes(make_pcm16_wav_bytes(sr, 1, 0.2, 440.0, 0.3))
            se.write_bytes(make_pcm16_wav_bytes(sr, 1, 0.2, 440.0, 0.2))

            # Unknown category must raise ValueError (not KeyError) for both insert_after and overlays
            for bad_doc in (
                {'utterances': [{'id': 't1', 'file': 'v.wav', 'insert_after': [{'wav': 's.wav', 'category': 'sfx'}]}]},
                {'utterances': [{'id': 't1', 'file': 'v.wav'}], 'overlays': [{'wav': 's.wav', 'category': 'sfx'}]},
            ):
                p = root / 'bad_cat.json'
                p.write_text(json.dumps(bad_doc), encoding='utf-8')
                with self.assertRaises(ValueError):
                    amix.run_mix(p, None, dry_run=True)

            # Invalid hpf_hz (negative / bool) must raise ValueError
            for bad_hpf in (-10.0, True):
                p = root / 'bad_hpf.json'
                p.write_text(json.dumps({
                    'utterances': [{'id': 't1', 'file': 'v.wav'}],
                    'overlays': [{'wav': 's.wav', 'category': 'ambience', 'hpf_hz': bad_hpf}],
                }), encoding='utf-8')
                with self.assertRaises(ValueError):
                    amix.run_mix(p, None, dry_run=True)

            # Invalid chunk_seconds for measure_timeline_rms must raise ValueError
            _, _, l_ch, r_ch, _ = amix.read_wav_file(se)
            for bad_chunk in (0.0, -1.0, float('nan'), float('inf'), True):
                with self.assertRaises(ValueError):
                    amix.measure_timeline_rms(l_ch, r_ch, sr, chunk_seconds=bad_chunk)

    def test_loop_crossfade_ducking_interpolation_and_nonloop_tail_fade(self):
        sr = 48000
        # 1. Loop crossfade: linear ramp from +0.5 down to -0.5 would create a 1.0 step click without xfade
        src_len = int(sr * 0.5)
        ramp = array('f', (0.5 - (i / (src_len - 1)) for i in range(src_len)))
        bl, br = amix.fill_looped_buffer(ramp, ramp, int(sr * 1.4), sr, xfade_ms=60)
        max_step = max(abs(bl[i] - bl[i - 1]) for i in range(1, len(bl)))
        self.assertLess(max_step, 0.002)
        self.assertEqual(len(bl), int(sr * 1.4))
        self.assertEqual(len(br), int(sr * 1.4))

        # 2. Ducking envelope must interpolate smoothly across 10ms (480-sample) boundaries
        #    and short non-looping overlay must fade out cleanly at its actual end (0.2s < 0.8s span)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Silent voice region (0.4s) + loud voice region (0.4s) so ducking engages at 0.4s
            silent_v = make_pcm16_wav_bytes(sr, 1, 0.4, 440.0, 0.0001)
            tone_amb = make_pcm16_wav_bytes(sr, 1, 0.2, 100.0, 0.3)
            (root / 'v1.wav').write_bytes(silent_v)
            (root / 'v2.wav').write_bytes(silent_v)
            (root / 'short_ov.wav').write_bytes(tone_amb)

            # Check non-loop short overlay ends smoothly at 0.2s (no abrupt jump at frame 9600)
            p_short = root / 'p_short.json'
            p_short.write_text(json.dumps({
                'tts_gain_db': -40.0,
                'utterances': [
                    {'id': 't1', 'file': 'v1.wav', 'pause_after_ms': 0},
                    {'id': 't2', 'file': 'v2.wav', 'pause_after_ms': 0},
                ],
                'overlays': [
                    {
                        'wav': 'short_ov.wav',
                        'category': 'ambience',
                        'start_id': 't1',
                        'end_id': 't2',
                        'loop': False,
                        'duck_db': -6.0,
                        'fade_in_ms': 30,
                        'fade_out_ms': 50,
                    }
                ],
            }), encoding='utf-8')
            out_wav = root / 'short_mixed.wav'
            with redirect_stdout(io.StringIO()):
                self.assertEqual(amix.run_mix(p_short, out_wav, dry_run=False), 0)
            _, _, ol, _, _ = amix.read_wav_file(out_wav)
            seam = int(sr * 0.2)
            # Around 0.2s end of short_ov.wav, signal must have faded smoothly near 0
            tail_max = max(abs(ol[k]) for k in range(seam - 20, seam + 20))
            self.assertLess(tail_max, 0.01)

    def test_init_plan_auto_applies_spatial_from_notes(self):
        self.assertEqual(amix.extract_spatial_from_notes(['[空間] right_close', '[効果音] テスト']), 'right_close')
        self.assertIsNone(amix.extract_spatial_from_notes(['[空間] unknown_preset']))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_dir = root / 'run01'
            run_dir.mkdir()
            wav_bytes = make_pcm16_wav_bytes(48000, 1, 0.1, 440.0, 0.3)
            with zipfile.ZipFile(run_dir / 'segments.zip', 'w') as zf:
                zf.writestr('audio/t0010_p01_aaaa_bbbb.wav', wav_bytes)
                zf.writestr('audio/t0010_p02_cccc_dddd.wav', wav_bytes)
                zf.writestr('audio/t0020_eeee_ffff.wav', wav_bytes)
            (run_dir / 'plan.json').write_text(json.dumps({
                'requests': [
                    {'id': 't0010_p01', 'segment_id': 't0010', 'part_index': 1, 'part_count': 2, 'pause_after_ms': 0},
                    {'id': 't0010_p02', 'segment_id': 't0010', 'part_index': 2, 'part_count': 2, 'pause_after_ms': 400},
                    {'id': 't0020', 'segment_id': 't0020', 'part_index': 1, 'part_count': 1, 'pause_after_ms': 280},
                ],
                'execution': {'leading_pause_ms': 0, 'trailing_pause_ms': 0},
            }), encoding='utf-8')
            sc_path = root / 'scenario.json'
            sc_path.write_text(json.dumps({
                'schema': 'IrobutaSchemaV5.0',
                'segments': [
                    {'id': 't0010', 'notes': ['[空間] right_close', '[効果音] テスト']},
                    {'id': 't0020', 'notes': ['[空間] invalid_name']},
                ],
            }), encoding='utf-8')
            plan_out = root / 'mix_plan.json'
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = amix.init_plan(plan_out, run_dir, sc_path)
            self.assertEqual(rc, 0)
            self.assertIn('2 spatial positions auto-applied', buf.getvalue())
            doc = json.loads(plan_out.read_text(encoding='utf-8'))
            self.assertEqual(doc['utterances'][0].get('position'), 'right_close')
            self.assertEqual(doc['utterances'][1].get('position'), 'right_close')
            self.assertNotIn('position', doc['utterances'][2])

    def test_partial_wav_read_and_fast_dry_run_for_44k_se(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tts_wav = root / 'tts.wav'
            se_44k = root / 'se44k.wav'
            tts_wav.write_bytes(make_pcm16_wav_bytes(48000, 1, 0.3, 440.0, 0.3))
            se_44k.write_bytes(make_pcm16_wav_bytes(44100, 2, 2.0, 660.0, 0.25))

            sr, ch, pl, pr, _ = amix.read_wav_file(se_44k, start_sec=0.5, end_sec=1.0)
            self.assertEqual(sr, 44100)
            self.assertEqual(ch, 2)
            self.assertAlmostEqual(len(pl) / sr, 0.5, places=2)

            plan = root / 'plan.json'
            plan.write_text(json.dumps({
                'utterances': [
                    {
                        'id': 't1',
                        'file': 'tts.wav',
                        'insert_after': [
                            {'wav': 'se44k.wav', 'category': 'action', 'trim_start_ms': 400, 'trim_end_ms': 900},
                        ],
                    }
                ],
                'overlays': [
                    {'wav': 'se44k.wav', 'category': 'ambience', 'start_id': 't1', 'end_id': 't1'},
                ],
            }), encoding='utf-8')
            dry_buf = io.StringIO()
            with redirect_stdout(dry_buf):
                rc_dry = amix.run_mix(plan, None, dry_run=True, use_ffmpeg=False)
            self.assertEqual(rc_dry, 0)
            rep_dry = json.loads(dry_buf.getvalue())
            self.assertIn('dry-run native 44100Hz', rep_dry['tracks'][0]['format'])

            out_wav = root / 'mixed.wav'
            mix_buf = io.StringIO()
            with redirect_stdout(mix_buf):
                rc_mix = amix.run_mix(plan, out_wav, dry_run=False, use_ffmpeg=False)
            self.assertEqual(rc_mix, 0)
            rep_mix = json.loads(mix_buf.getvalue().splitlines()[0] if False else mix_buf.getvalue().rsplit('\nMIX_READY', 1)[0])
            self.assertAlmostEqual(rep_dry['total_duration_seconds'], rep_mix['total_duration_seconds'], places=2)

    def test_short_reverb_presets_validation_and_bath_tail(self):
        for name in amix.REVERB_PRESETS:
            once = amix.parse_reverb_spec(name)
            self.assertEqual(once, amix.parse_reverb_spec(once))
        with self.assertRaises(ValueError):
            amix.parse_reverb_spec('unknown_reverb')
        with self.assertRaises(ValueError):
            amix.parse_reverb_spec({'preset': 'bath', 'wet': 0.9})
        with self.assertRaises(ValueError):
            amix.parse_reverb_spec({'bad_key': 1})

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sr = 48000
            tts_wav = root / 'burst.wav'
            tts_wav.write_bytes(make_pcm16_wav_bytes(sr, 1, 0.2, 500.0, 0.4))
            plan = root / 'rev_plan.json'
            plan.write_text(json.dumps({
                'reverb': 'bath',
                'trailing_pause_ms': 600,
                'utterances': [{'id': 't1', 'file': 'burst.wav'}],
            }), encoding='utf-8')
            dry_buf = io.StringIO()
            with redirect_stdout(dry_buf):
                self.assertEqual(amix.run_mix(plan, None, dry_run=True), 0)
            self.assertEqual(json.loads(dry_buf.getvalue())['reverb'], 'bath')

            out_wav = root / 'bath_out.wav'
            with redirect_stdout(io.StringIO()):
                self.assertEqual(amix.run_mix(plan, out_wav, dry_run=False), 0)
            _, _, ol, or_, _ = amix.read_wav_file(out_wav)
            # In the trailing silence (0.25s..0.45s), bath reverb must produce audible decaying tail
            tail_rms = math.sqrt(sum(ol[i] * ol[i] for i in range(int(sr * 0.25), int(sr * 0.45))) / int(sr * 0.20))
            self.assertGreater(tail_rms, 0.002)


if __name__ == '__main__':
    unittest.main()
