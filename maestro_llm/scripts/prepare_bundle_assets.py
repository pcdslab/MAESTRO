"""Puts the ProteoRift/SpeCollate weights and the sample dataset into resources/, so the
PyInstaller build ships them inside the .app. Run once before building:

    python3 scripts/prepare_bundle_assets.py

Each file is taken from an existing HuggingFace cache when one is found (e.g. ~/.cache/proteorift),
otherwise downloaded at its pinned revision. Every file is checked against its SHA-256 from
src/proteomics_assistant/core/bundled_assets.py before it is copied; a mismatch stops the script.
"""

import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent  # desktop_app/
sys.path.insert(0, str(HERE / "src"))

from proteomics_assistant.core.bundled_assets import ASSETS  # noqa: E402
from proteomics_assistant.core.verified_download import sha256_file as sha256  # noqa: E402

RESOURCES = HERE / "resources"
KNOWN_CACHES = [Path.home() / ".cache" / "proteorift", Path.home() / ".cache" / "huggingface" / "hub"]


def cached_copy(asset: dict) -> Path | None:
    folder = f"{asset['repo_type']}s--{asset['repo'].replace('/', '--')}"
    for cache in KNOWN_CACHES:
        candidate = cache / folder / "snapshots" / asset["revision"] / asset["file"]
        if candidate.is_file():
            return candidate
    return None


def download(asset: dict) -> Path:
    from huggingface_hub import hf_hub_download

    return Path(
        hf_hub_download(
            repo_id=asset["repo"],
            repo_type=asset["repo_type"],
            filename=asset["file"],
            revision=asset["revision"],
        )
    )


def main() -> None:
    for key, asset in ASSETS.items():
        dest = RESOURCES / asset["dest"]
        if dest.is_file() and sha256(dest) == asset["sha256"]:
            print(f"ok      {key}: {dest.relative_to(HERE)}")
            continue
        source = cached_copy(asset) or download(asset)
        actual = sha256(source)
        if actual != asset["sha256"]:
            sys.exit(f"SHA-256 mismatch for {key} ({source}): got {actual}, expected {asset['sha256']}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dest)
        print(f"copied  {key}: {dest.relative_to(HERE)}")


if __name__ == "__main__":
    main()
