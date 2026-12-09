# Colab・Colab CLI の利用条件（IroButa）

Google Colab CLI を通じて GPU ランタイムを利用する際は、必ず Google Colab の最新の利用規約および追加利用規約を確認・遵守してください。

- [Google Colab CLI 公式リポジトリ（Legal & Privacy）](https://github.com/googlecolab/google-colab-cli#legal--privacy)
- [Colab 追加利用規約](https://research.google.com/colaboratory/tos_v5.html)
- [Colab 公式FAQ（制限行為・リソース制限）](https://research.google.com/colaboratory/faq.html#limitations-and-restrictions)

## 対象バージョン（Google Colab CLI `v0.7.5` 固定）

- IroButa の CLI（`cli/`）および参照音声作成キット（`voice_kit/`）は **Google Colab CLI `v0.7.5` 専用** です。
- **`0.8.0` 以降では動作しません。** 実行時に新しいバージョンの通知が表示されても **`colab update` を実行しないでください**（新規導入時は [v0.7.5 リリース](https://github.com/googlecolab/google-colab-cli/releases/tag/v0.7.5) を使用し、更新通知を消す場合は `~/.config/colab-cli/settings.json` に `"enable_update_check": false` を設定してください）。

## 運用上の遵守事項

1. **無料枠・CU残高0での自動運転制限**：無料または正の CU 残高がない管理ランタイムには追加制限があります。IroButa CLI はこれらの制限・切断・アカウント上限を回避するためのツールではありません。
2. **有料プランでも残る禁止行為**：deepfake の作成、権限や本人同意のない声質複製、複数アカウントによる上限回避、偽のアクティブ維持による切断回避は禁止されています。
3. **権限と承認**：参照音声および入力原稿の著作権・利用許諾、アカウントへのログイン・規約同意・課金判断は必ず利用者本人が管理します。トークンや Cookie を設定ファイルやリポジトリへ保存しないでください。
4. **中断対策**：長時間生成では不意の切断に備え、章単位での分割生成と `pipeline.json` / `recovery_command.json` を用いた安全な回収を推奨します。
