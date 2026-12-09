# 第三者のコード・モデルと利用条件

IroButa 独自部分の用途制限付きライセンス（[LICENSE](LICENSE)）は、第三者が別ライセンスで提供している部分の許諾を変更しません。

## Irodori-TTS のコード・依存スナップショット

- 提供元: Aratako / https://github.com/Aratako/Irodori-TTS
- ライセンス: MIT
- 著作権表示およびライセンス全文: [LICENSES/Irodori-TTS-MIT.md](LICENSES/Irodori-TTS-MIT.md)

本リポジトリは再現性確保のため上流の依存定義スナップショット（`cli/dependency_snapshot/irodori/pyproject.toml`, `uv.lock`）を同梱し、CLI は Colab GPU ランタイム上で `Aratako/Irodori-TTS` を取得して利用します。Irodori-TTS 由来のコードを複製・改変・再配布する場合、その部分の MIT ライセンスと著作権表示を保持してください。IroButa の用途制限を、上流の MIT ライセンス自体の制限と説明してはなりません。

## モデル（実行時取得・本リポジトリでは非再配布）

モデルの重みを本リポジトリで再配布するものではありません。CLI の実行時に Hugging Face から取得されます。それぞれの配布元のライセンス・利用条件を確認してください。

- **Irodori-TTS v5-Small**: https://huggingface.co/Aratako/Irodori-TTS-v5-Small
  - ライセンス: MIT（コード・モデル重み）
  - モデルカードには MIT 表記に加え、**無断の声の複製・なりすまし禁止**（明示的な同意のない話者の声の複製・模倣禁止）および **人を欺く合成音声・誤情報（ディープフェイク）生成禁止** の倫理的制限が記載されています。
- **Semantic-DACVAE-Japanese-32dim**: https://huggingface.co/Aratako/Semantic-DACVAE-Japanese-32dim
  - ライセンス: MIT

## 外部ツール・依存ライブラリ（本リポジトリでは非再配布）

- **Google Colab CLI**（対象版: `v0.7.5`）: https://github.com/googlecolab/google-colab-cli
  - ライセンス: Apache License 2.0（ホスト側で利用者が別途導入して使用）
- その他の Python 依存ライブラリは Colab ランタイム上で `uv.lock` に従ってインストールされます。各パッケージのライセンスはそれぞれの配布元に従います。

## 原稿・参照音声・効果音素材について

コード・モデル・依存ライブラリ・原稿・参照音声・効果音素材・生成物を同一のライセンスだと扱わないでください。利用する原稿の著作権、参照音声の話者許諾、市販・配布効果音素材の利用規約、および Google Colab の利用規約（[docs/COLAB_USAGE.md](docs/COLAB_USAGE.md)）は利用者が別途確認する責任を負います。

ここでの要約は各配布元の原文に代わるものではありません。モデルや依存関係を変更する場合は、その版の条件を改めて確認してください。
