# IroButa

IroButa は、原稿を話者・読み・演技指示（`style`）・v5 英語タグ付きのシナリオ JSON（`IrobutaSchemaV5.0`）に整理し、[`Aratako/Irodori-TTS-v5-Small`](https://huggingface.co/Aratako/Irodori-TTS-v5-Small) で朗読・ASMR 音声を忠実に生成するためのツール群です。

制作の本線は次の 4 ステップです。

1. **AI で原稿をシナリオ JSON にする**（`works/my_book/scenario.json`）
2. **HTML エディタで内容を確認・調整する（任意）**
3. **CLI で朗読音声を検査・生成する**（`works/my_book/settings.json` → `result.wav`）
4. **試聴して保存・必要なら部分再生成や効果音ミックスを行う**

> **AI エージェントへ制作をまとめて委託する場合**  
> [AI エージェント向け制作手順](docs/AGENT_WORKFLOW.md) の依頼テンプレートを埋め、原稿と一緒にエージェント（Claude Code / Codex / Antigravity 等）へ渡してください。声の試作からシナリオ作成、CLI での音声生成・回収、ASMR ミキシングまでを一貫して案内しています。

---

## 用意するもの

- 読ませたい原稿（小説・台本・青空文庫テキストなど）
- ChatGPT や Gemini など、ファイルや長文を扱えるチャット型 AI（または AI エージェント）
- Google Colab を利用できる Google アカウントと GPU 利用枠
  - ホスト側は **Python 3.10 以上の標準ライブラリのみ**（重い ML 依存はすべて Colab 側へ隔離）
  - 認証済みの **[Google Colab CLI](https://github.com/googlecolab/google-colab-cli) `v0.7.5` 専用**
    - ⚠️ **`0.8.0` 以降には非対応**です。更新案内が表示されても **`colab update` は実行しないでください**（通知を消したい場合は `~/.config/colab-cli/settings.json` に `"enable_update_check": false` を設定できます）。
    - 新しいシェルでは `colab` が PATH に通っていない場合があるため、実行前に `command -v colab` または環境変数 `IROBUTA_COLAB_BIN`（後方互換 `YOMIBUTA_COLAB_BIN`）を確認してください。

Colab を利用する場合は、原稿や参照音声をアップロードし、GPU 利用枠を消費します。開始前に [Colab の利用条件](docs/COLAB_USAGE.md)、[ライセンス](LICENSE)、[第三者の権利表示](THIRD_PARTY_NOTICES.md) を確認してください。

**手元の GPU で生成したい場合**は、[ローカル GPU への移植案内](docs/LOCAL_GPU_PORTING.md) をご覧ください（単一話者の即時読み上げ向けには [`fast/`](fast/README.md) もあります）。

---

## 事前分岐：声の用意（3つの方法から選ぶ）

朗読に使う声は、次の 3 通りのいずれかで用意します。ここでは作品フォルダーを `works/my_book/` とする例で統一します。

- **方法 A：手持ちの参照音声 WAV を使う（クローン）**  
  利用許諾のある WAV ファイル（10〜25秒程度の明瞭な音声推奨）を `works/my_book/voices/narrator.wav`（複数人朗読なら話者ごと）に配置し、`python3 voice_kit/irobuta_voice_check.py works/my_book/voices/narrator.wav` で声質特性と要注意タグを確認してから **「1. AI で原稿をシナリオ JSON にする」** へ進みます（基準の解説：[声質適性・タグ使い分けガイド](voice_kit/VOICE_GUIDE.md)）。
- **方法 B：参照音声作成キット（`voice_kit/`）で新しく声を作る**  
  参照音声がない場合や登場人物に合う声を作りたい場合は、**[参照音声作成キット](voice_kit/README.md)** を使います。
  1. [声づくり対話プロンプト](voice_kit/VOICE_PROMPT.md) で AI と対話して声質説明（`voice_caption`）と試聴セリフを決めます（または 12 種の定番プリセットから選びます）。
  2. `voice_kit/irobuta_voice_kit.py` でシード違いのサンプル音声を生成し、`voice_kit/irobuta_voice_check.py outputs/voice_try01` で音響特性・非推奨タグを確認しながら聴き比べます。
  3. 気に入ったシードを `--adopt` で選び、`--save-to` と `--write-settings` で参照 WAV と本番設定を書き出します。
- **方法 C：参照音声 WAV を使わず、声の説明文（VoiceDesign）で直接生成する**  
  手順 3 の `settings.json` で `"voiceMode": "design"` とし、`baseVoiceCaption`（または話者ごとの `voice_caption`）に声質の説明を記入します。

---

## 1. AI で原稿をシナリオ JSON にする

チャット型 AI に、次の 2 点を渡してください（依頼プロンプト単体で必要な JSON 構造・v5 英語タグ・ルビ規則をすべて含んでいます）。

1. [シナリオ化の依頼プロンプト](prompts/02_CHAT_PROMPT.md)
2. 読ませたい原稿

（厳密なデータ仕様リファレンスは [シナリオ JSON 仕様書](prompts/01_SPEC_SHEET.md) を参照してください）

依頼時に **一人朗読／複数人朗読／ASMR** を指定してください（その他の項目は「おまかせ」でも進められます）。  
AI が出力した JSON を **`works/my_book/scenario.json`** として保存します（フォーマット識別子は `"schema": "IrobutaSchemaV5.0"` です。旧 Koebuta v3 の `"schema_version": 1` や絵文字感情キーは非対応です）。

- 作品の規模や性質に応じて、以下の追加モジュールも併用できます：
  - [03A 長編シナリオ化追加指示](prompts/03A_LONG_FORM_ADDON.md)
  - [03B エージェント向け追加指示](prompts/03B_AGENT_ADDON.md)
  - [03C 読み上げ文・追加ルビ・v5 タグ保護の追加調整](prompts/03C_READING_ADDON.md)

---

## 2. HTML エディタで内容を確認・調整する（任意）

[Irobuta Scenario Inspector v5](Irobuta_Scenario_Inspector_v5.html) を手元のブラウザー（Chrome / Edge 推奨）で開き、`works/my_book/scenario.json` を読み込みます。画面操作の詳細は [エディタ利用案内](docs/EDITOR_GUIDE.md) を参照してください。

主に次の点を確認・修正します。

- **話者の割り当てと声質／話し方の分離**（`voice_caption` は声質のみ、`default_style` / `style` に話し方や演技を記述）
- **本文と読み上げ文・追加ルビ**（作者ルビの保持、AI が補った `added_ruby` の採用状態 `auto / kana / surface` の切り替え）
- **v5 英語タグと間**（7種スコープタグ `<whisper>`, `<soft>`, `<emphasis>`, `<stress>`, `<forceful>`, `<slow>`, `<fast>` と `[pause]`, `[soft sigh]` 等のインラインタグ、および `pause_after_ms`）
- **編集指示メモ（`notes`）**（`[空間] right_close` や `[効果音] ...` などの制作メモ。TTS には送信されません）
- **発話の長さ**（タグ・空白除外で **6〜120 文字**、最適 **15〜90 文字** が推奨目安です）

確認が済んだら、`works/my_book/scenario.json` を保存します（エディタから `settings.json` の編集・書き出しも行えます）。

---

## 3. CLI で朗読音声を検査・生成する

音声生成には **`cli/irobuta_generate.py`** を使用します。詳しいオプションは **[CLI 朗読生成ガイド](cli/README.md)** を参照してください。

1. **生成設定 `works/my_book/settings.json` を用意する**  
   方法 A（一人朗読・共通参照 WAV）の場合は下の例を使います。方法 B で `voice_kit --write-settings` により作成済みの場合はそのまま使えます（`voices` の相対パスは `settings.json` がある `works/my_book/` を基準に解決されます）。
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

2. **`--dry-run` で生成計画・タグ・ルビ漏れを事前検査する（GPU 不使用）**
   ```bash
   python3 cli/irobuta_generate.py \
     --scenario works/my_book/scenario.json \
     --settings works/my_book/settings.json \
     --dry-run
   ```
   ここで構文エラー、v5 タグの開閉ミス、初出作者ルビの無ルビ再出現（`W_RUBY_UNPROPAGATED`）、原文照合（`W_SOURCE_MISMATCH`）などを Colab 実行前に潰せます。

3. **Colab T4 で音声を生成・回収し、完了後に自動停止する**
   ```bash
   python3 cli/irobuta_generate.py \
     --scenario works/my_book/scenario.json \
     --settings works/my_book/settings.json \
     --session work-sess --job run01 --out works/my_book/run01 \
     --new --gpu T4 --stop-after-download
   ```
   長編を章ごとに分けて生成した場合は、`cli/irodori_concat.py` でローカル結合できます。
   ```bash
   python3 cli/irodori_concat.py \
     --scenario works/my_book/scenario.json \
     --out works/my_book/result_joined.wav \
     works/my_book/ch01 works/my_book/ch02
   ```

---

## 4. 試聴して保存・必要なら部分再生成や効果音ミックスを行う

生成が完了すると、`works/my_book/run01/` に結合済みの完成音声 **`result.wav`**（48kHz / 1ch / 16bit PCM）と、発話ごとの個別 WAV を収めた **`segments.zip`** が保存されます。

- **部分再生成（`--ids`）**: 読みや間合いを直したい発話があれば、`scenario.json` を修正したうえで `--ids t0010,t0020` を指定し、新しい `--job` / `--out`（例：`--job retry01 --out works/my_book/retry01`）へ再生成できます。
- **効果音・環境音・バイノーラル空間化（任意）**: `audio_mix/irodori_mix.py` を使い、個別 WAV と外部 SE 素材からステレオ／バイノーラル音声を仕上げられます（詳細：[効果音・環境音・バイノーラルミキシングガイド](audio_mix/README.md) / [ASMR 制作ガイド](docs/ASMR_PRODUCTION_GUIDE.md)）。
  ```bash
  # SE素材の音量・5秒刻みエネルギー分布・片耳バランスを確認
  python3 audio_mix/irodori_mix.py --inspect sfx/*.wav

  # ミックス計画のひな形作成 → 事前確認 → ステレオWAV書き出し
  python3 audio_mix/irodori_mix.py --init-plan works/my_book/mix_plan.json --run-dir works/my_book/run01 --scenario works/my_book/scenario.json
  python3 audio_mix/irodori_mix.py --plan works/my_book/mix_plan.json --dry-run
  python3 audio_mix/irodori_mix.py --plan works/my_book/mix_plan.json --out works/my_book/result_mixed.wav
  ```

---

## 実地検証に基づく運用ポイント

- **`continuationMode: "off"`（既定）を推奨**: `v5-Small` では `continuation: true` 時に継ぎ目無音で語尾が切れる症例があるため既定を `"off"` としています。39 発話の ASMR ドラマ実地制作でも独立生成で末尾切断 0 件・意図どおりのタグ／`style` 聴感を確認済みです。
- **初出ルビの横展開と旧送り仮名の仮名固定**: 近代文学等で初出のみ作者ルビが付く語が後続で無ルビ再出現すると `--dry-run` が `W_RUBY_UNPROPAGATED` を警告します。再出現箇所と送り仮名省略の旧表記（`起上る`・`少かった`・`お願` 等）は `added_ruby` に `"selection": "kana"` を指定してください。
- **ASMR ミキサーの低域保護**: `audio_mix/irodori_mix.py` の既定 `hpf_hz` は全カテゴリ `0.0` です（空調カット等が必要なトラックだけ `hpf_hz` を明示指定し、`6 dB` 以上減衰時は `--dry-run` で警告されます）。
- **v5 の発話速度と尺設計**: `durationScale: 1.0` の実測速度は約 `0.22 秒/字` とやや速めのため、目標尺があるドラマでは台本文字数を多めに取るか `settings.json` の `durationScale`（例：`1.15〜1.2`）で調整してください。

---

## ディレクトリ構成・テスト

- `prompts/` — シナリオ仕様書・チャット AI 依頼プロンプト・アドオン
- `voice_kit/` — クローン用参照 WAV 試作・採用キット（`irobuta_voice_kit.py`）、声質・タグ適性チェッカー（`irobuta_voice_check.py`）、声質適性ガイド（`VOICE_GUIDE.md`）
- `cli/` — Colab GPU 生成 CLI・章結合・プランナ・v5 ルビ自動判定（`irobuta_generate.py`, `irodori_concat.py`）
- `audio_mix/` — 標準ライブラリ製 48kHz バイノーラル・SE/環境音ミキサー（`irodori_mix.py`）
- `fast/` — 単一話者・省トークン台本向けローカル即時読み上げパイプライン（`speak_pipeline.py`）
- `Irobuta_Scenario_Inspector_v5.html` — 単一 HTML シナリオ＆設定エディタ
- `docs/` / `benchmarks/` — 各種ガイド・実地検証レビュー・Colab T4 ベンチマーク記録

```bash
# ローカルテスト一括実行（GPU不要・標準ライブラリのみ）
python3 -m unittest discover -s cli -p "test_*.py" -v
python3 -m unittest discover -s audio_mix -p "test_*.py" -v
python3 -m unittest discover -s voice_kit -p "test_*.py" -v
python3 -m unittest discover -s fast/tests -p "test_*.py" -v
python3 -m unittest test_inspector_v5.py -v
```

---

## 関連資料

- [参照音声作成キット（声づくりガイド）](voice_kit/README.md) / [声質適性・タグ使い分けガイド](voice_kit/VOICE_GUIDE.md)
- [CLI 朗読生成ガイド](cli/README.md)
- [エディタ（Scenario Inspector v5）利用案内](docs/EDITOR_GUIDE.md)
- [効果音・環境音・バイノーラルミキシングガイド](audio_mix/README.md) / [ASMR 制作ガイド](docs/ASMR_PRODUCTION_GUIDE.md)
- [AI エージェント向け制作手順](docs/AGENT_WORKFLOW.md) / [ローカル GPU への移植案内](docs/LOCAL_GPU_PORTING.md)
- [シナリオ JSON 仕様書](prompts/01_SPEC_SHEET.md) / [v5 ルビ自動判定キャリブレーション](docs/V5_RUBY_CALIBRATION.md)
- 実地検証レビュー：[2026-12-08（初回検証）](docs/REVIEW_20261208_alice.md) / [2026-12-09（ASMR ドラマ制作）](docs/REVIEW_20261209_drama_production.md) / [v5 移行計画](docs/irobuta_v5_plan.md)
- [Colab の利用条件](docs/COLAB_USAGE.md) / [ライセンス](LICENSE) / [第三者の権利表示](THIRD_PARTY_NOTICES.md)
