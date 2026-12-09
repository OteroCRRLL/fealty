"""Build fealty.zip for a release: the code of a tag plus Fealty's shared Google client.

    uv run python scripts/build_release.py 0.4.0

``shared-client.toml`` (git-ignored, never committed) is added to the zip so that installs from
a release can "Connect with Google" in one click. Without it the build stops: a release without
the shared client would send every new user to the 15-minute setup.
"""

from __future__ import annotations

import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHARED_CLIENT_FILE = "shared-client.toml"
OUTPUT = ROOT / "fealty.zip"


def build(version: str, output: Path = OUTPUT) -> Path:
    shared = ROOT / SHARED_CLIENT_FILE
    if not shared.is_file():
        sys.exit(f"{SHARED_CLIENT_FILE} is missing: copy it into {ROOT} first.")
    google = tomllib.loads(shared.read_text(encoding="utf-8")).get("google", {})
    if not (google.get("shared_client_id") and google.get("shared_client_secret")):
        sys.exit(f"{SHARED_CLIENT_FILE} has no shared_client_id / shared_client_secret.")
    prefix = f"fealty-{version}/"
    subprocess.run(
        ["git", "archive", "--format=zip", f"--prefix={prefix}", "-o", str(output), f"v{version}"],
        cwd=ROOT,
        check=True,
    )
    with zipfile.ZipFile(output, "a", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.write(shared, prefix + SHARED_CLIENT_FILE)
    print(f"{output.name}: tag v{version} + {SHARED_CLIENT_FILE}")
    return output


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Usage: uv run python scripts/build_release.py <version, e.g. 0.4.0>")
    build(sys.argv[1])
