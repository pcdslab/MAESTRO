"""The search engines the app knows, in one place: internal key -> name shown to the user.

The key is also the engine's folder name under the workspace (paths.engine_output_dir) and the
intent the router returns. To add an engine, add it here, then give it a runner in
ui/main.py (_SEARCH_FUNCTIONS) and a result prompt in ollama_client.RESULT_EXPLAIN_SYSTEM_PROMPTS.
Kept free of heavy imports: run_history and the restore dialog use it at startup.
"""

DISPLAY_NAMES = {"specollate": "SpeCollate", "proteorift": "ProteoRift"}
ENGINE_KEYS = tuple(DISPLAY_NAMES)
DEFAULT_ENGINE = "specollate"
