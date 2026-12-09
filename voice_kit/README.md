# IroButa v5 参照音声作成キット（声づくりガイド）

本編をクローン音声（`voiceMode: "clone"`）で安定生成するための**参照音声WAV**と **v5 生成設定JSON（`settings.json`）** を、AIとの対話とCLIで作成するキットです。

`Irodori-TTS-v5-Small` では **声質説明（`voice_caption`）** と **話し方説明（`style_caption`）** が分離されており、かつ短尺参照音声からのクローン安定性も向上しているため、数秒〜10秒前後の試作WAVを1本採用するだけで全編・複数シチュエーションにわたって同一キャラクターの声を安定再現できます。

---

## 全体の流れ（3ステップ）

```text
Step 1: AIと対話して「声質 (voice_caption)」「標準話し方 (style_caption)」「試聴セリフ」を決める（または定番カタログ12選から選ぶ）
  ↓
Step 2: 1コマンドでシード違いのサンプル音声を5パターン生成する（candidate_01_seed101.wav ...）
  ↓
Step 3: 聴き比べて選んだWAVを works/my_book/voices/<id>.wav に採用し、v5 settings.json を書き出す
```

---

## Step 1：AIと対話して声のイメージを決める

[対話型・声づくりプロンプト（`VOICE_PROMPT.md`）](VOICE_PROMPT.md) を使用します。

### 定番ボイスカタログ（12種・v5分離版）

```bash
python3 voice_kit/irobuta_voice_kit.py --list-presets
```

各プリセットは `voice_caption`（声質）と `style_caption`（標準話し方）にあらかじめ分離されています（`female_narrator`, `male_narrator`, `bright_heroine`, `gentle_girl`, `whisper_sister`, `cool_youth`, `energetic_boy`, `veteran_butler`, `warm_mother`, `calm_scholar`, `cheerful_friend`, `stern_commander`）。

---

## Step 2：シード違いのサンプル音声を一括生成する

```bash
# まず dry-run で v5 プランナの検証を実行（GPU不使用）
python3 voice_kit/irobuta_voice_kit.py \
  --voice-caption "落ち着いた明瞭な声の成人女性。やや低めの音域で澄んだ響きがある。" \
  --style-caption "ゆったりと丁寧に話す、穏やかで耳に近い距離感。" \
  --text "窓の外では静かに雨が降り続いていた。「ねえ、これからどこへ向かうつもりなの？」落ち着いた声が、静かな部屋に柔らかく響く。" \
  --seeds 101,202,303,404,505 \
  --dry-run

# Colab T4 GPU で5パターンを一括生成（完了後に自動停止）
python3 voice_kit/irobuta_voice_kit.py \
  --preset whisper_sister \
  --seeds 101,202,303,404,505 \
  --out outputs/voice_try01 \
  --new --gpu T4
```

- 続けて同じセッションで別案を試す場合は `--keep-session` を付けて生成し、次回は `--skip-prepare --job-prefix try02` で新しい `--out` を指定します。

---

## Step 3：気に入った声を本番用（`works/my_book/`）に採用する

### 一人朗読（`reading: "shared"`）の場合
```bash
python3 voice_kit/irobuta_voice_kit.py \
  --from-out outputs/voice_try01 \
  --adopt 303 \
  --save-to works/my_book/voices/narrator.wav \
  --write-settings works/my_book/settings.json
```

### 複数人朗読の話者（`reading: "cast"`）として登録する場合
`--speaker-id` を指定すると、`speakerVoices` と `voices` をその話者ID向けに構成した `settings.json` を書き出します。

```bash
python3 voice_kit/irobuta_voice_kit.py \
  --from-out outputs/voice_try01 \
  --adopt 303 \
  --speaker-id alice \
  --save-to works/my_book/voices/alice.wav \
  --write-settings works/my_book/settings.json
```
