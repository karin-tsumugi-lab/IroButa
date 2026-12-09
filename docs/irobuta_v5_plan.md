# IroButa（Irodori-TTS v5 世代）開発計画・次チャット引き継ぎ書

作成日: 2026-12-08  
対象モデル: [`Aratako/Irodori-TTS-v5-Small`](https://huggingface.co/Aratako/Irodori-TTS-v5-Small)

---

## 1. 決定事項（合意済み基本方針）

- **新プロジェクト名**: **`IroButa`**（`Irodori-TTS v5` と直感的に対応し、`koebuta` / `yomibuta` 系との混同を解消）
- **GitHub リポジトリ**: **`karin-tsumugi-lab/IroButa`（Private / 非公開で新規作成）**
- **ローカル作業パス**: `<workspace>/IroButa`
- **旧版（Koebuta v3）の扱い**:
  - `<workspace>/koebuta-colab`（`karin-tsumugi-lab/koebuta-colab`、`Irodori-TTS-v4.1-Small` 対応版）は**現状のまま温存・凍結**する。
- **スキーマ方針（下位互換の切り捨て）**:
  - 新スキーマ識別子を **`"schema": "IrobutaSchemaV5.0"`** とする。
  - `Koebuta schema_version: 1` の下位互換性は **`IroButa` 本体に持たせない**（旧Web UI `version: 1` と `koebuta-faithful-v1` の二重実装や、廃止された絵文字34種 `emotion` 必須制約などの技術的負債を一掃し、単一の忠実生成パイプラインに統一する）。
  - 万一過去の v3 シナリオを変換したくなった場合は、本体外の単発マイグレーションスクリプトに隔離する。
- **ホスト実行環境**:
  - WSL2 Ubuntu / Python 3.14（ホスト側は標準ライブラリのみ・MLパッケージ非依存を維持）
  - 利用可能CLI: `gh`（GitHub CLI）、`colab`（認証済み Google Colab CLI）、`git`

---

## 2. `Irodori-TTS-v4.1-Small` → `v5-Small` の技術差分と実装上の急所

| 観点 | v4.1-Small（旧 Koebuta v3） | v5-Small（新 IroButa） | 実装上の急所 |
|---|---|---|---|
| **総パラメータ規模** | 約 0.77〜0.80B（RF-DiT + 48kHz DACVAE / MIT） | **約 1.19B**（RF-DiT + 48kHz DACVAE / MIT） | Colab T4（15GB VRAM）での常駐時ピークVRAM再計測（FP32 vs BF16）が必要 |
| **ModernBERT 内部構造** | `sbintuitions/modernbert-ja-310m`（768次元・25層・語彙102,400）を **1基共有**（出口Projectorのみ分離） | `modernbert-ja-310m` ベースの **2基独立構成**＋先行音声エンコーダ<br>① **Text用 ModernBERT**：`<whisper>` 等のスコープタグ追加により**語彙（Embedding層）が102,400から拡張**され再学習<br>② **Caption用 ModernBERT**：別重み＋`Voice`用/`Style`用の独立Projector | ルビ自動判定（`cos_cond`）の原理はそのまま使えるが、素の102,400語彙前提で `safetensors` を読むと **shape mismatch** で落ちるため拡張語彙対応と閾値再測定が必要 |
| **キャプション制御** | 単一 `caption`（声質と演技を `\n` 連結して混在） | **`voice_caption`（話者・声質）と `style_caption`（感情・テンポ・話し方）に完全分離**（日・英対応） | クローン（`ref_wav`）利用時も話者性を崩さず `style_caption` で演技を独立制御できる |
| **局所表現・非言語音** | 絵文字トークン（`😆`, `👂`, `😮‍💨`, `⏸️` 等） | **絵文字トークン完全廃止** → **英語テキストタグ**へ移行<br>・インライン：`[calm, matter-of-fact]`, `[soft breathy giggle]`, `[soft inhale]`, `[pause]`<br>・スコープ：`<whisper>…</whisper>`, `<emphasis>…</emphasis>` | タグ皆無だと平坦な読みになりやすいため、プロンプトで適切なタグ密度を設計する。文字数カウントからのタグ除外と pixiv ルビ `[[rb:…]]` との非衝突保証が必須 |
| **文脈継続・最大尺** | 単発独立生成のみ / 80文字目安で分割 | **`Preceding Audio`（先行音声＋テキストからの継続生成）** 標準対応 / 単一生成 **最大60秒** | 同一話者の連続発話・ASMRでの声色繋がりに有効。ただし部分リテイク時のキャッシュ・fingerprint 境界契約を定義すること |
| **クローン精度・派生** | 短尺参照で類似度低下あり（Top-1 `84.60%`） | 短尺参照の精度が大幅向上（Top-1 **`93.96%`**、約30秒で飽和・最大120秒）。派生に高速版 `v5-Small-MF` と省メモリ版 `v5-Small-Quantized` あり | `voice_kit` の有効性が向上。`fast/` 用途には `v5-Small-MF` も視野に入る |

---

## 3. `IrobutaSchemaV5.0` の設計骨格（初期案）

Step 1 の実機検証結果を踏まえて細部を確定させる。

```json
{
  "schema": "IrobutaSchemaV5.0",
  "source": "任意の原文全文（順序付き部分照合用）",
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
      "voice_caption": "透明感のある落ち着いた若い女性の声。",
      "default_style": "端正で礼儀正しい話し方。"
    }
  },
  "segments": [
    {
      "id": "t0010",
      "speaker_id": "alice",
      "text": "おはようございます。あと五分だけ、なんておっしゃってもダメですわ。",
      "tts_text": "[gentle, teasing]おはようございます。[pause]<whisper>あと五分だけ、</whisper>[soft breathy giggle]なんておっしゃってもダメですわ。",
      "style": "耳元で優しくからかうように、ゆったりと息を含ませて話す。",
      "pause_after_ms": 800,
      "added_ruby": [],
      "notes": [
        "[空間] right_close",
        "[効果音] 直後に衣擦れ音"
      ]
    }
  ]
}
```

- **整理ポイント**:
  - 旧 `emotion`（34種絵文字ID必須）＋旧 `acting_description` の二重指定を廃止し、話者の `default_style` ＋ 発話ごとの `style`（→ `style_caption`）と `tts_text` 内の v5 タグ（`[...]` / `<...>`）へ一本化する。
  - ルビ規則（青空文庫形式 `｜親文字《読み》` 正規化、作者ルビ必須採用、AI追加ルビ `added_ruby` の `auto` / `kana` / `surface` 管理）と `notes`（TTS非送信メモ）は Koebuta v3 の完成された仕組みをクリーンに継承する。

---

## 4. 今後の作業ステップ（新チャットでの進行順）

### Step 0：GitHub 非公開リポジトリ作成と初期骨格の用意（最初のステップ前半）
1. `gh repo create karin-tsumugi-lab/IroButa --private` で非公開リポジトリを作成し、`<workspace>/IroButa` を初期化する。
2. `koebuta-colab` から無改修または軽微なリネームで流用できる優良資産を整理する：
   - `audio_mix/irodori_mix.py` & `test_audio_mix.py`（前方定位・外部定位化・ツインASMR同時発話対応済みの標準ライブラリ製48kHzミキサー）
   - `cli/irodori_concat.py`（章別WAV結合）
   - Colab セッション接続・常駐サービス制御・アトミックJSON・青空ルビ文字列パーサのコア部分

### Step 1：Colab T4 での `Irodori-TTS-v5-Small` 実機調査＆短文生成ベンチマーク（最初のステップ後半・最重要）
スキーマおよびプロンプトの文字数規約を確定させるため、本体実装の前に Colab 上で上流 `Aratako/Irodori-TTS`（v5対応版）を動かして以下を実測する：
1. **ランタイム・内部構造・VRAM実測**:
   - 上流最新コミットにおける `RuntimeKey` / `SamplingRequest` の正確なフィールド一覧と CFG パラメータ既定値
   - 使用コーデック（DACVAE）・トークナイザー・SilentCipher 電子透かしのリビジョンおよびハッシュ確認
   - `runtime.model` の内部属性名（Text側 ModernBERT / Projector / Norm）と拡張 `vocab_size`、`model.safetensors` のテンソルキー一覧の確認（Step 3 の `auto_select` 移植用）
   - Colab T4（15GB VRAM）でのロード時・推論時ピークVRAM計測（FP32 / BF16 の比較）
2. **v4.1 で課題だった「短文生成テスト」（WAV回収＆確認）**:
   - **ケースA（極短文 2〜6文字・タグなし素読み）**: 「ええ。」「なに？」「嘘……」「ふふっ。」
   - **ケースB（極短文＋v5インライン／スコープタグ）**: `[softly]ええ。`, `[surprised]なに？`, `[soft breathy giggle]ふふっ。`, `<whisper>ねえ、起きて。</whisper>`
   - **ケースC（短文 7〜15文字＋`style_caption`）**: 「おはようございます。」「ダメですわ。」（VoiceDesign と Clone の双方）
   - **ケースD（`Preceding Audio` 先行音声継続ありでの短文生成）**: 直前発話を文脈として渡した状態で短い相槌・返答を生成し、尺の破綻（引き伸ばし・反復・異音）抑制効果と声色連続性を比較
3. **判断出力**:
   - 実測結果をご主人様へ報告し、`IrobutaSchemaV5.0` の推奨文字数レンジ（下限・上限）と既定推論パラメータ（精度・steps・CFG）を確定する。

### Step 2：コアCLI・推論プランナ・v5タグパーサの実装
1. 依存バージョン固定（`environments.py`, `tts_dependencies.py`, `uv.lock` スナップショット）。
2. `IrobutaSchemaV5.0` バリデータ＆プランナ実装（単一パイプライン化、`voice_caption` / `style_caption` 分離、オプションの `continuation` 先行音声継続モード実装）。
3. v5タグパーサ実装：
   - `[...]` タグおよび `<tag>...</tag>` スコープタグの構文・開閉バランス検証
   - pixiv ルビ `[[rb:親 > 読み]]` との非衝突保証
   - 読み上げ文字数カウントからの英語タグ除外、`tts_parts` 分割時のタグ切断防止

### Step 3：追加ルビ自動判定（`auto_select`）の v5 適合と閾値再キャリブレーション
1. `RuntimeSpanScorer` / `StandaloneSpanScorer` を v5-Small の拡張語彙 Text ModernBERT ＋ Projector 構造へ適合させる。
2. 評価テキストから v5 インライン／スコープタグを安全に除去してスパン位置を合わせる処理を実装。
3. v5 重みでのコサイン類似度スコア分布を計測し、自動仮名化閾値（旧 `0.8327` / `0.65`）を再設定する。

### Step 4：シナリオプロンプト群・HTMLエディタ・周辺キットの整備
1. **プロンプト＆仕様書一式**: `01_SPEC_SHEET.md`, `02_CHAT_PROMPT.md`, 長編・ルビ・エージェントアドオン、`ASMR_PRODUCTION_GUIDE.md` を `IrobutaSchemaV5.0`（`style` ＋ v5英語タグ規則）へ全面改訂。
2. **Scenario Inspector（HTMLエディタ）**: v5タグ挿入パレット（`[pause]`, `[soft sigh]`, `[soft breathy giggle]` 等）および選択範囲の `<whisper>...</whisper>` / `<emphasis>...</emphasis>` 囲み機能、タグバッジ表示、タグ除外文字数カウンタへ刷新。
3. **周辺ツール移植**:
   - `voice_kit`: 12プリセットを `voice_caption` と `style_caption` に分離して v5 対応化。
   - `audio_mix`: バイノーラル・ツインASMRミキサーを `IroButa` の出力構成に統合。
   - `fast/`（任意）: 即時発話パイプラインの v5 タグ対応（および高速蒸留版 `v5-Small-MF` の検証）。

---

## 5. 新チャット開始時の指示テンプレート

新しいチャットでは、以下の一文を貼るだけで作業を再開できます：

> `irobuta_v5_plan.md` を読んで、Step 0（`karin-tsumugi-lab/IroButa` 非公開リポジトリ作成）と Step 1（Colab T4 での `Irodori-TTS-v5-Small` 短文生成テスト・VRAM・内部構造確認）から進めて。
