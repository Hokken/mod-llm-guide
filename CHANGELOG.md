# Changelog

### 2026-11-27 - Complete Answers From OpenAI-Compatible Providers

Based on the reliability work FIocker proposed in PR #6, rebuilt on the
shared provider layer so mod-llm-chatter can use it too.

* **One retry for cut-off answers**: when an OpenAI, Google, OpenRouter, Ollama
  or `openai_compatible` completion stops at its token limit, the bridge
  resends it once with double the budget, up to
  `LLMGuide.TruncationRetryMaxTokens` (default 1600; 0 turns it off). The
  retry starts from the budget that was actually sent, after any automatic
  parameter correction. This covers question routing and each answer round.
* **One retry for empty answers**: an answer with no text (empty, whitespace
  or only `<think>` reasoning) is resent once (`LLMGuide.EmptyAnswerRetry`,
  default 1). Routing is not retried, because an empty routing plan is valid.
  Each completion is retried at most once, and the retried attempt still
  counts towards the request's token usage and deadline.
* **No reasoning in whispers**: leading `<think>...</think>` blocks, repeated
  ones and a stray `</think>` are removed from answers. An answer whose
  reasoning never ended, or that is still incomplete after the retry, returns
  the usual "could not answer" message instead of a partial or empty whisper.
* **Reasoning switch for generic servers**:
  `LLMGuide.OpenAICompatible.ReasoningEffort` (empty by default) with
  `OpenAICompatible.ReasoningFormat` = `reasoning_effort`, `reasoning` or
  `thinking` for the wire shape the server expects. A rejected
  `none`/`disabled` request is retried once without it and remembered for
  that server only; a real effort is never dropped.
* No database changes. Existing requests are unchanged unless an answer is
  cut off, empty or wrapped in reasoning.

### 2026-11-27 - Provider Settings Shared With mod-llm-chatter

* **Anthropic works with current SDKs again**: the bridge's requirements allow
  any `anthropic` release from 0.40, so a fresh bridge start installs the
  1.x SDK, which rejects the `temperature` argument the guide passed. Every
  Anthropic request then failed. Temperature (and the new thinking setting)
  are now sent the way the SDK expects; the request body is unchanged.
* **One model key**: `LLMGuide.Model` selects the model for any provider.
  When it is empty, the provider's own Model key is used as before, so
  existing configurations behave exactly as they did. An empty
  provider-specific Model key now falls back to the built-in default instead
  of sending an empty model.
* **Generic OpenAI-compatible servers**: `LLMGuide.Provider =
  openai_compatible` with `LLMGuide.OpenAICompatible.BaseUrl` (and an optional
  `ApiKey`) talks to llama.cpp, vLLM, LM Studio or any compatible service. The
  model ID is sent verbatim and the bridge refuses to start without the model
  or base URL.
* **Chatter-aligned provider options**: `OpenRouter.ReasoningEffort`
  (including `none`), `OpenRouter.ReasoningExclude`,
  `OpenRouter.MaxTokensMultiplier`, `Anthropic.Thinking` and
  `Anthropic.MaxTokensMultiplier`, with the same meaning as in
  mod-llm-chatter. All are inert by default.
* **Anthropic parameter recovery**: if an Anthropic model rejects
  `temperature` or `thinking`, the request is retried once without it and
  the correction is remembered, as for the other providers.
* **Quieter, safer logs**: the bridge no longer logs the SDKs' per-request
  "HTTP Request: POST <url>" lines, matching mod-llm-chatter, because a
  compatible gateway's URL path can contain a secret. The openai_compatible
  startup line shows only the server's scheme, host and port.
* Requests are built by the shared `tools/llm_providers.py`; request-flow
  snapshot tests prove that every existing provider configuration sends the
  same requests as before. No database changes.

### 2026-11-27 - Shared Provider Request Builder (Not Used Yet)

* **Groundwork only**: `tools/llm_providers.py`, mod-llm-chatter's provider
  request builder, now ships in the guide as an identical copy, kept in sync
  by the mirror test. The bridge does not use it yet; its guide settings
  already match the guide's current fallbacks (Google output multiplier 1,
  model aliases only for Google and OpenRouter).
* **Tests**: the request snapshot test now ignores `OPENAI_*` environment
  overrides and proxy settings, so a contributor's shell cannot change the
  recorded requests.
* No behaviour, configuration or database changes.

### 2026-11-27 - Shared Model Compatibility Layer

* **Same compatibility rules as mod-llm-chatter**: `tools/llm_compat.py` is
  now an identical copy of mod-llm-chatter's, so model fixes land in both
  modules at once. A test keeps the two copies in sync when both modules are
  installed.
* **GPT-6 Luna and Sol**: with `LLMGuide.OpenAI.ReasoningEffort = none`, the
  guide now sends `reasoning_effort = none` and the configured temperature,
  and no longer multiplies the output budget for hidden reasoning that is
  switched off. GPT-6 Astra and GPT-6.1 Sol keep the previous request.
* **Better recovery from rejected parameters**: a parameter a provider
  reports as deprecated is now dropped and the request retried, like an
  unsupported one. Anthropic requests are unaffected.
* No configuration or database changes.

### 2026-10-06 - LF Line Endings

* **Repository**: Add `.gitattributes` forcing LF line endings, so
  checkouts on Windows with `core.autocrlf` enabled no longer write CRLF
  files that break shell scripts in Linux builds. Committed files were
  already LF; no code, configuration or database changes.

### 2026-10-06 - Vendor Answers and Prompt Caching

* **Verified "not sold" answers**: When an exactly named item has no vendor
  entries anywhere, `find_vendor` now reports that no NPC sells it instead
  of an unresolved "No vendors" result. The answer-readiness guard no longer
  replaces the correct answer with "Which name or location do you mean?",
  and the model is pointed at `get_item_info` for the item's real sources.
* **Cache-friendly prompts**: The system prompt now places all
  request-independent rules first and player info, topics, lookup results,
  and readiness notes after them, so OpenAI-compatible providers can reuse
  the cached prefix across requests and tool rounds. Anthropic calls mark
  that prefix with an explicit cache breakpoint. Each call logs its cached
  prompt tokens (`Prompt cache: ...`) to confirm cache hits.

### 2026-09-14 - Model Compatibility and Provider Switching

* **Five provider backends**: The guide can use Anthropic, OpenAI, Google
  Gemini, OpenRouter, or a local Ollama server through documented, independent
  provider settings.
* **Model-aware requests**: OpenAI-compatible calls now select safe token,
  temperature, and reasoning parameters from the provider and model ID.
  Explicit unsupported-parameter responses receive bounded retries and
  process-local compatibility caching.
* **Reasoning-safe budgets**: `LLMGuide.OpenAI.MaxTokensMultiplier` protects
  visible answers from hidden reasoning-token use while preserving the normal
  budget for models running with supported `reasoning_effort = none`.
* **Ollama tool reliability**: Thinking can be disabled with
  `LLMGuide.Ollama.DisableThinking`. Because Ollama ignores `tool_choice`, an
  empty routing result falls through to deterministic and normal tool routing,
  and the final response round omits tool definitions entirely.
* **Server-owned Ollama context**: Removed the ineffective per-request context
  option. The README and configuration template now explain
  `OLLAMA_CONTEXT_LENGTH`, Modelfile `num_ctx`, and verification with
  `ollama ps`.
* **Configuration and documentation**: Provider examples, model-ID formats,
  configuration defaults, and runtime fallbacks are synchronized. Fine-tuned
  OpenAI IDs inherit their base-model profile.
