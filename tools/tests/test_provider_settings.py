"""New guide provider settings aligned with mod-llm-chatter.

Covers LLMGuide.Model resolution, the openai_compatible provider, the
OpenRouter reasoning and Anthropic thinking keys, Anthropic rejection
recovery, and that the shipped config template leaves every existing
request unchanged.
"""

import json
import sys
import time
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIR.parent))
sys.path.insert(0, str(TESTS_DIR))

from test_request_flow_snapshots import (  # noqa: E402
    KEYS, FLOWS, Recorder, anthropic, make_bridge, mocked_sdks, openai,
    reduce, run_flow,
)
import llm_compat  # noqa: E402
from llm_guide_bridge import (  # noqa: E402
    LLMBridge, configured_model, parse_conf_file, server_origin,
)


CONF_DIST = TESTS_DIR.parents[1] / 'conf' / 'mod_llm_guide.conf.dist'
COMPATIBLE = {
    'LLMGuide.Provider': 'openai_compatible',
    'LLMGuide.Model': 'haiku',
    'LLMGuide.OpenAICompatible.BaseUrl': 'http://local.test:8080/v1',
}


class ModelResolutionTests(unittest.TestCase):
    def test_model_key_wins_over_the_legacy_key(self):
        self.assertEqual(configured_model({
            'LLMGuide.Model': 'gpt-5.2',
            'LLMGuide.OpenAI.Model': 'gpt-4o-mini',
        }, 'openai'), ('gpt-5.2', 'LLMGuide.Model'))

    def test_legacy_key_then_default(self):
        self.assertEqual(
            configured_model({'LLMGuide.OpenAI.Model': 'gpt-4.1'}, 'openai'),
            ('gpt-4.1', 'LLMGuide.OpenAI.Model'))
        for config in ({}, {'LLMGuide.Model': '',
                            'LLMGuide.Google.Model': ' '}):
            with self.subTest(config=config):
                self.assertEqual(configured_model(config, 'google'),
                                 ('gemini-3.1-flash-lite', None))

    def test_aliases_follow_the_guide_rules(self):
        self.assertEqual(configured_model(
            {'LLMGuide.Model': 'google-3-flash'}, 'google')[0],
            'gemini-3-flash-preview')
        for provider in ('ollama', 'openai', 'anthropic'):
            with self.subTest(provider=provider):
                self.assertEqual(configured_model(
                    {'LLMGuide.Model': 'google-3-flash'}, provider)[0],
                    'google-3-flash')

    def test_openai_compatible_has_no_default_and_keeps_ids(self):
        self.assertEqual(configured_model({}, 'openai_compatible'),
                         ('', None))
        self.assertEqual(configured_model(
            {'LLMGuide.Model': ' haiku '}, 'openai_compatible')[0], 'haiku')
        self.assertEqual(configured_model(
            {'LLMGuide.OpenAI.Model': 'x'}, 'openai_compatible'), ('', None))


class ServerOriginTests(unittest.TestCase):
    def test_logs_only_scheme_host_and_port(self):
        cases = {
            'http://host.docker.internal:8080/v1': (
                'http://host.docker.internal:8080'),
            'https://user:secret@gw.example/v1/key-abc?token=xyz#f': (
                'https://gw.example'),
            'http://[::1]:9000/v1': 'http://[::1]:9000',
            '': '(not set)',
            '   ': '(not set)',
            'not a url': '(invalid URL)',
            'http://host:99999/v1': '(invalid URL)',
        }
        for url, expected in cases.items():
            with self.subTest(url=url):
                self.assertEqual(server_origin(url), expected)


class OpenAICompatibleValidationTests(unittest.TestCase):
    def test_requires_base_url_and_model(self):
        self.assertTrue(LLMBridge(dict(COMPATIBLE)).validate_config())
        for missing in ('LLMGuide.Model', 'LLMGuide.OpenAICompatible.BaseUrl'):
            with self.subTest(missing=missing):
                config = dict(COMPATIBLE, **{missing: ''})
                with self.assertLogs('llm_guide_bridge', 'ERROR') as logs:
                    self.assertFalse(LLMBridge(config).validate_config())
                self.assertIn(missing, ' '.join(logs.output))


@unittest.skipIf(None in (anthropic, openai), 'anthropic/openai not installed')
class ProviderRequestTests(unittest.TestCase):
    maxDiff = None

    def test_openai_compatible_routing_and_answer(self):
        for api_key, auth in (('', 'Bearer not-needed'),
                              ('local-key', 'Bearer local-key')):
            config = dict(COMPATIBLE, **{
                'LLMGuide.OpenAICompatible.ApiKey': api_key})
            for flow in ('routing', 'tools'):
                with self.subTest(key=api_key, flow=flow):
                    result, requests = run_flow(config, flow)
                    self.assertTrue(requests)
                    for request in requests:
                        self.assertEqual(
                            request['url'],
                            'POST http://local.test:8080/v1/chat/completions')
                        self.assertEqual(request['headers'],
                                         {'authorization': auth})
                        body = request['body']
                        self.assertEqual(body['model'], 'haiku')
                        self.assertEqual(body['max_tokens'],
                                         600 if flow == 'routing' else 300)
                        self.assertNotIn('extra_body', body)
                        self.assertNotIn('reasoning_effort', body)
                    if flow == 'routing':
                        self.assertEqual(requests[0]['body']['tool_choice'],
                                         'required')
                    else:
                        self.assertEqual(result[0], 'ok')
                        self.assertEqual(
                            [r['body']['tool_choice'] for r in requests],
                            ['required', 'none'])

    def test_request_urls_never_reach_the_log(self):
        """Gateway paths may hold secrets; only the origin is logged."""
        import logging
        marker = 'private-path-marker'
        config = dict(COMPATIBLE, **{
            'LLMGuide.OpenAICompatible.BaseUrl':
                f'https://local.test/{marker}/v1'})
        records = []

        class Collect(logging.Handler):
            def emit(self, record):
                records.append(record.getMessage())

        handler = Collect(level=logging.DEBUG)
        root = logging.getLogger()
        root.addHandler(handler)
        try:
            for flow in ('routing', 'tools'):
                _, requests = run_flow(config, flow)
                self.assertIn(marker, requests[0]['url'])
        finally:
            root.removeHandler(handler)
        self.assertTrue(records)
        self.assertFalse([text for text in records if marker in text])

    def test_openrouter_reasoning_effort(self):
        base = dict(KEYS, **{'LLMGuide.Provider': 'openrouter'})
        _, requests = run_flow(dict(base, **{
            'LLMGuide.OpenRouter.ReasoningEffort': 'none'}), 'answer')
        body = requests[0]['body']
        self.assertEqual(body['reasoning'], {'effort': 'none'})
        self.assertEqual(body['max_tokens'], 300)
        _, requests = run_flow(dict(base, **{
            'LLMGuide.OpenRouter.ReasoningEffort': 'high',
            'LLMGuide.OpenRouter.ReasoningExclude': '1',
            'LLMGuide.OpenRouter.MaxTokensMultiplier': '2'}), 'answer')
        body = requests[0]['body']
        self.assertEqual(body['reasoning'], {'effort': 'high',
                                             'exclude': True})
        self.assertEqual(body['max_tokens'], 600)

    def test_anthropic_thinking_and_multiplier(self):
        base = dict(KEYS, **{'LLMGuide.Provider': 'anthropic'})
        for value, expected in (('disabled', {'type': 'disabled'}),
                                ('adaptive', {'type': 'adaptive'})):
            with self.subTest(thinking=value):
                _, requests = run_flow(dict(base, **{
                    'LLMGuide.Anthropic.Thinking': value}), 'answer')
                self.assertEqual(requests[0]['body']['thinking'], expected)
        _, requests = run_flow(dict(base, **{
            'LLMGuide.Anthropic.MaxTokensMultiplier': '2'}), 'answer')
        self.assertEqual(requests[0]['body']['max_tokens'], 600)
        self.assertNotIn('thinking', requests[0]['body'])

    def test_anthropic_rejected_temperature_is_dropped_once(self):
        def reject_temperature(http, count, body):
            if count == 1:
                return http.Response(400, json={
                    'type': 'error', 'error': {
                        'type': 'invalid_request_error',
                        'message': 'temperature: unsupported parameter '
                                   'for this model',
                    }})
            return None

        llm_compat.reset_compatibility_cache()
        bridge = make_bridge(dict(KEYS, **{'LLMGuide.Provider': 'anthropic'}))
        calls = []
        provider_call = bridge.provider_call

        def counting_provider_call(operation, **kwargs):
            calls.append(dict(kwargs.get('extra_body') or {}))
            return provider_call(operation, **kwargs)

        bridge.provider_call = counting_provider_call
        recorder = Recorder(respond=reject_temperature)
        with mocked_sdks(recorder):
            text, _, _ = bridge.call_llm('hello', 'Snapshot prompt.')
        llm_compat.reset_compatibility_cache()
        self.assertEqual(text, 'ok')
        self.assertEqual(len(recorder.requests), 2)
        self.assertEqual(recorder.requests[0]['body']['temperature'], 0.7)
        self.assertNotIn('temperature', recorder.requests[1]['body'])
        # Every attempt goes through provider_call (deadline and timeout).
        self.assertEqual(calls, [{'temperature': 0.7}, {}])

    def test_anthropic_respects_the_request_deadline(self):
        bridge = make_bridge(dict(KEYS, **{'LLMGuide.Provider': 'anthropic'}))
        bridge.deadline = time.monotonic() - 1
        recorder = Recorder()
        with mocked_sdks(recorder), self.assertRaises(TimeoutError):
            bridge.call_llm('hello', 'Snapshot prompt.')
        self.assertEqual(recorder.requests, [])

    def test_shipped_template_changes_no_existing_request(self):
        template = parse_conf_file(str(CONF_DIST))
        new_keys = {
            key: value for key, value in template.items()
            if key == 'LLMGuide.Model'
            or key.startswith('LLMGuide.OpenAICompatible.')
            or key in ('LLMGuide.OpenRouter.ReasoningEffort',
                       'LLMGuide.OpenRouter.ReasoningExclude',
                       'LLMGuide.OpenRouter.MaxTokensMultiplier',
                       'LLMGuide.Anthropic.Thinking',
                       'LLMGuide.Anthropic.MaxTokensMultiplier',
                       'LLMGuide.TruncationRetryMaxTokens',
                       'LLMGuide.EmptyAnswerRetry')
        }
        self.assertEqual(new_keys, {
            'LLMGuide.Model': '',
            'LLMGuide.OpenAICompatible.BaseUrl': '',
            'LLMGuide.OpenAICompatible.ApiKey': '',
            'LLMGuide.OpenAICompatible.ReasoningEffort': '',
            'LLMGuide.OpenAICompatible.ReasoningFormat': 'reasoning_effort',
            'LLMGuide.TruncationRetryMaxTokens': '1600',
            'LLMGuide.EmptyAnswerRetry': '1',
            'LLMGuide.OpenRouter.ReasoningEffort': '',
            'LLMGuide.OpenRouter.ReasoningExclude': '0',
            'LLMGuide.OpenRouter.MaxTokensMultiplier': '1',
            'LLMGuide.Anthropic.Thinking': '',
            'LLMGuide.Anthropic.MaxTokensMultiplier': '1',
        })
        for provider in ('anthropic', 'openai', 'google', 'openrouter',
                         'ollama'):
            config = dict(KEYS, **{'LLMGuide.Provider': provider})
            for flow in FLOWS:
                with self.subTest(provider=provider, flow=flow):
                    self.assertEqual(
                        json.dumps(reduce(run_flow(
                            dict(config, **new_keys), flow)), sort_keys=True),
                        json.dumps(reduce(run_flow(config, flow)),
                                   sort_keys=True))


if __name__ == '__main__':
    unittest.main()
