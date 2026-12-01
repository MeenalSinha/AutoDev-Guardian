# Prompt Versioning & Anti-Injection Security (Phase 8)

## 1. Versioned Prompts Outside Application Code
Prompts are stored as versioned YAML templates in [`backend/services/llm/prompts/`](../../backend/services/llm/prompts/feature_discovery_v1.yaml) (`feature_discovery_v1.yaml`, `novelty_assessment_v1.yaml`, `feature_specification_v1.yaml`, `legacy_agent_v1.yaml`) and loaded via [`PromptRegistry`](../../backend/services/llm/prompts.py) with SHA-256 content hashes logged alongside every LLM call (`prompt_id`, `prompt_version`).

---

## 2. Untrusted Repository Content Isolation
Target repository files, docstrings, comments, and test suites may contain adversarial strings resembling system instructions. Before injecting any repository excerpt into a prompt:
1. [`wrap_untrusted_content`](../../backend/services/llm/security.py) escapes closing delimiter tags (`</untrusted_repo_content>` -> `&lt;/untrusted_repo_content&gt;`) and neutralizes fake boundary markers (`<system>`, `### SYSTEM:`, `[INST]`, `<<SYS>>`).
2. Content is wrapped in cryptographic nonce-tagged delimiters:
   `<untrusted_repo_content label="..." source="..." nonce="..."> ... </untrusted_repo_content>`.
3. `PromptTemplate.render()` appends `UNTRUSTED_SYSTEM_PREAMBLE` instructing models to treat enclosed blocks strictly as passive data.

---

## 3. Secret Hygiene & Safe Error Persistence
- Gemini keys are sent exclusively via `x-goog-api-key` HTTP headers (never in URLs).
- Error messages, HTTP body previews, and failed structured-output raw payloads persisted to `ArtifactStore` (`artifact_type='llm_raw_output'`) pass through `redact_payload(..., [api_key])`, scrubbing bearer tokens, keys, and credentials.
