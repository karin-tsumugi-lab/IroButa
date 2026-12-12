# IroButa v5 朗読・ASMRシナリオJSON仕様書

- スキーマ識別子：`"schema": "IrobutaSchemaV5.0"`（[`Aratako/Irodori-TTS-v5-Small`](https://huggingface.co/Aratako/Irodori-TTS-v5-Small) 対応）
- 役割：シナリオJSONの**意味・許容キー・厳密な構造**を定める（正本バリデータ：`cli/irobuta_cli/planner.py`）。
- 関連文書：
  - LLMへの依頼プロンプト：[02_CHAT_PROMPT.md](02_CHAT_PROMPT.md)
  - 長編 / エージェント / ルビ追加指示：[03A](03A_LONG_FORM_ADDON.md) / [03B](03B_AGENT_ADDON.md) / [03C](03C_READING_ADDON.md)
  - HTMLエディタ操作：[EDITOR_GUIDE.md](../docs/EDITOR_GUIDE.md)
  - ASMR制作・バイノーラル指針：[ASMR_PRODUCTION_GUIDE.md](../docs/ASMR_PRODUCTION_GUIDE.md)
  - CLI実行・生成設定（`settings.json`）：[cli/README.md](../cli/README.md)

---

## 1. 基本方針（旧 Koebuta v3 との非互換）

1. **`IrobutaSchemaV5.0` 単一仕様**：トップレベルに `"schema": "IrobutaSchemaV5.0"` が必須。旧 `"schema_version": 1`、絵文字感情ID `emotion`（34種）、`acting_description`、`koebuta_added_ruby`、`koebuta_tts_parts`、`blank_lines_after`、`koebuta_settings`、`reference_wav` 等の旧キー・未定義キーは CLI がエラーとして停止します。
2. **「声質（`voice_caption`）」と「演技・話し方（`default_style` / `style`）」の完全分離**：
   - `voice_caption`：年齢・性別・声の高さ・響き・声質そのもの（クローン参照音声なし `voiceMode: "design"` 時に使用。クローン時は上流制約により `ref_wav` が優先され `voice_caption=None`）。
   - `default_style` / `style`：テンポ・距離感・感情トーン・語り方（`style_caption` として VoiceDesign / Clone 双方で常に有効）。
3. **局所表現は英語テキストタグへ統一**：絵文字トークンは廃止し、7種の公式スコープタグ `<tag>...</tag>` と英語（ASCII）インラインタグ `[...]` を `tts_text` へ記述します。
4. **原文保持**：`text` には原稿の原文を保持し、読み・v5タグは `tts_text` に展開します（変更がない場合は `tts_text` 省略可）。
5. **生成設定は `settings.json` へ分離**：参照WAV、共通スタイルON/OFF、継続生成モード（`continuationMode`）、seed/steps/CFG などは `scenario.json` に埋め込まず `settings.json` で管理します。

---

## 2. 標準のJSON構造

```json
{
  "schema": "IrobutaSchemaV5.0",
  "title": "作品のタイトル（任意）",
  "source": "井戸から冷い水をくんだ。\n「おはようございます。あと五分だけ、なんておっしゃってもダメですわ。」",
  "speakers": {
    "narrator": {
      "name": "地の文",
      "kind": "narrator",
      "voice_caption": "落ち着いた明瞭な声の成人女性。やや低めで聞き取りやすい。",
      "default_style": "穏やかで一定のテンポを保った丁寧な朗読調。"
    },
    "alice": {
      "name": "アリス",
      "kind": "character",
      "bio": "冷静で少し皮肉屋な専属メイド",
      "voice_caption": "透明感のある落ち着いた若い女性の声。息遣いが柔らかい。",
      "default_style": "端正で礼儀正しい話し方。"
    }
  },
  "segments": [
    {
      "id": "t0010",
      "speaker_id": "narrator",
      "text": "井戸から冷い水をくんだ。",
      "added_ruby": [
        {"start": 4, "end": 6, "surface": "冷い", "reading": "つめたい", "selection": "kana"}
      ],
      "notes": ["[効果音] この発話の直後に桶を置く音"]
    },
    {
      "id": "t0020",
      "speaker_id": "alice",
      "text": "「おはようございます。あと五分だけ、なんておっしゃってもダメですわ。」",
      "tts_text": "[gentle, teasing]おはようございます。[pause]<whisper>あと五分だけ、</whisper>[soft breathy giggle]なんておっしゃってもダメですわ。",
      "style": "耳元で優しくからかうように、ゆったりと息を含ませて話す。",
      "pause_after_ms": 800,
      "notes": ["[空間] right_close"]
    },
    {
      "id": "t0030",
      "speaker_id": "alice",
      "text": "「ほら、目を覚ましてくださいませ。」",
      "tts_text": "<soft>ほら、目を覚ましてくださいませ。</soft>"
    }
  ]
}
```

### 2.1 トップレベル許容キー（`SCENARIO_TOP_KEYS`）

| キー | 必須 | 型 | 意味 |
|---|---|---|---|
| `schema` | **必須** | `"IrobutaSchemaV5.0"` | フォーマット識別子（完全一致が必須） |
| `speakers` | 必須 | object | 話者IDをキーとする話者辞書（1件以上必須） |
| `segments` | 必須 | array | 原稿順に並んだ台本項目配列（1件以上必須） |
| `title` | 任意 | string | 作品タイトル |
| `source` | 任意 | string | 入力原稿の全文（順序付き部分照合用。長編では省略可） |
| `notes` | 任意 | list[string] | 作品全体の編集メモ（TTSには送信しない） |

### 2.2 `speakers` 話者定義（`SPEAKER_ALLOWED_KEYS`）

話者IDは `^[A-Za-z0-9_-]{1,64}$` とします（`"__proto__"`, `"constructor"`, `"prototype"` 禁止）。

| キー | 必須 | 型 | 意味 |
|---|---|---|---|
| `name` | **必須** | string | 画面表示名（例：`"地の文"`, `"アリス"`） |
| `kind` | **必須** | `"narrator"` \| `"character"` | 語り手か登場人物か |
| `voice_caption` | VoiceDesign時必須 | string | **声質説明**（年代・性別・声高・響き・声色のみ。演技・テンポは書かない） |
| `default_style` | 任意 | string | **普段の基本スタイル**（発話の `style` と改行連結され `style_caption` となる） |
| `bio` | 任意 | string | 人物像・設定メモ |
| `age` | 任意 | `"young_adult"` \| `"adult"` \| `"elderly"` | 年齢属性メタデータ |
| `gender` | 任意 | `"feminine"` \| `"masculine"` | 性別属性メタデータ |
| `pitch` | 任意 | `"high"` \| `"mid"` \| `"low"` | ピッチ属性メタデータ |
| `timbre` | 任意 | `"clear"` \| `"warm"` \| `"soft"` \| `"husky"` \| `"bright"` \| `"resonant"` | 声質属性メタデータ |

### 2.3 `segments` 台本項目

- 共通キー（`separator` でも使用可能）：`id`, `segment_type`, `pause_after_ms`, `notes`, `speaker_id`, `text`
- `speech`（既定）の追加許容キー：`tts_text`, `tts_parts`, `style`, `added_ruby`, `text_format`, `continuation`

| キー | 必須 | 型 | 意味 |
|---|---|---|---|
| `id` | **必須** | string | 一意な発話ID（`^[A-Za-z0-9_-]{1,64}$`、`t0010` 等の10刻み推奨） |
| `speaker_id` | speech時必須 | string | `speakers` に存在する話者ID |
| `text` | speech時必須 | string | 原文（非空） |
| `tts_text` | 任意 | string | v5タグやルビを展開した読み上げ全文。`text` と同一なら省略 |
| `tts_parts` | 任意 | list[string] | 2個以上の非空文字列。連結が `tts_text` と完全一致し、タグ/書記素を切断しない分割配列 |
| `style` | 任意 | string | その発話固有の演技・話し方指示（話者の `default_style` の後に `\n` 連結） |
| `continuation` | 任意 | boolean | `true` の場合、直前の同一話者発話を `Preceding Audio` として継続生成（4節参照） |
| `pause_after_ms` | 任意 | int (0..10000) | この発話・区切り直後の無音時間（ミリ秒）。見出し・トラック区切り目的の `separator` は `pause_after_ms` を省略すれば直前発話の `pause_after_ms` と競合せず `W_PAUSE_CONFLICT` 警告は出ません |
| `segment_type` | 任意 | `"speech"` \| `"separator"` | 既定 `"speech"`。`"separator"` は読み上げない区切り（見出し区切り専用で無音を変えたくない場合は `pause_after_ms` を省略） |
| `text_format` | 任意 | `"none"` \| `"aozora"` \| `"narou"` \| `"kakuyomu"` \| `"pixiv"` | 原文 `text` のルビ記法形式 |
| `added_ruby` | 任意 | list[object] | AI・編集者が補った追加ルビ配列（5節参照） |
| `notes` | 任意 | list[string] | 人間・ミキサー向けメモ（`"[空間] right_close"`, `"[効果音] ..."` 等。TTS非送信） |

---

## 3. v5 英語タグ仕様（`cli/irobuta_cli/v5_tags.py`）

`Irodori-TTS-v5-Small` は拡張語彙（`102,414` トークン）により、英語インラインタグおよび7種のスコープタグで局所的な発声変化を制御します。絵文字タグは使用しません。

### 3.1 公式スコープタグ（7種・モデル語彙内蔵）

範囲を明確に囲んで発声を変調します。開閉一致・非空・非重複（同じタグの入れ子禁止）が検証されます。

| スコープタグ | 用途・ニュアンス | 使用例 |
|---|---|---|
| `<whisper>...</whisper>` | 耳元・秘密・吐息混じりの囁き | `<whisper>内緒ですよ。</whisper>` |
| `<soft>...</soft>` | 音量を抑えた柔らかく優しい語り | `<soft>大丈夫、ここにいますよ。</soft>` |
| `<emphasis>...</emphasis>` | 特定の語・フレーズを際立たせる強調 | `ここだけは<emphasis>絶対に</emphasis>忘れないで。` |
| `<stress>...</stress>` | アクセント・語勢を明確に強める | `<stress>今すぐ</stress>決める必要があります。` |
| `<forceful>...</forceful>` | 強い迫力・決意・押し出し | `<forceful>一歩も引きません！</forceful>` |
| `<slow>...</slow>` | 噛み締めるような遅いテンポ・間合い | `<slow>そうして、夜は更けていきました。</slow>` |
| `<fast>...</fast>` | 焦り・畳み掛け・早口 | `<fast>待って、今すぐ行くから動かないで！</fast>` |

- 上記7種以外の `<unknown>` タグは `E_TAG_UNKNOWN_SCOPE` で拒否されます。

### 3.2 インラインタグ `[...]`（自由英語記述・ASCII必須）

挿入位置に息遣い・間・局所トーンの変化を与えます。

- **代表タグ例**：
  - 間・呼吸：`[pause]`, `[soft sigh]`, `[soft inhale]`, `[sharp inhale]`, `[soft breathy giggle]`, `[chuckle]`
  - 局所トーン：`[calm, matter-of-fact]`, `[gentle, teasing]`, `[softly]`, `[hesitant]`, `[warmly]`
- **厳格な構文ルール**：
  1. single `[...]` の内部は **印刷可能なASCII文字（`0x20`〜`0x7E`）のみ**。日本語文字・改行・`<`・`>`・`[`・`]`・`｜`・`《`・`》` を含めるとエラー（`E_TAG_NON_ASCII` / `E_TAG_SYNTAX`）になります。
  2. 本文中の日本語注記や見出しに角括弧 `[...]` を使わないでください（全角 `［］` または `「」` / `【】` を使用）。上流パーサはすべての `[...]` をタグとして除去するため、誤爆防止の安全装置として非ASCII `[...]` を禁止しています。
  3. **pixivルビ `[[rb:親文字 > 読み]]` との非衝突**：パーサは二重角括弧 `[[rb:...]]` を先に保護・抽出するため、インラインタグと干渉しません。ただし単発二重括弧 `[[...]]`（`rb:` 以外）は禁止です。

### 3.3 発話長ガイドライン（タグ・ルビ親文字除外文字数）

Step 1 の Colab T4 実機ベンチマークおよびビルトイン `DurationPredictor` の挙動に基づく推奨レンジです：

- **推奨発話長（タグ・空白除外）**：**6〜120文字**（最適レンジ **15〜90文字**）
- **極短文（1〜5文字）**：v4.1 のような極端な間延び破綻は解消されていますが、前後の無音長にばらつきが出やすく（`W_LENGTH` 警告）、表現を載せにくいため、自然に続く場合は前後の同一話者発話とまとめるか、やむを得ない場合のみ単独生成します（水増し禁止）。
- **長文（120文字超）**：`W_LENGTH` 通知の対象です。単一生成の上限は **60秒** であるため、120文字超や長尺の間を含む場合は自然な境界で別発話IDに分割します（`tts_parts` 分割時はタグやオープン中の `<...>` スコープ途中で切らないこと）。

---

## 4. 先行音声継続（`continuation` / Preceding Audio・実験的機能）

> **⚠️ 運用上の注意（`Irodori-TTS-v5-Small` / `docs/REVIEW_20261208_alice.md`）**:  
> 実機検証（2026-12-08）により、`v5-Small` で `continuation: true` を使用すると先行発話の終わり方に引きずられて継ぎ目に約1秒の無音が入ることがあり、特に短めの発話で語尾が切れる現象が確認されています（`continuation` なしでは正常完走・音質良好）。  
> そのため **`continuationMode` の既定値は `"off"`** としており、通常制作では **`continuation: true` を付けない運用を推奨** します（上流 v5.1 等での改善待ち）。試験的に使用する場合のみ `settings.json` で `"continuationMode": "marked"` を明示し、必ず全発話を試聴確認してください。

1. **`settings.json` の `continuationMode`**：
   - `"off"`（**既定**）：`continuation` 指定をすべて無視し、独立生成する（末尾切断回避のため推奨）。
   - `"marked"`（実験的）：`continuation: true` が明示された発話のみ先行音声継続を行う。
   - `"same_speaker"`（実験的）：同一話者が連続する箇所をすべて自動継続（`continuation: false` で明示オプトアウト可）。
2. **制約**：先頭発話および直前発話と `speaker_id` が異なる発話に `"continuation": true` を付けると `E_CONTINUATION` エラーになります。
3. **計算コストと無音（二重ポーズ防止）**：
   - 継続生成時は先行音声エンコーダの実行により、通常より約 **3〜4倍** の計算時間を要します。
   - またモデル側が文頭に自然な間（約600〜1320ms）を生成するため、次発話が自分から継続する場合、**直前発話の `pause_after_ms` が未指定なら CLI は自動で `0ms` を適用**します（二重ポーズ防止）。さらに長めの無音を足したい場合のみ `pause_after_ms` を明示してください。
4. **`--ids` 部分再生成の依存閉包**：`t0030` が `t0020` から継続している場合、`--ids t0030` 単独では `E_CONTINUATION_DEPENDENCY` で拒否されます（`--ids t0020,t0030` と指定するか `continuationMode: "off"` を使用）。

---

## 5. ルビと間の解決規則

### 5.1 ルビ解決優先順位

1. **原文の作者ルビ / `tts_text` の明示ルビ（`｜親文字《読み》`）**：`--ruby-mode` にかかわらず **常に指定の読みへ展開** されます。kakuyomu / narou / pixiv 記法を `text` に保持する場合、`text_format` に元形式を指定するか `tts_text` に `｜親文字《読み》` を記します（傍点 `《《…》》` はルビにしません）。
2. **`added_ruby`（AI・編集者による追加ルビ）**：
   ```json
   "added_ruby": [
     {"start": 4, "end": 6, "surface": "冷い", "reading": "つめたい", "selection": "auto"}
   ]
   ```
   - `start` / `end` は `segment.text` 先頭を `0` とする Unicode コードポイント添字（`text[start:end] == surface`、昇順・重複なし）。
   - `selection`:
     - `"kana"`：常に仮名読みへ展開
     - `"surface"`：常に元表記を維持
     - `"auto"`：v5-Small 拡張語彙 ModernBERT + Projector の類似度スコア `cos_cond` で自動判定（Step 3 再キャリブレーション済み閾値：**複数トークン語 `0.9124`** / **1トークン語 `0.8269`**、`cos_cond <= 閾値` で仮名化）。
   - 同一発話に `added_ruby` と `tts_parts` を同時に持たせることは推奨されません（発話分割には別IDを使用してください）。

### 5.2 発話後の間（`pause_after_ms`）

- 明示された `pause_after_ms`（0〜10000ms）が最優先。
- 未指定時、直後の `separator` に `pause_after_ms` があればその最大値を使用。
- どちらも未指定時、次発話がこの発話から `continuation` 継続する場合は `0ms`、通常時は `settings.json` の `pause`（既定 `0.28` 秒 = `280ms`）を使用します。
