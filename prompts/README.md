# ProofDesk Prompt Registry

All versioned runtime LLM prompts used by ProofDesk are tracked here and documented in [`../AI_DISCLOSURE.md`](../AI_DISCLOSURE.md).

| Prompt File | Version | Role | Runtime Usage |
|---|---|---|---|
| [`invoice_extract_v1.md`](invoice_extract_v1.md) | `1.0` | Layer-2 multimodal invoice & receipt field extraction | Loaded at runtime by `backend/app/pipeline/llm_providers.py` when `GEMINI_API_KEY`, `OLLAMA_BASE_URL`, or `OPENAI_COMPAT_BASE_URL` is configured and the smart cascade escalates a document. |
| [`spreadsheet_column_map_v1.md`](spreadsheet_column_map_v1.md) | `1.0` | Optional fallback header mapper for non-standard Excel/CSV schemas | Reference prompt for mapping ambiguous workbook columns when deterministic header synonyms do not match. |

> **Zero-Key Guarantee:** When no LLM API key is configured, ProofDesk runs 100% offline in **Rules-Only Mode** without calling any external model or loading any prompt. Even when an LLM is enabled, every single proposed field passes through ProofDesk's deterministic **Grounding Gate** (`backend/app/pipeline/grounding.py`) and is rejected to `null` with `ungrounded_reason` if it cannot be proven in source document text.
