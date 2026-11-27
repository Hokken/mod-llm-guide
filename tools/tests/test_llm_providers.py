"""Guide fallbacks of the shared llm_providers.py.

llm_providers.py is mirrored from mod-llm-chatter. These checks pin the
LLMGuide row of its defaults table to the guide's established behaviour
(before the guide adopted the shared file).
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import llm_providers  # noqa: E402


GUIDE = {'prefix': 'LLMGuide'}
# The guide's model aliases before it adopted llm_providers.py.
GUIDE_ALIASES = {
    'google-2.5-flash': 'gemini-2.5-flash',
    'google2.5-flash': 'gemini-2.5-flash',
    'gemini-2.5-flash': 'gemini-2.5-flash',
    'google-3.1-flash-lite': 'gemini-3.1-flash-lite',
    'google3.1-flash-lite': 'gemini-3.1-flash-lite',
    'gemini-3.1-flash-lite': 'gemini-3.1-flash-lite',
    'google-3-flash': 'gemini-3-flash-preview',
    'google3-flash': 'gemini-3-flash-preview',
    'gemini-3-flash': 'gemini-3-flash-preview',
    'gemini-3-flash-preview': 'gemini-3-flash-preview',
    'openrouter-auto': 'openrouter/auto',
}


class GuideProviderDefaultsTests(unittest.TestCase):
    def test_google_multiplier_fallback_is_one(self):
        for config in ({}, {'LLMGuide.Google.MaxTokensMultiplier': 'abc'}):
            with self.subTest(config=config):
                self.assertEqual(llm_providers.effective_max_tokens(
                    'google', 'gemini-3.1-flash-lite', config, 300, **GUIDE,
                ), 300)
        self.assertEqual(llm_providers.effective_max_tokens(
            'google', 'gemini-3.1-flash-lite',
            {'LLMGuide.Google.MaxTokensMultiplier': '2'}, 300, **GUIDE,
        ), 600)

    def test_alias_table_is_the_guide_table(self):
        self.assertEqual(
            llm_providers.module_defaults('LLMGuide')['model_aliases'],
            GUIDE_ALIASES,
        )

    def test_aliases_apply_only_to_google_and_openrouter(self):
        resolve = llm_providers.resolve_model
        self.assertEqual(resolve('google-3-flash', 'google', **GUIDE),
                         'gemini-3-flash-preview')
        self.assertEqual(resolve('openrouter-auto', 'openrouter', **GUIDE),
                         'openrouter/auto')
        for provider in ('ollama', 'openai', 'anthropic',
                         'openai_compatible'):
            for name in ('google-3-flash', 'haiku'):
                with self.subTest(provider=provider, name=name):
                    self.assertEqual(resolve(name, provider, **GUIDE), name)

    def test_keys_are_read_under_the_guide_prefix(self):
        self.assertEqual(
            llm_providers.openai_compatible_target_error({}, **GUIDE),
            'LLMGuide.OpenAICompatible.BaseUrl is empty',
        )
        self.assertEqual(llm_providers.openrouter_headers({
            'LLMGuide.OpenRouter.Title': 'Guide',
            'LLMChatter.OpenRouter.Title': 'Chatter',
        }, **GUIDE), {'X-OpenRouter-Title': 'Guide'})

    def test_ollama_disable_thinking_parses_like_the_guide(self):
        """Same answer as get_config_int(..., 1) == 1 in the bridge."""
        from llm_guide_bridge import get_config_int
        key = 'LLMGuide.Ollama.DisableThinking'
        for raw in (None, '1', '0', '01', ' 1 ', '2', 'invalid', '', 1, 0):
            config = {} if raw is None else {key: raw}
            with self.subTest(raw=raw):
                expected = get_config_int(config, key, 1) == 1
                self.assertEqual(llm_providers.config_flag(
                    config, key, '1', **GUIDE), expected)
                request = llm_providers.build_compatible_chat_request(
                    'ollama', 'qwen3:8b', [], config, 300, **GUIDE)
                self.assertEqual(
                    request.get('reasoning_effort') == 'none', expected)


if __name__ == '__main__':
    unittest.main()
