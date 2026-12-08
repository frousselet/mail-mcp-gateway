"""Fetch the language model that names the themes of the mail, for the
Docker image.

Run by the Dockerfile with the build arguments as environment variables:
NAMER_REPO, NAMER_REVISION (a commit, never a branch), NAMER_FILE,
NAMER_SHA256, NAMER_LICENCE, NAMER_TEMPLATE. The file is checked against its
SHA-256: a file that changed upstream stops the build instead of reaching the
image. Writes model.gguf and namer.json (see mail_mcp.namer.NamerInfo) into
the directory given as argument.
"""

import json
import os
import sys
from pathlib import Path

from fetch_model import BASE, fetch


def main() -> None:
    env = os.environ
    target = Path(sys.argv[1])
    target.mkdir(parents=True, exist_ok=True)
    repo, revision = env["NAMER_REPO"], env["NAMER_REVISION"]
    if len(revision) != 40:
        sys.exit("NAMER_REVISION must be a full commit hash")
    fetch(repo, revision, env["NAMER_FILE"], env["NAMER_SHA256"], target / "model.gguf")
    manifest = {
        "name": repo,
        "revision": revision,
        "file": env["NAMER_FILE"],
        "source": f"{BASE}/{repo}/tree/{revision}",
        "licence": env.get("NAMER_LICENCE", ""),
        "template": env.get("NAMER_TEMPLATE", "chatml"),
    }
    (target / "namer.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(json.dumps(manifest))


if __name__ == "__main__":
    main()
