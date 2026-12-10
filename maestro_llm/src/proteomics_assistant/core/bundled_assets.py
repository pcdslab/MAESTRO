"""Model weights and the sample dataset shipped inside the .app (Contents/Resources).

They are read straight from the bundle, so the app needs no network for them and nothing is
copied onto the disk; they go away together with the .app. In development, the same files
are expected under desktop_app/resources/ (filled by scripts/prepare_bundle_assets.py). If they are
missing there, the engines download them from HuggingFace into the app's own cache folder,
never into ~/.cache.
"""

from pathlib import Path

from proteomics_assistant.core import paths

# Pinned HuggingFace revisions and the SHA-256 of every file (checked by prepare_bundle_assets.py
# before a file is put into resources/).
ASSETS = {
    "proteorift_weights": {
        "repo": "SaeedLab/ProteoRift",
        "repo_type": "model",
        "revision": "61ed036f4027104a3121ae2a837e2e3d66e67676",
        "file": "pytorch_model.bin",
        "dest": "models/proteorift/pytorch_model.bin",
        "sha256": "b93faf6c60e1c50199959070e1feaa31f43043eb5225e621a20952f96640365b",
    },
    "specollate_weights": {
        "repo": "SaeedLab/SpeCollate",
        "repo_type": "model",
        "revision": "881ee9df334b2e8f13470c68d7dc2d4951254712",
        "file": "specollate_model_weights.pt",
        "dest": "models/specollate/specollate_model_weights.pt",
        "sha256": "e2c9f875d0e2f267dca47a4f4daf127cdcfd0417bbaee54cd440f2a6730ea75b",
    },
    "sample_fasta": {
        "repo": "SaeedLab/sample-data-msms-search",
        "repo_type": "dataset",
        "revision": "3cd99fa95a791f06d84cddb8f580a561cb667fc0",
        "file": "raw/peptide_database/human-peptidome-subset.fasta",
        "dest": "sample_data/peptide_database/human-peptidome-subset.fasta",
        "sha256": "a3166f780e44cf97225fd66684fb1ac3a6f2eb334822068f4808ce4fa333db31",
    },
    "sample_mgf_1": {
        "repo": "SaeedLab/sample-data-msms-search",
        "repo_type": "dataset",
        "revision": "3cd99fa95a791f06d84cddb8f580a561cb667fc0",
        "file": "raw/spectra/1DLC012615QE_RRAG_006B_rep2.mgf",
        "dest": "sample_data/spectra/1DLC012615QE_RRAG_006B_rep2.mgf",
        "sha256": "ed18393e9f132464b1829b0299ee6435e58d6cae6ef59ded018d953d70de01a9",
    },
    "sample_mgf_2": {
        "repo": "SaeedLab/sample-data-msms-search",
        "repo_type": "dataset",
        "revision": "3cd99fa95a791f06d84cddb8f580a561cb667fc0",
        "file": "raw/spectra/1DLC012615QE_RRAG_014B_rep1.mgf",
        "dest": "sample_data/spectra/1DLC012615QE_RRAG_014B_rep1.mgf",
        "sha256": "00b6b0ba321fcee5c89da13223690e955a67c882c6cb7cecd20288c12ebd63da",
    },
}


def _bundled(key: str) -> Path | None:
    path = paths.resources_dir() / ASSETS[key]["dest"]
    return path if path.is_file() else None


def hf_cache_dir() -> Path:
    """Fallback download folder (development only), inside the app's own cache."""
    return paths.cache_dir() / "huggingface"


def specollate_weights() -> str:
    found = _bundled("specollate_weights")
    if found:
        return str(found)
    from specollate.search import get_specollate_model_path

    return get_specollate_model_path(cache_dir=str(hf_cache_dir()))


def proteorift_weights() -> tuple[str, str]:
    """(proteorift_model_path, specollate_model_path) - ProteoRift uses both."""
    proteorift = _bundled("proteorift_weights")
    specollate = _bundled("specollate_weights")
    if proteorift and specollate:
        return str(proteorift), str(specollate)
    from proteorift.models import download_models

    return download_models(cache_dir=str(hf_cache_dir()))


def sample_data() -> dict:
    """{"mgf_dir", "peptide_db"} folders of the sample dataset (raw files)."""
    fasta = _bundled("sample_fasta")
    if fasta and _bundled("sample_mgf_1") and _bundled("sample_mgf_2"):
        root = paths.resources_dir() / "sample_data"
        return {"mgf_dir": str(root / "spectra"), "peptide_db": str(root / "peptide_database")}
    from specollate.search import load_sample_data

    return load_sample_data(cache_dir=str(hf_cache_dir()), use_preprocessed=False)


def describe() -> str:
    missing = [key for key in ASSETS if _bundled(key) is None]
    if not missing:
        return "Model weights and sample data are bundled with the app."
    return f"Not bundled (will be downloaded on first use): {', '.join(missing)}"
