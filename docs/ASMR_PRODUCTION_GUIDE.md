# IroButa v5 ASMR音声・バイノーラル脚本制作ガイド

[`Aratako/Irodori-TTS-v5-Small`](https://huggingface.co/Aratako/Irodori-TTS-v5-Small) の強化された囁き・呼吸制御（`<whisper>` / `<soft>` / `[soft sigh]` / `[soft inhale]` / `style_caption` / `continuation`）と、`audio_mix/irodori_mix.py` のバイノーラル空間化機能を組み合わせ、耳元で語りかけられる臨場感のある **ASMR・シチュエーションボイス／ツインASMR** を制作する実践ガイドです。

---

## 1. 通常の朗読とASMRボイスの違い

| 要素 | 通常の朗読・ボイスドラマ | ASMR・シチュエーションボイス |
|---|---|---|
| **聞き手の立場** | 物語を外から聴く「観客」 | その場に居合わせる「当事者（一人称視点）」 |
| **声の配置** | 原則センター固定（`center`） | 距離と左右位置が変化する（`right_close`, `move_center_to_right` 等） |
| **発話間の「間」** | テンポ重視（`250 〜 400 ms`） | 余韻と呼吸重視（**`600 〜 1500 ms`**） |
| **基準音量（RMS）** | はっきり聴かせる（`-18 dBFS` 前後） | 静けさと吐息を活かす（**`-20 〜 -22 dBFS`** 前後） |
| **表現の手段** | 地の文 ＋ 標準スタイル | **SE・環境音 ＋ `style` ＋ `<whisper>` / `<soft>` ＋ 位置移動** |

---

## 2. 声の準備（クローン元WAVと v5 `settings.json`）

ASMRらしさの大部分は、空間加工の前の**元音声の声質（吐息量・近接感・落ち着き）**で決まります。

1. **参照音声WAV（`voices/`）の準備**  
   張った朗読声ではなく、息成分が多く柔らかい近距離ボイスを用意します。[参照音声作成キット（`voice_kit/`）](../voice_kit/README.md) を使う場合は、`--preset whisper_sister` や `--preset gentle_girl` をベースに試作するのが有効です。
   - **v5 クローン精度の向上**：`v5-Small` では短尺参照音声からのクローン安定性が大きく向上しています（最大120秒、約30秒で飽和。6〜10秒のクリアなサンプルでも高精度）。
2. **`settings.json` の基本設定**  
   v5 では `voice_caption`（声質）と `style_caption`（話し方）が独立しているため、クローン生成時（`voiceMode: "clone"`）も **`style: true`** を有効にしておけば、参照音声の声色を保ったまま各発話の `style`（耳元の囁き、からかい等）だけを自在に切り替えられます。
   ```json
   {
     "title": "作品タイトル",
     "reading": "cast",
     "voiceMode": "clone",
     "speakerVoices": {"alice": "alice"},
     "voices": {"alice": "voices/alice.wav"},
     "baseVoiceCaption": "柔らかく息遣いの近い大人の女性の声。",
     "style": true,
     "continuationMode": "off",
     "ttsModel": "Aratako/Irodori-TTS-v5-Small",
     "seed": 314,
     "steps": 40,
     "pause": 0.65
   }
   ```
   - `voiceMode: "design"`（参照WAVなし）で制作する場合は、`speakers.<id>.voice_caption` に声質（年代・声高・澄み具合・息の多さ）、`default_style` に標準距離感とテンポを書きます。

---

## 3. ASMR脚本（`IrobutaSchemaV5.0`）制作の5つの鉄則

### ① 地の文を排し、「二人称の語りかけ＋生活音」で構成する
「彼女はベッドの右へ歩いた」と説明せず、**セリフ＋スリッパの足音SE＋衣擦れSE＋声の定位移動（`move_center_to_right`）** で体感させます。一人芝居なら `speakers` は1人で十分です。

### ② 「距離と声質のコントラスト」を設計する
最初から最後まで耳元 `<whisper>` だと耳が慣れてトリガーが弱まります。
- **導入**：扉越しや少し離れた位置（`far_center` / `right_mid`）＋ 通常発声または `<soft>`。
- **接近**：`move_center_to_right` や衣擦れSEで距離を詰める。
- **見せ場（トリガー）**：甘やかす一言や秘密の囁きだけを **`right_close` / `left_close`** ＋ **`<whisper>...</whisper>`** と控えめな `style` へ落とす。

### ③ 発話長とタグの配置バランス
- v5 は組込みの `DurationPredictor` により **6〜120文字**（ASMRでは **15〜55文字** 目安）で安定した尺を生成します。読点（`、`）や `[pause]` を適度に使い、発話終わりには `pause_after_ms: 600`〜`1500` で呼吸の余白を作ります。
- **v5 英語タグ（1発話あたり1〜3個まで）**：
  - スコープタグ：`<whisper>...</whisper>`（吐息混じりの囁き）、`<soft>...</soft>`（優しい小声）、`<slow>...</slow>`（余韻を残す遅めの語り）、`<emphasis>...</emphasis>`（耳元での強調）。
  - インラインタグ：`[soft inhale]`（言葉の前の優しい息吸い）、`[soft sigh]`（安堵のため息）、`[soft breathy giggle]`（吐息混じりの微笑）、`[pause]`（文中の短い間）、`[gentle, teasing]`（局所的な優しいからかい）。
  - ⚠️ single `[...]` 内には必ず英語（ASCII）のみ記述し、全角文字を入れないでください。

### ④ `continuation: true`（Preceding Audio）は原則使用しない（実験的機能）
> **⚠️ 実機検証所見（`docs/REVIEW_20261208_alice.md`）**：`Irodori-TTS-v5-Small` で `continuation: true` を用いると継ぎ目に長い無音が入り、語尾が途切れるリスクが確認されています（特に短めの発話）。ASMR であっても **`continuationMode: "off"`（既定）で独立生成し、`voiceMode: "clone"` ＋ `style` ＋ `<whisper>` / `<soft>` ＋ `audio_mix` のクロスフェード/ポーズ設計で繋ぐ** 方が音質・完走率ともに安定します。

（将来バージョン等で実験的に利用する場合は `settings.json` で `"continuationMode": "marked"` を明示し、該当発話の前段無指定ポーズが `0ms` 抑制される点に注意して必ず全発話を試聴してください。）

### ⑤ `notes` に空間配置とSE設計メモを残す
`notes` は TTS には渡されず、`irodori_mix.py --init-plan` 実行時に `mix_plan.json` へ自動転記されます。

```json
{
  "id": "t0030",
  "speaker_id": "alice",
  "text": "あと五分だけ、なんておっしゃってもダメですわ。ほら、目を覚ましてくださいませ。",
  "tts_text": "[soft inhale][gentle, teasing]あと五分だけ、[pause]<whisper>なんておっしゃってもダメですわ。</whisper>[soft breathy giggle]ほら、目を覚ましてくださいませ。",
  "style": "右耳のすぐそばで、吐息を多く含ませて優しくからかうように囁く。",
  "pause_after_ms": 900,
  "notes": [
    "[空間] right_close（右耳元で囁き）",
    "[効果音] 直後に布団の衣擦れ音（foley）"
  ]
}
```

### チャットAIへのASMR依頼コピペ（[02_CHAT_PROMPT.md](../prompts/02_CHAT_PROMPT.md) 用）
[prompts/02_CHAT_PROMPT.md](../prompts/02_CHAT_PROMPT.md) の【ユーザー指定欄】に以下を指定します：

```text
朗読形式（必須）：ASMR（地の文なしの二人称シチュエーションボイス）
演出・声・タグ密度の方針（任意）：バイノーラルASMR向け。1発話は15〜55文字程度、pause_after_ms は600〜1200ms中心。導入→接近→耳元囁きの緩急を付け、囁き山場では style と <whisper> / <soft> / [soft inhale] / [soft sigh] / [soft breathy giggle] / [pause] を1発話1〜3個に絞って配置する。continuation は使用しない（通常独立生成）。各発話の notes に推奨空間配置（["[空間] right_close"] 等）とSEメモを記載すること。
```

---

## 4. `audio_mix/irodori_mix.py` によるASMRミキシング

### Step 1：CLI で音声生成・回収
```bash
python3 cli/irobuta_generate.py \
  --scenario works/my_asmr/scenario.json \
  --settings works/my_asmr/settings.json \
  --session asmr-sess --job run01 --out works/my_asmr/run01 \
  --new --gpu T4 --stop-after-download
```

### Step 2：`mix_plan.json` のひな形生成
```bash
python3 audio_mix/irodori_mix.py \
  --init-plan works/my_asmr/mix_plan.json \
  --run-dir works/my_asmr/run01 \
  --scenario works/my_asmr/scenario.json
```

### Step 3：`target_tts_rms_db` と `position` の指定
`mix_plan.json` を開き、ASMR向けに全体の声基準音量を `-20.0`〜`-22.0 dB` へ控えめに調整し、各発話・モノラルSEに `position` を割り当てます（詳細は [audio_mix/README.md](../audio_mix/README.md)）。

### 利用できる空間プリセット一覧（`position`）

| プリセット名 | 動き・位置 | 内部処理の要点 |
|---|---|---|
| `center` | 正面中央（既定） | 無加工（L=R） |
| `far_center` | 離れた正面・扉越し | `-4.5 dB` 減衰 ＋ 4.2kHz 1次ローパス |
| `left_mid` / `right_mid` | 左斜め前 ／ 右斜め前（会話距離） | 中程度 ITD・等パワー ILD・遠耳 1 次頭部陰影 LPF・極微初期反射（`proximity: 0.40`） |
| `left_close` / `right_close` | **左耳元 ／ 右耳元（極近接）** | `pan: ±0.82` ＋ 強 ILD・遠耳 1 次頭部陰影 LPF（1.6kHz）・極微初期反射・呼吸レベルの微小揺らぎ（近接 EQ は既定オフ） |
| `move_center_to_right` / `move_center_to_left` | 正面 → 右 ／ 左へ移動 | cos イージングによる等パワー連続定位移動 |
| `move_right_to_left` / `move_left_to_right` | 右耳元 ↔ 左耳元へ横断 | 正面を経由して音量膨張や位相段差なく反対耳へ移動 |

※ Irodori-TTS v5 の `<whisper>` / `<soft>` はモデル自身が近接低域と吐息高域を生成するため、既定のバイノーラル処理は**声色を変えない純粋な空間定位（ITD・ILD・遠耳頭部陰影 LPF・極微初期反射・微小揺らぎ）**に徹しています。通常発話へ後から擬似近接 EQ（180Hz / 3.2kHz / 9.5kHz / 7.4kHz）を重ねたい場合のみ、`{"preset": "right_close", "proximity_eq": true}` のように明示指定してください。  
※ バイノーラル収録済み2ch SEには原則 `"position"` を付けません（元の2ch立体音響を保持）。1chモノラルSE（ノックや衣擦れ）に `"position"` を指定できます。時計秒針やオルゴールなど揺らぎを止めたい場合はオブジェクト指定で `"micro_motion": 0.0` を併用します。

### Step 4：事前確認（`--dry-run`）＆ ステレオWAV書き出し
```bash
python3 audio_mix/irodori_mix.py --plan works/my_asmr/mix_plan.json --dry-run
python3 audio_mix/irodori_mix.py --plan works/my_asmr/mix_plan.json --out works/my_asmr/result_asmr.wav
```

---

## 5. 2人同時・時間差の耳元囁き（ツインASMR）

左右の耳から2人が同時／スタッガー配置で囁きかける演出は、`mix_plan.json` の **`"sync_with_id"`** と **`"start_offset_ms"`** で組めます。

- **スタッガー配置（200〜500ms差）**：別々のセリフは `0ms` 同時よりも `300〜450ms` ずらすと明瞭度が保たれます（完全同時は「おやすみなさい」等のユニゾンに限定）。
- **自動保護機能**：重なり区間では `simultaneous_tts_atten_db`（既定 `-2.0 dB`）の滑らかな減衰と、発話ごとのゴールデンアングル位相ずらし（`micro_motion` 同調防止）が自動適用されます。
- 後続の通常発話は、重なり合う両者の発話とポーズが**両方終わる位置**（`sequential_frontier`）から安全に開始されます。
