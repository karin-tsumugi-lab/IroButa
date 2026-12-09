# IroButa v5 をローカルGPUへ移植する

手元に NVIDIA GPU 環境がある場合、IroButa のシナリオ検査・請求構築ロジックをそのまま活かしてローカル推論へ接続するための構成案内です。Colab 向け公式実行手順は [cli/README.md](../cli/README.md) を参照してください。

## 1. ローカル環境での `Irodori-TTS` 準備

1. [Aratako/Irodori-TTS](https://github.com/Aratako/Irodori-TTS) を使用し、Python 3.12＋PyTorch（CUDA対応）環境を構築します（ピン留め済み依存は `cli/dependency_snapshot/irodori/pyproject.toml` と `uv.lock` を参照）。
2. 使用モデル・コーデックのピン留めリビジョン（`cli/irobuta_cli/environments.py` 定義）：
   - `Irodori-TTS` commit: `2cb61fbec0594815809cb59ed01487b1c7157060`
   - `Aratako/Irodori-TTS-v5-Small` revision: `c3d7e80b0a139367c55c366b1b66106fed10ba06`
   - `Aratako/Semantic-DACVAE-Japanese-32dim` revision: `47376ee24834d7a05a48ebabfe3cde29b3c5e214`
3. T4（15GB VRAM）実測で `fp32` 推論ピーク VRAM は約 `4,609 MiB`、`bf16` より高速かつ高精度であるため、8GB以上のGPUなら `fp32` 実行が推奨されます。

## 2. ホスト側プランナとワーカーの接続点

1. **計画検証（CPUのみで完結）**：
   - `cli/irobuta_cli/planner.py:build_plan(scenario, settings)` で `IrobutaSchemaV5.0` の検査と `requests` 配列（`text`, `voice_caption`, `style_caption`, `ref_wav`, CFG各種, `continuation_from`）が生成されます。
2. **音声生成・継続・WAV組み立て**：
   - `cli/irobuta_cli/jobs.py:generate()` と `assembly()` がキャッシュ照合・`continuation_wav` / `original_text` 配線・無音挿入を受け持ちます。
   - `cli/irobuta_cli/worker.py` の Colab 専用ランタイム呼び出し部分を、ローカルの `InferenceRuntime.from_key(...)` ＋ `SamplingRequest(...)` 呼び出しへ差し替えるだけで同じパイプラインが動作します。
3. **v5 自動ルビ判定（`auto_select`）**：
   - `cli/irobuta_cli/ruby_core.py` の `RuntimeSpanScorer` / `StandaloneSpanScorer`（拡張語彙 `102,414` トークン対応・デフォルト閾値 `0.9124` / `0.8269`・v5タグ除外マッピング内蔵）をローカル `InferenceRuntime` または重みファイルへ接続して利用できます。
4. **即時読み上げ向けの軽量ローカル版**：
   - 単一話者で手元GPU推論を即座に試したい場合は [fast/](../fast/README.md) のパイプラインも利用できます。
