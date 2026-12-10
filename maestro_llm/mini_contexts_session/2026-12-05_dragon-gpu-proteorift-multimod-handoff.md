# Handoff: running the ProteoRift experiment on the FIU Dragon GPU cluster (2026-12-05)

You are reviewing another agent session. Your task: **propose an approach** (do not implement until the user
approves) for the experiment described in §1, using what is already set up on the cluster (§3). Answer the
user in Russian; the user is new to terminals, so give copyable commands with one-line explanations. Read
`AGENTS.md` (repo root) first: no `git add/commit/push`, no PyInstaller build, `compileall` + offline tests
after every code edit, never claim something works without fresh command output. The agent has **no SSH
access** to the cluster (BatchMode SSH test: `Permission denied (publickey,password,hostbased)`); the user runs
every server command in a VS Code Remote-SSH terminal and pastes the output.

---

## 1. What the user wants now (latest instruction, overrides earlier plans)

- The desktop app (PyQt6 GUI, Ollama, chat) stays **Mac-only**. Do not run the GUI on the server.
- The server is used **only for one experiment**: verify that our ProteoRift modifications work correctly by
  running ProteoRift on the drosophila **FASTA** dataset, both without mods and with **several variable
  modifications in one run**, and checking the model's outputs (PSMs/scores/FDR).
- All computation for that experiment runs on the server (GPU through SLURM); only result files come back to
  the Mac. The user does not want extra manual steps.
- Ambiguity to clarify with the user: "проверить ответы модели" most likely means the ProteoRift/SpeCollate
  outputs (`.pin` scores, `mod=0/1` predictions, Percolator q-values), not the app's LLM. Confirm.

## 2. Rejected / rolled-back plans in this session (do not re-propose without a new reason)

1. **Percolator on the Mac** from copied `target.pin`/`decoy.pin` (to keep Crux 4.3.2): rejected by the user
   ("лишние шаги не нужны").
2. **Running the whole PyQt app on a compute node and showing it on the Mac via Qt's VNC platform plugin**
   (`QT_QPA_PLATFORM=vnc`, SSH tunnel, Linux Ollama 0.40.21 + `qwen3:14b` in `~`, `~/run_app.sh`): the user
   cancelled it and asked to roll it back. Rollback commands were given to the user (see §6); whether the user
   had executed any of those steps is **unknown**.

## 3. Cluster facts (verified by the user's command output unless marked)

- Lab rules (`/Users/kendrickcharka/Downloads/Compute-Resources.docx`): no Python/heavy work on the login
  node; jobs only through `sbatch`/`srun`; large data belongs in `/disk/raptor-array/<user>`. Dr. Saeed said:
  "You can do the work on your home directory for now." No raptor-array folder exists yet.
- User `kkali012`; `~/.ssh/config` on the Mac has `Host dragon` (`dragon.cs.fiu.edu`, login node, no GPU).
  Compute nodes `dragon-compute-01..06`, 2x NVIDIA RTX A6000 (48 GB each), driver 575.57.08 / CUDA 12.9.
- Home is `/disk/dragon-storage/homes/kkali012` on the login node and `/lclhome/kkali012` on compute nodes
  (same files) -> always use `~`/`$HOME`. `dragon-storage` is 96% full (687 GB free): keep installs small.
- OS Ubuntu 20.04, **glibc 2.31**. Module system only has python-3.8.12. Compute nodes have internet
  (urllib to huggingface -> 200); `curl` missing on nodes, `wget`/`unzip` present.
- SLURM sets `CUDA_VISIBLE_DEVICES` per job; ProteoRift forces `gpu_device = 0`
  (`src/proteorift/run_search.py:87`), which maps to the allocated GPU, so this is fine.

### Installed in `~` (no sudo)
- Miniforge (conda-forge; chosen over Miniconda for licensing) at `~/miniforge3`, env **`lab`** = Python 3.12.
- `torch==2.8.0` cu128: `srun -N 1 -G 1 ~/miniforge3/envs/lab/bin/python -c "import torch..."` printed
  `2.8.0+cu128 True NVIDIA RTX A6000` (verified).
- Other deps: `grep -v -e '^torch' -e '^PyQt6' ~/desktop_app/requirements.txt | $PIP install --no-cache-dir -r /dev/stdin PyQt6==6.9.1`
  (PyQt6 6.10+ Linux wheels need glibc 2.34; only `QtCore` is imported in this path via `core/paths.py`).
  **Not confirmed** that this install finished without errors.
- Code at `~/desktop_app` (`src`, `data` with the drosophila MGF+FASTA, `requirements.txt`,
  `scratch/proteorift_measure.py`). `run.py` may also be there if the user ran a cancelled step.
- `~/desktop_app/scratch/measure.sbatch` (written by the user from the agent's instructions; exact content
  not re-checked): job `pr_measure`, `--gpus=1`, logs `logs/%x-%j.out/.err`,
  `PY=$HOME/miniforge3/envs/lab/bin/python`, two runs `... dros vendored app s2_dros_none_current` and
  `... --order h1 s2_dros_none_h1`, each `| tee log_*.txt`. It previously had `export CRUX_BIN=...` pointing to
  Crux 4.3.2. **Not submitted yet.**
- Not run yet (pre-check suggested to the user):
  `cd ~/desktop_app && srun -N 1 -G 1 ~/miniforge3/envs/lab/bin/python -c "import sys; sys.path.insert(0, 'src'); import proteorift; from proteomics_assistant.search import proteorift_runner, percolator_runner; print('imports ok', proteorift.__file__)"`

### Crux / Percolator (FDR) on the server: the open problem
- Crux **4.3.2** Linux build (`~/crux/crux-4.3.2.Linux.x86_64/`) does **not** run: `GLIBC_2.32/2.33/2.34 not
  found`, `GLIBCXX_3.4.29`, `CXXABI_1.3.13 not found`. glibc cannot be fixed with conda or `LD_LIBRARY_PATH`.
- Crux **4.2** from bioconda (`crux-toolkit-4.2-h9ee0642_0.tar.bz2`, sha256
  `2b58797f3e3b3d9ab178c028202b64efaac4a2e7cbcae838a9f58fdbb837ca12`) was downloaded and inspected on the Mac:
  max `GLIBC_2.29`, `GLIBCXX_3.4.26`, needs `libgomp` -> should load on glibc 2.31. **Not run on the server.**
  Caveat: Percolator in 4.2 is older than in 4.3.2, so q-values may differ from the Mac baselines below.
- If FDR fails, the search still succeeds: `percolator_runner.run_percolator` catches the Crux error
  (`percolator_runner.py:158`) and the summary gets `fdr_error`; `.pin` files are still written.
- `find_crux()` checks the `CRUX_BIN` env var first (`search/crux_manager.py:52`). If no Crux is found,
  `ensure_crux` downloads the **Mac** build into `~/.local/share/ProteomicsAssistant/crux` (useless on Linux).
- Other untested options: Apptainer/Singularity (`which apptainer singularity` not run), building Crux from
  source.

## 4. Code facts that matter for "several mods in one run"

- The app path **rejects more than one mod**: `proteorift_runner._mods_error` (`src/proteomics_assistant/search/proteorift_runner.py:64-73`)
  returns an error for `len(mods) > 1`, so `proteorift_measure.py` (which calls `run_proteorift`) cannot
  test multi-mod as-is. `MOD_LETTERS = {"oxidation": "o", "acetyl": "a", "phospho": "p"}` (`:61`).
- The vendored engine itself accepts a list: `ProteoRiftSearch(mods=['o','a','p'])`
  (`src/proteorift/search.py:42-71`); `_selected_mods` narrows `config.Mods` for the run (`:27-36`);
  generated config has `use_mods: {bool(self.mods)}` and **`num_mods: 1`** (`:117,136`), i.e. at most one
  modified residue per peptide (`pepdataset.add_mods`, `pepdataset.py:150-160`). `C`->`Cc` (fixed +57 as a
  token) is always applied (`pepdataset.py:196`).
- `config.Mods` = `o` on M, `a` on N-term (`nt`), `p` on S/T/Y (`src/proteorift/src/atlesconfig/config.py:81-85`).
  `AAMass`/`ModCHAR` keep all letters; vocab must stay <= 30 (SpeCollate `embedding.weight` (30, 512)).
- Why "one mod" exists: on the Mac (24 GB unified memory, MPS) `o+a` and `o+a+p` ran out of GPU memory
  (**user-reported, not measured by an agent**). Peptide DB sizes (measured): none 341,937; `o` 472,165;
  `a` 671,912; `p` 1,285,923; `o+a` 802,140; `o+a+p` 1,746,126. The A6000 has 48 GB, so multi-mod may fit;
  unverified.
- Server timings are not comparable with Mac runs (Mac CPU 12-16 min per drosophila search); compare runs only
  within the same node/job.
- `proteorift_measure.py` args: `<sample|dros> <pip|vendored> <app|cpu|mps> <label> [mod] [--order current|h1|h2|h0]`;
  writes `summary_<label>.json` to cwd with DB sizes, per-step times, `final_device`, `success`,
  `target_beats_decoy_top1`, `fdr_table`, q<=0.01/0.05 PSM counts, mod PSM counts. On a CUDA node use
  device `app` (`pick_device()` returns `cuda`; the Ollama/MPS check only runs for `mps`,
  `search_common.py:65`).
- Related unfinished work: `docs/prompts/2026-11-30_specollate_token_order.md` (which token order SpeCollate
  was trained with; `--order h1` etc.). The planned server job was Stage 2 of that task.
- Possible clash (unverified): `master_port: 12355` is fixed (`search.py:118`, `run_search.py:342`); two
  ProteoRift processes on the same node at once might collide. Run them sequentially in one job.

### Mac baselines (drosophila, Crux 4.3.2, current token order)
- q <= 0.05 target PSMs: none **533**, oxidation **447**, acetyl **488**, phospho **449**; q <= 0.01 = 0 in all.
- Oxidation: target beats decoy (top-1, same spectrum) in 49.8% of spectra.

## 5. Questions the next agent should settle with the user

1. Exact runs: e.g. `none`, single mods, `o+a`, `o+a+p`, and which `--order`.
2. How to allow several mods only for the experiment without changing app behavior (the app keeps
   "one mod max"): e.g. a scratch-only bypass in `proteorift_measure.py` vs. a code change. Do not change
   `src/` without approval.
3. FDR on the server: Crux 4.2 (bioconda) vs. no FDR vs. something else; and whether 4.2's q-values are
   acceptable next to the 4.3.2 baselines.
4. What counts as "the mods work correctly" (e.g. modified PSMs at q <= 0.05, `mod=1` predictions, target-vs-decoy
   win rate, mass deltas in `.pin`).

## 6. Rollback of the cancelled VNC/full-app plan (commands given to the user; run on Dragon)

Each line is safe even if the step was never done:
```bash
rm -f ~/run_app.sh
rm -rf ~/ollama ~/ollama-linux-amd64.tar.zst
~/miniforge3/bin/conda remove -n lab -y zstd
rm -f ~/desktop_app/run.py
rm -rf ~/.local/share/ProteomicsAssistant/crux
```
The `crux` conda env (Crux 4.2) was part of the cancelled plan but is also an FDR option for the experiment;
the user decides whether to keep it (`~/miniforge3/bin/conda env remove -y -n crux` removes it).

Full cleanup of everything ever installed for this work (only if told to):
`rm -rf ~/miniforge3 ~/.conda ~/crux ~/desktop_app ~/.local/share/ProteomicsAssistant ~/.cache/ProteomicsAssistant ~/.cache/matplotlib ~/.cache/torch`
(keep `~/.vscode-server` and `~/.ssh`).

## 7. State of the Mac repo

- No repo files were changed in this session. `git status` shows earlier, unrelated uncommitted edits
  (dated 2026-11-21): `src/proteomics_assistant/llm/ollama_client.py`, `src/proteomics_assistant/sandbox/code_sandbox.py`,
  `tests/test_reliability.py`, plus untracked docs. Leave them alone.
- Only file written in this session: this handoff.
