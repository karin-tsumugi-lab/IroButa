# IroButa Scenario Inspector v5 利用案内

`Irobuta_Scenario_Inspector_v5.html` は、外部ネットワークやサーバー不要・単一HTMLファイルで動作する `IrobutaSchemaV5.0` シナリオ編集＆検証エディタです。

- 本エディタ単体では音声合成を行いません（割り当てた参照音声WAVの試聴は可能）。
- 編集・保存した `scenario.json` と `settings.json` を [CLI（`cli/irobuta_generate.py`）](../cli/README.md) へ渡して検証・音声生成します。
- 旧 Koebuta v3（`schema_version: 1`）とは非互換です（読み込み時に拒否されます）。

---

## 1. 開く・保存する

`Irobuta_Scenario_Inspector_v5.html` をChrome / Edge等のブラウザーで開きます。

- **📁 作品フォルダ**（推奨・File System Access API対応ブラウザー）：`scenario.json`、`settings.json`、`voices/*.wav` をまとめて読み書きできます。保存時はバックアップ・事前検証つきの安全保存を行います。
- **📄 シナリオを開く / 💾 保存**：単体の `scenario.json` を開いて編集・保存します。
- **⚙ 生成設定 (settings.json)**：v5 の `settings.json`（`voiceMode`, `reading`, `baseVoiceCaption`, `style`, `continuationMode`, `seed`, `steps`, `pause`, CFGパラメータ等）を編集し、フォルダ保存または `settings.json` 単体ダウンロード・読込が行えます。
  - エディタは **`scenario.json` に非標準キー（`koebuta_settings`, `koebuta_edit`, `reference_wav` 等）を一切書き込まない** ため、保存したJSONをそのまま `irobuta_generate.py --dry-run` へ投入できます。
- **ZIP出力**：`scenario.json`、`settings.json`、参照中の `voices/*.wav` を `irobuta-project.zip` として一括書き出しします。

---

## 2. 画面機能と v5 タグ編集

### 2.1 左パネル：話者編集（`speakers`）
- 話者IDの変更（各発話の `speaker_id` へ自動連動）、表示名（`name`）、種別（`narrator` / `character`）、人物像（`bio`）。
- **`voice_caption`（声質）** と **`default_style`（普段の基本スタイル）** を独立欄で編集できます。
- 任意属性（`age`, `gender`, `pitch`, `timbre`）および参照音声WAV（`voices/<id>.wav` を `settings.json` の `voices` / `speakerVoices` へ割り当て・試聴・解除）。

### 2.2 上部 v5 タグツールバー（挿入・範囲囲み・バッジ）
編集テーブルの **`TTS text`**（または **`tts_parts`** の分割片）欄をクリックすると、カーソル位置および選択範囲が自動追跡されます。

1. **インラインタグ `[...]` のカーソル挿入**：
   - クイックボタン（`[pause]`, `[soft sigh]`, `[soft inhale]`, `[soft breathy giggle]`）、プルダウン選択、または自由入力欄（ASCIIチェック付き）から「カーソルへ挿入」で該当位置へ挿入します。
   - `tts_text` が空欄だった場合は、原文＋ルビから初期読み上げ文を展開したうえで挿入します。
2. **スコープタグ `<tag>...</tag>` の選択範囲囲み**：
   - `TTS text` 欄で囲みたいフレーズをドラッグ選択し、7種のスコープボタン（`<whisper>`, `<soft>`, `<emphasis>`, `<stress>`, `<forceful>`, `<slow>`, `<fast>`）をクリックすると `<whisper>選択テキスト</whisper>` へ即座に囲み込まれます。
3. **視覚タグバッジ＆タグ除外文字数カウンタ**：
   - 各行の `TTS text` 下に、適用中のインラインタグ・スコープタグを色付きバッジで一覧表示し、v5タグおよびルビ記法を除いた実効発話文字数（既定目安：**6〜120文字**）を表示します。

### 2.3 行編集・分割・結合・継続（`continuation`）
- **スタイル（`style`）**：発話固有の演技指示を記述します（`default_style` のみなら空欄でOK）。
- **先行継続（`continuation`・実験的機能）**：`settings.json` の `continuationMode` が `"off"`（既定推奨）のときは無視されます（`v5-Small` で末尾切断が起きるリスクがあるため通常は無効推奨）。実験的に有効化（`"marked"` 等）した場合、次発話が継続する境界の未明示ポーズは自動で **`0ms（継続自動抑制）`** と表示されます。
- **発話の分割（`✂ 分割`）**：ルビ記法・v5タグ `[...]` / `<...>` の内部およびオープン中の `<whisper>...</whisper>` 等を跨がない安全な位置で1発話を2発話へ分割します（`added_ruby` オフセットは前後へ自動再計算されます）。
- **結合 / 自動整形**：指定閾値（既定：短文 `< 6` 文字 / 長文 `> 120` 文字）に基づき、話者・スタイル・継続状態・原文境界を保った安全結合または確認付き強制結合を行います。
- **検査パネル**：`cli/irobuta_cli/v5_tags.py` および `planner.py` と同等ルールでリアルタイム検証し、非ASCII `[...]`、未閉鎖 `<whisper>`、不正な `continuation`、`added_ruby` 範囲ズレなどを即座に指摘します。
