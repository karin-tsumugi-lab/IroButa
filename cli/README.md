# IroButa CLI 朗読・ASMR音声生成ガイド

`IrobutaSchemaV5.0` シナリオJSONと生成設定JSON（`settings.json`）から、Google Colab GPU 上の [`Aratako/Irodori-TTS-v5-Small`](https://huggingface.co/Aratako/Irodori-TTS-v5-Small) で音声を連続生成し、ローカルへ回収・結合検証を行う公式CLI（`cli/irobuta_generate.py`）のガイドです。

- ホスト側は **Python 3 標準ライブラリのみ** で動作します（重いML依存・PyTorch・DACVAE はすべて Colab GPU ランタイム側へ隔離）。
- Colab CLI の認証・利用時は [docs/COLAB_USAGE.md](../docs/COLAB_USAGE.md) を遵守してください。ローカルGPUへ移植したい場合は [docs/LOCAL_GPU_PORTING.md](../docs/LOCAL_GPU_PORTING.md) を参照してください。

---

## 1. 事前準備

- WSL2 Ubuntu / Linux（ホスト Python 3.10+）
- 認証済み **[Google Colab CLI](https://github.com/googlecolab/google-colab-cli) `v0.7.5` 専用**
  - ⚠️ **`0.8.0` 以降は仕様・出力形式変更のため動作しません。** `colab update` は実行せず、[GitHub Releases](https://github.com/googlecolab/google-colab-cli/releases/tag/v0.7.5) の `v0.7.5` を使用してください（更新通知を抑止するには `~/.config/colab-cli/settings.json` で `"enable_update_check": false` を設定）。なお `0.7.5` は `colab --version` 非対応のため、`colab --help` または `colab sessions` で動作確認してください。
  - 新しいシェルでは `colab` が PATH に通っていない場合があるため、`command -v colab` で確認し、別パスのバイナリを使う場合は環境変数 `IROBUTA_COLAB_BIN`（後方互換で `YOMIBUTA_COLAB_BIN` も受理）で指定してください。
- シナリオJSON（`scenario.json`、`schema: "IrobutaSchemaV5.0"`）
- 生成設定JSON（`settings.json`）
- クローンを使用する場合は許諾済みの参照音声WAV（新規作成する場合は [voice_kit/](../voice_kit/README.md) を利用）

※ 以下のコマンドはすべてリポジトリルートから実行する前提です。

---

## 2. 生成設定JSON（`settings.json`）の書式

参照音声WAVの相対パスは **`settings.json` があるディレクトリ** 基準で解決されます。

### パターンA：一人朗読（共通参照WAV）
```json
{
  "title": "作品名",
  "voiceMode": "clone",
  "reading": "shared",
  "voices": {"voice_a": "voices/narrator.wav"},
  "baseVoiceCaption": "落ち着いた明瞭な声の成人女性。やや低めで聞き取りやすい。",
  "style": true,
  "continuationMode": "off",
  "ttsModel": "Aratako/Irodori-TTS-v5-Small",
  "seed": 314,
  "steps": 40,
  "pause": 0.28
}
```

### パターンB：複数人朗読（話者ごとの声割り当て / `"design"` 混在可）
```json
{
  "title": "作品名",
  "voiceMode": "clone",
  "reading": "cast",
  "speakerVoices": {
    "narrator": "narrator",
    "alice": "alice",
    "guest": "design"
  },
  "voices": {
    "narrator": "voices/narrator.wav",
    "alice": "voices/alice.wav"
  },
  "baseVoiceCaption": "自然で聞き取りやすい日本語の朗読。",
  "style": true,
  "continuationMode": "off",
  "ttsModel": "Aratako/Irodori-TTS-v5-Small",
  "seed": 314,
  "steps": 40,
  "pause": 0.28
}
```

- `speakerVoices` に `"design"` を指定した話者だけ VoiceDesign（`speakers.<id>.voice_caption`）へ切り替えることも可能です。
- `voiceMode: "clone"` の場合、上流 `SamplingRequest` の仕様上、`voice_caption` は送信されず `ref_wav` ＋ `style_caption` のみがモデルに渡ります。

### 設定キー一覧（既定値と仕様）

| キー | 既定値 | 説明 |
|---|---|---|
| `reading` | `"cast"` | `"cast"`（話者別の声設定）または `"shared"`（全員共通の声） |
| `voiceMode` | `"design"` | `"clone"`（参照WAV）または `"design"`（`voice_caption` / `baseVoiceCaption`） |
| `baseVoiceCaption` | `"自然で聞き取りやすい日本語の朗読。"` | `reading: "shared"` かつ VoiceDesign 時の声質説明 |
| `style` | `true` | `speakers.<id>.default_style` および発話の `style` を `style_caption` へ反映 |
| `continuationMode` | `"off"` | 先行音声継続（実験的）：`"off"`（**既定・推奨**。`v5-Small` の継ぎ目無音による語尾切断回避）/ `"marked"`（`continuation: true` のみ）/ `"same_speaker"`（同一話者自動継続） |
| `ttsModel` | `"Aratako/Irodori-TTS-v5-Small"` | 使用モデル |
| `seed` | `314` | 乱数シード（`0`〜`2147483647`） |
| `steps` | `40` | RF推論ステップ数（`1`〜`120`、標準 `40`） |
| `pause` | `0.28` | 基本ポーズ秒数（`0`〜`10`秒。次発話が `continuation` 継続時は二重無音回避のため未明示なら自動 `0ms`） |
| `durationScale` | `1.0` | 生成長倍率（`0.5`〜`2.0`） |
| `cfgGuidanceMode` | `"independent"` | CFG誘導方式（`"independent"` / `"alternating"`） |
| `cfgScaleText` / `Speaker` / `Voice` / `Style` / `Tag` | `3.0` / `5.0` / `3.0` / `5.0` / `5.0` | 各条件のCFGスケール（`0.0`〜`20.0`） |
| `textOptions` | `{"format": "aozora"}` | 既定ルビ形式（`"aozora"` / `"narou"` / `"kakuyomu"` / `"pixiv"` / `"none"`） |

※ 旧 Koebuta v3 の設定キー（`baseCaption`, `acting`, `emotion`, `narratorEmotion`）を指定すると `E_LEGACY_FIELD` エラーで停止します。

---

## 3. `--dry-run` によるローカル事前検査（GPU不要）

Colab へ送る前に必ずローカルで実行し、構文・v5英語タグ・`added_ruby` 範囲（`text[start:end] == surface`）・初出作者ルビの無ルビ再出現警告（`W_RUBY_UNPROPAGATED`）・原文順序照合（`W_SOURCE_MISMATCH`）・`continuation` 依存・文字数診断を確認します（`--session` / `--job` / `--out` 省略可）。

```bash
python3 cli/irobuta_generate.py \
  --scenario works/my_book/scenario.json \
  --settings works/my_book/settings.json \
  --dry-run
```

---

## 4. 追加ルビ判定（`auto_select`）と事前確認（`--ruby-preflight`）

1. 原文の作者ルビや `tts_text` の明示 `｜親文字《読み》` は常に展開されます。
2. `added_ruby` の `selection: "kana"` は仮名展開、`"surface"` は元表記維持に固定されます。
3. `selection: "auto"` が含まれる場合、Colab GPU 上の v5-Small 拡張語彙（`102,414` トークン）Text ModernBERT ＋ Projector により `cos_cond` スコアを算出し、タグを安全に除去・再マッピングした位置で自動判定します。
   - **v5 キャリブレーション済み既定閾値**（詳細：[docs/V5_RUBY_CALIBRATION.md](../docs/V5_RUBY_CALIBRATION.md)）：
     - `--ruby-threshold`：既定 **`0.9124`**（複数トークン語）
     - `--ruby-single-threshold`：既定 **`0.8269`**（1トークン語）
4. 本生成前に仮名化一覧だけ確認したい場合は `--ruby-preflight` を使用します：
   ```bash
   python3 cli/irobuta_generate.py \
     --scenario works/my_book/scenario.json \
     --settings works/my_book/settings.json \
     --session work-sess --job pre01 --out works/my_book/preflight \
     --ruby-preflight --new --gpu T4
   ```
   回収された `preflight/ruby_review.json` を確認・修正した後、同一セッションで `--skip-prepare` により本生成へ進めます。

---

## 5. 本生成・部分再生成（`--ids`）・章結合

### 本生成（新規 T4 作成〜回収〜自動停止）
```bash
python3 cli/irobuta_generate.py \
  --scenario works/my_book/scenario.json \
  --settings works/my_book/settings.json \
  --session work-sess \
  --job run01 \
  --out works/my_book/run01 \
  --new --gpu T4 \
  --stop-after-download
```

### 発話単位の再生成（`--ids`）
```bash
python3 cli/irobuta_generate.py \
  --scenario works/my_book/scenario.json \
  --settings works/my_book/settings.json \
  --session work-sess --job retry01 --out works/my_book/retry01 \
  --ids t0010,t0020 --new --gpu T4 --stop-after-download
```
- `t0020` が `t0010` から `continuation` 継続している場合、`t0010` も一緒に `--ids` へ含める必要があります（単独指定時は `E_CONTINUATION_DEPENDENCY`）。`tts_parts` 分割時は `t0020#2` のような片指定も可能です。

### 章別出力の結合（`cli/irodori_concat.py`）
```bash
python3 cli/irodori_concat.py \
  --scenario works/my_book/scenario.json \
  --out works/my_book/result_joined.wav \
  works/my_book/ch01 works/my_book/ch02 works/my_book/ch03
```

---

## 6. 出力ファイル一覧

成功時は標準出力末尾に `AUDIO_READY <result.wavのパス>` を出力し、`--out` 配下に以下を保存します：

- `result.wav`：結合済み朗読 WAV（48kHz / 1ch / 16bit PCM）
- `segments.zip`：発話ID先頭の個別 take WAV と結合済み親発話 WAV（`utterances/`）
- `generated_project.json`：実行時のシナリオ・設定・ルビ判定を含む回収記録
- `pipeline.json`：完了状態（`status: "complete"`）、WAVハッシュ検証、`session_stopped`
- `plan.json` / `telemetry.json` / `events.jsonl` / `*.log` / （中断時）`recovery_command.json`
