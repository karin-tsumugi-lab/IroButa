# 03C 読み上げ文・追加ルビ・v5タグ保護の追加調整（IroButa v5・任意モジュール）

古典表記・難読語・当て字が多い作品、なろう由来の丸括弧（ルビと補足の判別）、あるいは `cli/irobuta_generate.py --ruby-preflight` で要確認（`ruby_review.json`）となった語を後から調整する際に使用します。

## LLMへ追加する依頼文

```text
IrobutaSchemaV5.0 シナリオの「読み（tts_text）」と「追加ルビ（added_ruby）」だけを調整します。
入力シナリオの text、speaker_id、id、発話順、style、continuation、pause_after_ms、notes は変更しないでください。
旧フィールド名（koebuta_added_ruby, emotion, acting_description 等）は使わないでください。

【調整ルール】
1. 読み方針（未指定時はB）：A=作者ルビ中心 ／ B=難読語・固有名詞・旧表記を補助 ／ C=許可範囲で古い表記を tts_text 上で平易化。
2. 原文ルビ・同語展開・v5タグの保全：
   - kakuyomu / narou / pixiv 形式の原文ルビは、青空文庫形式（｜親文字《読み》）で発話全文の tts_text に記述します。
   - 作品中の初出作者ルビと同じ語が後続発話に無ルビで再出現した場合（`--dry-run` の `W_RUBY_UNPROPAGATED` 対象）、および `起上る`・`少かった`・`お願` 等のように送り仮名が省略された旧表記には、`added_ruby` に `"selection": "kana"` を指定して確実に補ってください。
   - 既存の tts_text に含まれる v5 タグ（[pause], [soft sigh], <whisper>...</whisper> 等）は位置・スペル・開閉を変えずにそのまま保持してください。
   - ⚠️ 重要：`added_ruby` の `start` / `end` は v5 タグを除いた原文 `text` の0始まり文字位置（`text[start:end] == surface`）です。CLI は評価時に `tts_text` から v5 タグを安全に除外してテキスト位置を再マッピングします。
3. 追加ルビ（added_ruby）：
   - 形式：`{"start": 開始, "end": 終了, "surface": "表記", "reading": "よみ", "selection": "auto|kana|surface"}`
   - 初出作者ルビの横展開、送り仮名省略の旧表記、確実に仮名で読ませる固有名詞・当て字は `"kana"`、漢字表記を維持する語は `"surface"`、v5自動判定（複数トークン閾値 `0.9124` / 単一トークン閾値 `0.8269`）に委ねる語は `"auto"` とします。
   - 同じ発話に `added_ruby` と `tts_parts` を混在させないでください。

変更が必要な発話の `id` と、更新後の `added_ruby`（および `tts_text` を変更する場合は発話全文の `tts_text`）だけを次の形式で出力してください。変更不要な発話は省略します。
```

## 返答の例

```json
{
  "reading_updates": [
    {
      "id": "t0030",
      "added_ruby": [
        {"start": 0, "end": 2, "surface": "蒲団", "reading": "ふとん", "selection": "kana"}
      ],
      "tts_text": "<whisper>ふとん</whisper>[pause]の中から動きたくないのです。"
    }
  ]
}
```
