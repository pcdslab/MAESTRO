# Task: can LoRA / QLoRA fine-tuning of qwen3:14b fix our tool-use failures?

You are a research agent. Decide, with evidence, whether fine-tuning our local model
(`qwen3:14b`) with LoRA or QLoRA is a realistic and worthwhile way to fix the failure described
below, and compare it against cheaper alternatives. **This is an analysis/plan task: do not change
app code, do not train anything long-running, do not run `git add/commit/push`, do not run the
PyInstaller build.** Write your report to
`desktop_app/docs/reports/2026-12-06_qwen14b-lora-feasibility.md` (English). The user reads the
summary in Russian.

Read first: `AGENTS.md` (repo root) — project layout, the architectural rule, sandbox rules,
standing user rules.

---

## 1. The app in one paragraph

`desktop_app/` is a macOS PyQt6 chat app ("Proteomics Assistant") for mass-spectrometry peptide
search. Searches (SpeCollate / ProteoRift) and FDR (Crux Percolator) are deterministic code. A
local LLM, served by Ollama, only (a) classifies intent and (b) answers questions about existing
results by writing Python that runs in a sandbox (`sandbox/code_sandbox.py`, subprocess +
`sandbox-exec`, import allowlist). Only the real stdout/files of that sandbox run count as facts.

## 2. Model and runtime (measured on the user's machine)

- Model: `qwen3:14b` from the Ollama registry, Q4_K_M, 14.8B params, Apache-2.0.
  Set in `src/proteomics_assistant/llm/ollama_client.py` `MODEL_NAME`; the app pulls it through
  `llm/ollama_manager.py` (`pull_model_with_progress`) — a custom model would change distribution.
- Ollama 0.32.1 on 127.0.0.1:11434. Options: `num_ctx=16384`, `think=False` (thinking disabled on
  purpose; it was measured to give the same results but 1.5–4x slower tool turns), Ollama default
  sampling from the model file: temperature 0.6, top_k 20, top_p 0.95, repeat_penalty 1.
  No `num_predict` cap on tool turns.
- Hardware: Apple M4 Pro, 24 GB unified memory, macOS 15.5. Python 3.12 (pyenv) has `torch` and
  `transformers`; `peft`, `mlx`, `mlx_lm` are NOT installed.
- Processes launched by an agent run at background QoS (~1 core), so agent-measured timings are
  not representative. For anything long, give the user a ready command for their own terminal
  (`ollama stop qwen3:14b` first to free GPU memory; `/usr/bin/time -l ... 2>&1 | tee log.txt`).

## 3. How a tool turn works

- One tool only, `run_pandas_code(code: str)` (`ollama_client.PANDAS_TOOL`). The model writes a
  whole Python script as the argument.
- Loop: `llm/workers.py` `ToolChatWorker.run` — up to `MAX_TOOL_ROUNDS = 3` model calls with tools,
  then a forced tools-off summary. A claim guard (`sandbox/claim_guard.py`) rejects answers that
  name files not actually written. New today: if the model ends with a promise ("Let me try…",
  "I will use…") instead of a tool call, it gets exactly one extra round with a nudge
  (`_is_unfinished_promise`, `_PROMISE_NUDGE`).
- When the user attaches an `.mgf` (raw spectra) file, the sandbox gets a code *prelude* that
  pre-defines three Python functions (sources: `sandbox/mgf_spectra.py`, `sandbox/psm_spectra.py`):
  - `read_spectra({scans})` → `{scan: {"title","pepmass","charge","rt","mz","intensity"}}`
  - `read_annotated_spectra({scans}, tolerance=0.02 | tolerance_ppm=20)` → same, plus `"peptide"`,
    `"q_value"`, `"proteins"`, `"tolerance"`, `"matches"` (b/y ions matched deterministically).
    Prints `fragment tolerance …` and `identification unreliable (q-value above 0.01) …`.
  - `list_identified_scans(max_q=0.10, limit=5)` → `[{"scan","peptide","q_value"}, ...]`
  The PSMs come from a past search run matched to the `.mgf`. The sandbox cwd is a separate
  output folder (`workspace/spectra_graphs/<timestamp>`); the run's `.pin` / `percolator/` files do
  **not** exist there and are read-denied anyway.
- System prompt for that turn (`ui/main.py` `_analysis_turn`, ~729–806) =
  `CHAT_SYSTEM_PROMPT` + `ANALYSIS_ADDENDUM_BASE` + note about the .mgf + `MGF_ADDENDUM` +
  `PSM_ADDENDUM`. Measured size: 18,831 chars = **5,067 prompt tokens** (Ollama
  `prompt_eval_count`, system + user + tool schema).
- Known conflict inside that prompt: `ANALYSIS_ADDENDUM_BASE` (generic, written for search-result
  folders) contains a worked example `pd.read_table("percolator/percolator.target.peptides.txt")`
  and many rules about reading `.pin`/`percolator` files with pandas. `PSM_ADDENDUM` later says
  those files cannot be opened here and to use `read_annotated_spectra` instead, with a print-only
  example for exactly this question. The user previously rejected removing the generic pandas
  example from the `.mgf` prompt ("variant 1"); you may still evaluate it as an alternative, but say
  so explicitly.

## 4. The failing task

User attaches `~/Downloads/160829_S_HPFG_01_04_dil1_10.mgf` and asks:
"Which peptide was identified for scan 10717 and how reliable is it?"

Expected: one call like
```python
s = read_annotated_spectra({10717})
for scan, spec in s.items():
    print(scan, spec["peptide"], spec["q_value"], spec["proteins"])
```
then an answer: `C[57.02146]FIVGADNVGSK`, q = 0.0239521, protein `sp|P19889|RLA0_DROME`, and that
the identification is unreliable (q above 0.01).

### Measured results (real app, real model; 24 runs across several prompt revisions today)

Overall 9/24 correct. Split by the model's FIRST tool call:

| First call | Runs | Correct |
|---|---|---|
| `read_annotated_spectra(...)` | 8 | 7 (the 1 miss: generation never ended, >900 s, empty answer) |
| `list_identified_scans(...)` | 1 | 1 (right peptide/q, but said 0.024 is "below 0.01") |
| pandas on `percolator/*.pin` / `.peptides.txt` / `fdr_summary.json` | 13 | 1 |
| pandas `read_table` on the `.mgf` itself | 2 | 0 |

So: **when it picks the right function, the answer is almost always right; the failure is the
choice of approach.** After a wrong first call it usually does not recover: it tries other
`percolator/...` paths, then tells the user the files are missing / suggests running a new search,
or ends with "I will use `read_annotated_spectra`… Let's proceed." without calling it (that last
case is what today's one-retry nudge covers; when it fired live, the model called the tool again
but read `.pin` again).

Other failure modes seen:
- Tool-argument escaping errors: code argument contained literal `\"` / `\t` sequences
  (`sep=\"\t\"`) → `SyntaxError: unexpected character after line continuation character`,
  3 times in a row in one run.
- Degenerate repetition: one run looped "Let me try a different approach… </think>" for 677 s /
  53k chars (no `num_predict` cap). One run hung >900 s.
- Imports outside the allowlist (`import io`).
- Wrong reasoning about the number: "q = 0.024 … below the 0.01 threshold".

### What works (control)

Plot tasks in the same setup pass reliably — last regression 7/7 turns: original annotated-plot
task, "q<0.10" selection, "q<0.01" (correctly reports none), custom colors + 0.05 Da, 20 ppm,
default, plain spectrum. These requests closely match the worked plot example in `PSM_ADDENDUM`.

Raw traces: `/private/var/folders/bl/166f70bx2r9_m2cnr4pt82kh0000gn/T/opencode/*/report.json`
(`fix_*`, `fix2_*`, `llm_*`, `v2_*`, `v2b_*`; `v2b_*` also have `model_log` with every raw model
reply). Harness that drives the real `MainWindow`:
`/private/var/folders/bl/166f70bx2r9_m2cnr4pt82kh0000gn/T/opencode/app_llm_test.py <outdir> <scenario...>`
(scenarios `1_original_then_q 2_colors_tolerance 3_ppm 4_default_and_plain 5_text_question`;
run from `desktop_app/`; 15–95 s per turn). These are in a temp folder — copy what you need.

### Our current diagnosis (verify or refute it)

Not a tool-call *format* problem: Ollama parsed a valid `run_pandas_code` call in essentially
every turn. It is a *policy* problem of a 14B Q4 model with thinking off: in a 5k-token system
prompt with two conflicting instructions, it often follows the earlier, generic, more detailed
pandas/percolator pattern instead of the later task-specific rule. Plus decoding issues
(repetition, no length cap) and occasional escaping errors inside the code argument.

## 5. Questions to answer

1. **Diagnosis.** Is this mainly model capability, prompt design (conflict/length/ordering), tool
   design (one generic "write code" tool instead of narrow tools), or decoding settings? Use the
   traces. Say what a fine-tune can and cannot fix among the failure modes above.
2. **Feasibility of LoRA / QLoRA for Qwen3-14B on this Mac (M4 Pro, 24 GB).**
   - Which stack: MLX-LM (`mlx_lm.lora`, 4-bit QLoRA) vs PyTorch+PEFT on MPS (bitsandbytes has no
     MPS 4-bit) vs renting a cloud GPU. Give memory estimates with the reasoning (base weights at
     4-bit, adapter params for a given rank/target modules, activations at our ~5–6k-token
     sequence length, optimizer state). Say whether 24 GB is enough and at what seq length /
     batch / rank, and cite sources (MLX-LM docs/examples, Qwen docs).
   - Training base: Qwen3-14B HF weights (bf16 or MLX 4-bit), not the Ollama GGUF. Confirm the
     chat template and tool-call format (Qwen3 `<tool_call>` JSON in the Hermes style) used by
     Ollama's `qwen3` template, so training data matches what Ollama sends at inference, including
     `think=False` behaviour (empty think block).
   - Deployment back to Ollama: fuse adapter → GGUF → quantize Q4_K_M → Modelfile, or Ollama
     `ADAPTER` with a safetensors LoRA — check which works for qwen3 in Ollama 0.32.x, and whether
     merging into a Q4 base loses the adapter's effect.
   - Distribution impact: the app currently pulls `qwen3:14b` from the Ollama registry
     (`ollama_manager.py`). What changes for a custom ~9 GB model (hosting, SHA check like
     `core/verified_download.py`, `MODEL_NAME`, license notice).
3. **Training data.** How many examples, of what kind, to fix tool *selection* without hurting
   the general chat / pandas-analysis behaviour (catastrophic forgetting of the other prompts:
   router, result explanation, search-result pandas analysis). Propose a generator: deterministic
   synthetic trajectories (system prompt exactly as the app builds it, user question variants,
   gold tool call, real sandbox output, gold final answer), plus negative/recovery examples (tool
   error → correct next call). Gold answers must come from real sandbox runs, never invented
   (project rule). Estimate data size and training time with stated assumptions.
4. **Evaluation protocol.** A fixed eval set run through the real harness, N ≥ 10 runs per
   scenario (sampling is stochastic at temperature 0.6), covering: the peptide text question
   (several phrasings, several scans), all plot scenarios as regression, plain-CSV analysis of a
   search run (non-.mgf), router classification. Report success rate with confidence intervals.
5. **Cheaper alternatives to compare against, with expected effect and risk** (do not implement;
   you may run quick, small experiments through the harness if they need no app-code change,
   e.g. a direct `/api/chat` call with an edited prompt):
   - prompt: drop or reorder the conflicting generic pandas/percolator text for `.mgf` turns
     (user previously rejected; mention cost/benefit);
   - narrow tools: add a dedicated function-call tool such as `get_identification(scans)` next
     to `run_pandas_code`, so the model chooses a tool name instead of writing code;
   - deterministic pre-step: when a scan is mentioned and PSMs exist, the app calls
     `read_annotated_spectra` itself and puts the real output into the context;
   - tool-error hints: when code touches `percolator/` or `.pin` in an `.mgf` turn, append
     "use read_annotated_spectra / list_identified_scans" to the tool error;
   - decoding: `num_predict` cap on tool turns, `repeat_penalty`, lower temperature, `think=True`
     only for tool turns;
   - other local models that fit 24 GB (e.g. `qwen3:30b-a3b`, `qwen3:8b`, a Qwen coder model) —
     measure, don't assume.
6. **Recommendation.** A ranked plan: what to try first, the expected gain, the cost (hours,
   disk, memory), the risks and new bugs each option could cause, and how to roll it back. Be
   explicit whether LoRA is worth it *now* or only after the cheaper options fail.

## 6. Rules for your work

- Never state a duration, memory figure or success rate without the measurement or the reasoning
  behind it. Mark unverified claims as unverified.
- Don't edit `ollama_client.py` prompt text or any app code; this task produces a report only.
- Don't install packages into the user's Python without asking; propose a venv command instead.
- Don't run fine-tuning yourself; give the user exact commands for their own terminal.
