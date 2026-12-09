# 03A 長編シナリオ化追加指示（IroButa v5）

一度に全文を出力できない長編作品を章・場面単位で分割制作する際、[02_CHAT_PROMPT.md](02_CHAT_PROMPT.md) に追加して渡します。

## 追加する指示

```text
【長編の分割処理と結合ルール（IrobutaSchemaV5.0）】
1. 全体像の把握：全文を通読できる場合は先に通読し、長大な場合は目次・あらすじ・処理済み範囲から暫定方針を立てます（未読範囲を推測で理解済みにしない）。
2. 章単位の完全出力：1回につき指定された章・場面の独立した `"schema": "IrobutaSchemaV5.0"` JSON（`speakers` と該当章 `segments`）を出力します。前後の文脈範囲を重複させたり、途中で切れた不完全JSONを返したりしないでください。
3. IDの一貫性：
   - 同一話者の `speaker_id`, `voice_caption`, `default_style` は全章で完全一致させます（一人朗読は全編1つの `speaker_id`）。
   - 発話IDは `c01_t0010`, `c02_t0010` のように章接頭辞を付け、全章統合（`cli/irodori_concat.py`）やミキシング時に重複しないようにします。
   - **章をまたぐ `continuation: true` は禁止**：各章の先頭発話は必ず独立生成（`continuation` なし）とします。
4. 2 MiB転送上限の配慮：`cli/irobuta_generate.py` は計画JSONを 2 MiB 上限でColabへ転送するため、1章あたり数万文字規模を目安に分割し、`source` は元原稿ファイルを別途保持できる場合はJSONから省略して構いません。
5. 引き継ぎメモ（JSON外枠で簡潔に提示）：
   - 話者一覧（`speaker_id` / `voice_caption` / `default_style`）
   - 全体・今章のスタイル演出、よく使うv5タグ、次章へ引き継ぐトーン
   - 確定した固有名詞・ルビ表、許可済み見出し改変記録
   - 完了範囲と次回開始箇所
```
