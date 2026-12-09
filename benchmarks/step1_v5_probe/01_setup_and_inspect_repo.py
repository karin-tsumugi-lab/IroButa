import pathlib
import shutil
import subprocess
import sys

print("Python:", sys.version)
print(subprocess.check_output(
    ["nvidia-smi", "--query-gpu=name,memory.total,memory.free,driver_version", "--format=csv"]
).decode().strip())

import torch
print("Torch:", torch.__version__, "CUDA:", torch.version.cuda, "BF16 supported:", torch.cuda.is_bf16_supported())
print("uv:", shutil.which("uv"))

repo_dir = pathlib.Path("/content/Irodori-TTS")
if not repo_dir.exists():
    subprocess.run(
        ["git", "clone", "--depth", "1", "https://github.com/Aratako/Irodori-TTS.git", str(repo_dir)],
        check=True,
    )

commit = subprocess.check_output(["git", "-C", str(repo_dir), "rev-parse", "HEAD"]).decode().strip()
log = subprocess.check_output(["git", "-C", str(repo_dir), "log", "-1", "--format=%H %ci %s"]).decode().strip()
print("Upstream Commit:", commit)
print("Upstream Log:", log)

print("\n--- pyproject.toml ---")
print((repo_dir / "pyproject.toml").read_text(encoding="utf-8"))

print("\n--- irodori_tts files ---")
for p in sorted((repo_dir / "irodori_tts").rglob("*.py")):
    print(" ", p.relative_to(repo_dir))
