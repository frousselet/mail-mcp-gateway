"""Fetch the embedding model of the search by meaning, for the Docker image.

Run by the Dockerfile with the build arguments as environment variables:
MODEL_REPO, MODEL_REVISION (a commit, never a branch), MODEL_FILE,
MODEL_SHA256, TOKENIZER_FILE, TOKENIZER_SHA256, MODEL_DIMENSIONS,
MODEL_POOLING, MODEL_QUERY_PREFIX, MODEL_PASSAGE_PREFIX. Each file is checked
against its SHA-256: a file that changed upstream stops the build instead of
reaching the image. Writes model.onnx, tokenizer.json and model.json (see
mail_mcp.semantic.ModelInfo) into the directory given as argument.
"""

import hashlib
import json
import os
import sys
import urllib.request
from pathlib import Path

BASE = "https://huggingface.co"


def fetch(repo: str, revision: str, name: str, digest: str, target: Path) -> None:
    url = f"{BASE}/{repo}/resolve/{revision}/{name}"
    partial = target.with_name(target.name + ".part")
    sha = hashlib.sha256()
    with urllib.request.urlopen(url, timeout=120) as response, partial.open("wb") as out:
        while chunk := response.read(1 << 20):
            sha.update(chunk)
            out.write(chunk)
    if sha.hexdigest() != digest:
        partial.unlink()
        sys.exit(f"{url}: SHA-256 {sha.hexdigest()}, expected {digest}")
    partial.rename(target)
    print(f"{name}: {target.stat().st_size} bytes, SHA-256 checked")


def main() -> None:
    env = os.environ
    target = Path(sys.argv[1])
    target.mkdir(parents=True, exist_ok=True)
    repo, revision = env["MODEL_REPO"], env["MODEL_REVISION"]
    if len(revision) != 40:
        sys.exit("MODEL_REVISION must be a full commit hash")
    fetch(repo, revision, env["MODEL_FILE"], env["MODEL_SHA256"], target / "model.onnx")
    fetch(repo, revision, env["TOKENIZER_FILE"], env["TOKENIZER_SHA256"],
          target / "tokenizer.json")
    manifest = {
        "name": repo,
        "revision": revision,
        "file": env["MODEL_FILE"],
        "source": f"{BASE}/{repo}/tree/{revision}",
        "dimensions": int(env["MODEL_DIMENSIONS"]),
        "pooling": env["MODEL_POOLING"],
        "query_prefix": env.get("MODEL_QUERY_PREFIX", ""),
        "passage_prefix": env.get("MODEL_PASSAGE_PREFIX", ""),
    }
    (target / "model.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(json.dumps(manifest))


if __name__ == "__main__":
    main()
