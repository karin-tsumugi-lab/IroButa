# IroButa Fast — 単一話者 v5 即時読み上げパイプライン

会話 AI の省トークン台本（`SPEAK_PROMPT_JA.md`）または単一話者の `IrobutaSchemaV5.0` JSON を受け取り、ローカル GPU 上の [`Aratako/Irodori-TTS-v5-Small`](https://huggingface.co/Aratako/Irodori-TTS-v5-Small)（または高速蒸留版 `Aratako/Irodori-TTS-v5-Small-MF`）へ連続投入する単一スクリプトです。

- **Colab 非依存・標準ライブラリ変換**：`--emit-json` と `--plan-only` はホスト標準ライブラリのみで動作し、`emit-json` が出力する JSON はそのまま公式 `cli/irobuta_generate.py --dry-run` でも検証・実行できます（`--continuation-mode` の既定値は `off`）。

---

## GPUなしで試す（リポジトリルートから実行）

```bash
python3 fast/speak_pipeline.py --input fast/reply_example.txt --emit-json
python3 fast/speak_pipeline.py --input fast/reply_example.txt --plan-only
```

---

## ローカル GPU での音声生成

互換性のある `Irodori-TTS` チェックアウトと PyTorch CUDA / `huggingface_hub` / `numpy` / `soundfile` が導入された環境で実行します。

```bash
# Clone モード（参照WAV指定）
python3 fast/speak_pipeline.py \
  --input fast/reply_example.txt \
  --ref voice.wav \
  --out speech_out \
  --irodori-dir /path/to/Irodori-TTS

# VoiceDesign モード + 高速蒸留版 v5-Small-MF テスト
python3 fast/speak_pipeline.py \
  --input fast/reply_example.txt \
  --voice-caption "透明感のある落ち着いた若い女性の声。" \
  --model Aratako/Irodori-TTS-v5-Small-MF \
  --steps 20 \
  --out speech_out_mf \
  --irodori-dir /path/to/Irodori-TTS
```

- 出力先 `--out` には各チャンク `chunk_001.wav` 等と連結音声 `speech.wav` を書き出します。

---

## 検証

```bash
cd fast && python3 -m unittest discover -s tests -v -p "test_*.py"
```
