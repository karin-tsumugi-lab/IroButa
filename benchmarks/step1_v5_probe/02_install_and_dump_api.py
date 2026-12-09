import importlib.metadata
import pathlib
import subprocess
import sys

repo_dir = pathlib.Path("/content/Irodori-TTS")

print("=== Pre-installed key packages ===")
for pkg in ["torch", "torchaudio", "torchcodec", "transformers", "safetensors", "huggingface-hub", "soundfile", "sentencepiece", "dacvae", "silentcipher", "peft"]:
    try:
        print(f"  {pkg}: {importlib.metadata.version(pkg)}")
    except importlib.metadata.PackageNotFoundError:
        print(f"  {pkg}: NOT INSTALLED")

print("\n=== Checking uv.lock ===")
uv_lock = repo_dir / "uv.lock"
print("uv.lock exists:", uv_lock.exists(), "size:", uv_lock.stat().st_size if uv_lock.exists() else 0)

print("\n=== Installing inference dependencies (preserving Colab torch) ===")
pkgs = [
    "dacvae @ git+https://github.com/facebookresearch/dacvae",
    "silentcipher @ git+https://github.com/SesameAILabs/silentcipher.git@d46d7d0893a583d8968ab3a6626e2289faec9152",
    "transformers>=5.12.1,<6",
    "huggingface-hub>=0.34.0",
    "safetensors>=0.7.0",
    "soundfile>=0.12.0",
    "sentencepiece>=0.1.99,<0.2",
    "peft>=0.18.0",
    "pyyaml>=6.0",
    "tqdm>=4.67.3",
]
cmd = ["uv", "pip", "install", "--system", "--no-build-isolation", *pkgs]
res = subprocess.run(cmd, capture_output=True, text=True)
if res.returncode != 0:
    print("uv pip install failed, retrying without --no-build-isolation...")
    print(res.stderr[-1500:])
    cmd = ["uv", "pip", "install", "--system", *pkgs]
    subprocess.run(cmd, check=True)
else:
    print("Install succeeded.")

print("\n=== Post-install versions ===")
for pkg in ["torch", "torchaudio", "transformers", "safetensors", "huggingface-hub", "dacvae", "silentcipher"]:
    try:
        print(f"  {pkg}: {importlib.metadata.version(pkg)}")
    except importlib.metadata.PackageNotFoundError:
        print(f"  {pkg}: NOT INSTALLED")

print("\n=== Dumping request.py & inference_runtime.py key definitions ===")
sys.path.insert(0, str(repo_dir))
import dataclasses
import inspect
import irodori_tts.request as req_mod
import irodori_tts.inference_runtime as rt_mod
import irodori_tts.codec as codec_mod
import irodori_tts.watermark as wm_mod

for name, obj in [("RuntimeKey", getattr(rt_mod, "RuntimeKey", None)),
                  ("SamplingRequest", getattr(req_mod, "SamplingRequest", None))]:
    print(f"\n--- {name} ---")
    if obj is None:
        print("  NOT FOUND")
    elif dataclasses.is_dataclass(obj):
        for f in dataclasses.fields(obj):
            default_repr = repr(f.default) if f.default is not dataclasses.MISSING else (
                f"factory:{f.default_factory}" if f.default_factory is not dataclasses.MISSING else "REQUIRED"
            )
            print(f"  {f.name}: {f.type} = {default_repr}")
    else:
        print(inspect.getsource(obj))

print("\n--- RuntimeKey / SamplingRequest module exports ---")
print("request.py:", [x for x in dir(req_mod) if not x.startswith("_")])
print("inference_runtime.py:", [x for x in dir(rt_mod) if not x.startswith("_")])
print("codec.py constants:", {k: getattr(codec_mod, k) for k in dir(codec_mod) if k.isupper()})
print("watermark.py constants:", {k: getattr(wm_mod, k) for k in dir(wm_mod) if k.isupper()})
