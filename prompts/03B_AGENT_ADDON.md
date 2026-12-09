# 03B ファイル操作可能なエージェント向け追加指示（IroButa v5）

ファイル操作・コマンド実行が可能な AI エージェントへシナリオ制作や音声生成を依頼する際の補足モジュールです。全体の制作手順は [docs/AGENT_WORKFLOW.md](../docs/AGENT_WORKFLOW.md) に従います。

- シナリオ生成時は [01_SPEC_SHEET.md](01_SPEC_SHEET.md) と [02_CHAT_PROMPT.md](02_CHAT_PROMPT.md) の規則（`"schema": "IrobutaSchemaV5.0"`, `voice_caption` / `default_style` 分離, v5英語タグ, 旧v3キー排除）を厳守してください。
- エージェント自身の実行環境でコード（Python 等）を使える場合、`added_ruby` の `start` / `end` オフセットは暗算せず必ずコードポイント添字 `text[start:end] == surface` を機械検証してください。
- シナリオJSONと `settings.json` を書き出した直後、必ず以下を実行して構文・タグ・ルビ・文字数警告・`continuation` 依存をローカル検証してください（GPU不要・Colab非接続）：

```bash
python3 cli/irobuta_generate.py \
  --scenario works/my_book/scenario.json \
  --settings works/my_book/settings.json \
  --dry-run
```

- `--dry-run` の標準エラー（`WARNING ...`）と標準出力JSONの `requests` / `diagnostics` / `ruby_pending` を確認し、エラーが0件になるまで修正してください。
- 依頼範囲が「シナリオ作成まで」の場合は `--dry-run` 成功をもって報告完了とし、利用者の許可なく Colab GPU 生成を開始しないでください。
