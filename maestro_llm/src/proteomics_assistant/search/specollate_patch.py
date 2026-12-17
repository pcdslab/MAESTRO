"""Memory-efficient monkey-patches for two hot spots inside the third-party
`specollate` pip package (not our code - lives in site-packages).

Vendored here instead of edited in place, so the fix survives `pip install
--upgrade specollate` and stays visible/diffable in this project. Patches are
applied to the *module objects* at call time, so `specollate.search.search()`
picks them up on its next attribute lookup - nothing else about the package
changes.

Two hot spots, matched exactly to how they were found to behave:

1. `specdataset.SpectralDataset` (via `load_specs`) reads every preprocessed
   spectrum `.npy` file into one Python list *eagerly*, in `__init__`, before
   any batching happens. For millions of spectra that alone can be gigabytes
   held in RAM for the whole run. Patched version stores just the file paths
   (sorted exactly like the original) and memory-maps each spectrum's `.npy`
   lazily in `__getitem__`, so at most a batch's worth is ever resident.

2. `dbsearch.runModel` accumulates every batch's embeddings into one
   ever-growing tensor via repeated `torch.cat` - O(n^2) copies, and the full
   (N x embedding_dim) result sits in RAM by the end regardless of how the
   batches were fed in. Patched version pre-allocates an on-disk
   `numpy.memmap` sized (N x embedding_dim) once the first batch reveals the
   embedding width, and writes each batch straight into its slice - never
   holding more than one batch's raw output in memory. Downstream code
   (`dbsearch.search`) slices this like any array and feeds it back through a
   `DataLoader`, which already converts numpy rows to tensors on the fly, so
   it needs no changes.

3. `search()` builds `pep_ds = PeptideDataset(peptide_db)` and
   `dec_ds = PeptideDataset(peptide_db, decoy=True)` back to back, from the
   *same* fasta path - and `PeptideDataset.__init__` unconditionally calls
   `load_peps()` (reads the whole file, dedupes, sorts) every time it is
   constructed. So the identical fasta gets read and parsed from scratch
   twice per search, purely to immediately throw away the second parse and
   derive the decoy list from the (re-parsed) result. Peptide sequences are
   variable-length strings, not a fixed-shape array, so they cannot be
   memory-mapped the way spectra were; the safe win here is to stop doing
   the redundant parse a second time, by caching the parsed+sorted result
   per fasta path and having the decoy dataset reuse it directly.


`torch.no_grad()` is preserved (the original already used it - there was no
gradient buildup to fix), and each batch's output is explicitly
`.detach().cpu().numpy()`'d before being written, dropping it from the
device/graph as early as possible. `torch.mps`/`torch.cuda` `empty_cache()`
is called once per batch to release the freed device memory rather than
letting it sit in the allocator's cache until the run ends.
"""

import re
import sys
import uuid
from os.path import join
from pathlib import Path

import numpy as np
import torch
from tqdm import tqdm

from specollate.src.snapconfig import config
from specollate.src.snapsearch import dbsearch, pepdataset, preprocess, specdataset
from torch.utils import data


class MemmapSpectralDataset(data.Dataset):
    """Drop-in replacement for specollate's SpectralDataset that never holds
    more than one spectrum's array in memory at a time (memory-mapped reads).
    """

    def __init__(self, dir_path):
        in_path = Path(dir_path)
        assert in_path.exists()
        assert in_path.is_dir()

        self.spec_path = join(dir_path, "spectra")
        self.spec_size = config.get_config(section="input", key="spec_size")

        self.means = torch.from_numpy(np.load(join(dir_path, "means.npy"))).float()
        self.stds = torch.from_numpy(np.load(join(dir_path, "stds.npy"))).float()

        charge = config.get_config(key="charge", section="search")
        spec_files = preprocess.verify_in_dir(self.spec_path, "npy")

        spec_ids, spec_paths, masses, charges = [], [], [], []
        for spec_file in spec_files:
            file_name = spec_file.split("/")[-1]
            file_parts = re.search(r"(\d+)-(\d+.\d+)-(\d+).[pt|npy]", file_name)
            spec_id = int(file_parts[1])
            mass = round(float(file_parts[2]), 2)
            l_charge = int(file_parts[3])
            if l_charge > charge:
                continue
            spec_ids.append(spec_id)
            spec_paths.append(spec_file)  # path only - the array is loaded lazily below
            masses.append(mass)
            charges.append(l_charge)

        all_sorts = list(zip(*sorted(zip(spec_ids, spec_paths, masses, charges), key=lambda x: x[2])))
        self.spec_ids = all_sorts[0]
        self.spec_paths = all_sorts[1]
        self.spec_mass_list = all_sorts[2]
        self.spec_charge_list = all_sorts[3]
        print(f"Spectral dataset size: {len(self.spec_paths)} (memory-mapped)")

    def __len__(self):
        return len(self.spec_paths)

    def __getitem__(self, index):
        # mmap_mode="r": the OS pages this in on demand instead of it being
        # a fully materialized array held in a Python list for the dataset's
        # whole lifetime, as the original eager load did.
        np_spec = np.load(self.spec_paths[index], mmap_mode="r")
        ind = torch.LongTensor([[0] * np_spec.shape[1], np_spec[0]])
        val = torch.FloatTensor(np.asarray(np_spec[1]))
        torch_spec = torch.sparse_coo_tensor(ind, val, torch.Size([1, self.spec_size])).to_dense()
        self.means[:32] = 0.0
        self.stds[:32] = 1.0
        return (torch_spec - self.means) / self.stds


# Keyed by resolved fasta directory path; cleared at the start of every apply()
# so a later search over a different (or edited) file never sees a stale entry.
_peptide_cache: dict[str, tuple] = {}


class CachedPeptideDataset(data.Dataset):
    """Drop-in replacement for specollate's PeptideDataset that parses and
    sorts a given fasta directory only once, even though search() builds two
    independent instances (target, decoy) from the same path back to back.

    Peptide sequences are variable-length strings, so - unlike spectra -
    there is no fixed-shape array to memory-map here; this only removes the
    redundant full re-parse, not the two resulting in-memory peptide lists
    (both are genuinely needed at once for the target/decoy search).
    """

    def __init__(self, dir_path, decoy=False):
        in_path = Path(dir_path)
        assert in_path.exists()
        assert in_path.is_dir()

        self.aas = ["_PAD"] + list(config.AAMass.keys())
        self.aa2idx = {a: i for i, a in enumerate(self.aas)}
        self.idx2aa = {i: a for i, a in enumerate(self.aas)}

        self.pep_path = dir_path
        self.vocab_size = len(self.aa2idx)
        print(f"Vocabulary size: {self.vocab_size}")
        self.seq_len = config.get_config(section="ml", key="pep_seq_len")

        cache_key = str(Path(dir_path).resolve())
        cached = _peptide_cache.get(cache_key)
        if cached is None:
            print("Loading peptides...")
            pep_lst, prot_list, pep_mass_lst, pep_modified_lst = pepdataset.load_peps(self.pep_path)
            pep_lst_set = set(pep_lst)
            print(f"peptide list len: {len(pep_lst)}")
            print(f"peptide set len: {len(pep_lst_set)}")
            all_sorts = list(
                zip(*sorted(zip(pep_lst, prot_list, pep_mass_lst, pep_modified_lst), key=lambda x: x[2]))
            )
            cached = (all_sorts[0], all_sorts[1], all_sorts[2], all_sorts[3], pep_lst_set)
            _peptide_cache[cache_key] = cached
        else:
            print("Loading peptides... (reusing already-parsed fasta - same path as target dataset)")

        self.pep_list, self.prot_list, self.pep_mass_list, self.pep_modified_list, self.pep_lst_set = cached

        if decoy:
            self.pep_list, self.prot_list, self.pep_mass_list, self.pep_modified_list = self.get_docoys()

        print(f"Peptide Dataset Size: {len(self.pep_list)}")

    # Unchanged from the original - they only touch self.* attributes, which
    # this class sets up identically, so the original unbound methods work as-is.
    __len__ = pepdataset.PeptideDataset.__len__
    __getitem__ = pepdataset.PeptideDataset.__getitem__
    pad_left = pepdataset.PeptideDataset.pad_left
    get_docoys = pepdataset.PeptideDataset.get_docoys


def _empty_device_cache(device: str) -> None:
    if device == "mps" and torch.backends.mps.is_available():
        torch.mps.empty_cache()
    elif device == "cuda" and torch.cuda.is_available():
        torch.cuda.empty_cache()


def make_streaming_run_model(scratch_dir: Path):
    """Build a runModel replacement that writes embeddings into a memmap
    under scratch_dir instead of concatenating them into one RAM-resident
    tensor. One closure per search run, so each gets its own scratch files.
    """

    def streaming_run_model(loader, s_model, in_type, device):
        with torch.no_grad():
            total = len(loader.dataset)
            out_memmap = None
            offset = 0

            pbar = tqdm(loader, file=sys.stdout)
            pbar.set_description("Running Model...")
            for batch in pbar:
                batch[0], batch[1] = batch[0].to(device), batch[1].to(device)
                if in_type == "specs":
                    out_ = s_model(batch, data_type=in_type)[0]
                elif in_type == "peps":
                    batch[2] = batch[2].to(device)
                    out_ = s_model(batch, data_type=in_type)[0]

                # Cut the result loose from the device/graph immediately -
                # no_grad already prevents a grad graph, this just drops the
                # torch/device wrapper as early as possible.
                out_np = out_.detach().cpu().numpy()

                if out_memmap is None:
                    embed_dim = out_np.shape[1]
                    # peps and decoys are both called with in_type="peps", so the name must
                    # be unique per *call*, not per in_type, or the second call's memmap
                    # would overwrite the first's file and both would read back the same data.
                    memmap_path = scratch_dir / f"{in_type}_{uuid.uuid4().hex}_embeddings.dat"
                    out_memmap = np.memmap(memmap_path, dtype=np.float32, mode="w+", shape=(total, embed_dim))

                batch_len = out_np.shape[0]
                out_memmap[offset : offset + batch_len] = out_np
                offset += batch_len

                del out_, out_np
                _empty_device_cache(device)

            out_memmap.flush()
            return out_memmap

    return streaming_run_model


def apply(scratch_dir: Path) -> None:
    """Monkey-patch the three hot spots for the duration of a search run.

    Safe to call once per run: `specollate.search.search()` looks up
    `specdataset.SpectralDataset`, `dbsearch.runModel` and
    `pepdataset.PeptideDataset` by attribute at call time, so reassigning
    them here is picked up immediately.
    """
    _peptide_cache.clear()
    specdataset.SpectralDataset = MemmapSpectralDataset
    dbsearch.runModel = make_streaming_run_model(scratch_dir)
    pepdataset.PeptideDataset = CachedPeptideDataset
