# IroButa v5 参照音声作成キット（声づくりガイド）

本編をクローン音声（`voiceMode: "clone"`）で安定生成するための**参照音声WAV**と **v5 生成設定JSON（`settings.json`）** を、AIとの対話とCLIで作成するキットです。

`Irodori-TTS-v5-Small` では **声質説明（`voice_caption`）** と **話し方説明（`style_caption`）** が分離されており、かつ短尺参照音声からのクローン安定性も向上しているため、数秒〜10秒前後の試作WAVを1本採用するだけで全編・複数シチュエーションにわたって同一キャラクターの声を安定再現できます。

---

## 全体の流れ（4ステップ）

```text
Step 1: AIと対話して「声質 (voice_caption)」「標準話し方 (style_caption)」「試聴セリフ」を決める（または定番カタログ12選から選ぶ）
  ↓
Step 2: 1コマンドでシード違いのサンプル音声を5パターン生成する（candidate_01_seed101.wav ...）
  ↓
Step 3: 声質チェッカー（irobuta_voice_check.py）で帯域・歯擦音・非推奨タグを診断し、上位候補を聴き比べる
  ↓
Step 4: 選んだWAVを works/my_book/voices/<id>.wav に採用し、v5 settings.json を書き出す
```

> **向いている声質・タグ使い分けの詳しい解説**  
> クローンに向く声質／向かない声質の傾向、`<whisper>`・`<forceful>`・`<emphasis>` などの注意点と安全な代替タグについては **[声質適性・タグ使い分けガイド（`VOICE_GUIDE.md`）](VOICE_GUIDE.md)** を参照してください。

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

## Step 3：声質チェッカーで候補を診断・比較する（推奨・GPU不要）

生成した候補フォルダ（または手持ちの参照 WAV）を `irobuta_voice_check.py` にかけると、**実効帯域（14kHz / 8–10kHz / 4kHz）・歯擦音・スペクトル重心・息ノイズ・F0** を解析し、クローン適性グレード（`A / B / C`）と **その声に対するおすすめタグ／非推奨タグ・代替タグ** を表示します（Python 3.10+ 標準ライブラリのみ）。

```bash
# 生成した候補フォルダを一括診断・推奨順ランキング表示
python3 voice_kit/irobuta_voice_check.py outputs/voice_try01

# 手持ちの参照 WAV を 1 本だけ診断
python3 voice_kit/irobuta_voice_check.py works/my_book/voices/narrator.wav

# 自動化・エージェント連携向けに JSON 出力
python3 voice_kit/irobuta_voice_check.py outputs/voice_try01 --json
```

判定基準やタグの使い分けの背景は **[声質適性・タグ使い分けガイド（`VOICE_GUIDE.md`）](VOICE_GUIDE.md)** を参照してください。

---

## Step 4：気に入った声を本番用（`works/my_book/`）に採用する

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
