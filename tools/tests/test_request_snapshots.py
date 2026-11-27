"""First-call request snapshots for the OpenAI-compatible providers.

Each case sends one routing call and one answer call through the real
openai SDK, with an httpx mock transport in place of the network, and
records the JSON body of the first request. Message and tool payloads
are reduced to hashes; every other field is compared literally.

Regenerate after a deliberate request change with:
    UPDATE_REQUEST_SNAPSHOTS=1 python -m unittest tests.test_request_snapshots
"""

import hashlib
import json
import os
import sys
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:
    import httpx
    import openai
except ImportError:  # pragma: no cover - SDKs are bridge requirements
    httpx = openai = None

import llm_compat
from llm_guide_bridge import LLMBridge


SNAPSHOT_FILE = Path(__file__).with_name('request_snapshots.json')
OPENAI_EFFORT_MODELS = (
    'gpt-4o-mini', 'gpt-5.2', 'gpt-6-luna', 'gpt-6-sol', 'gpt-6-astra',
)


def snapshot_cases():
    """Return (name, config) pairs covering every compatible provider."""
    cases = []
    for model in OPENAI_EFFORT_MODELS:
        for effort in ('', 'none'):
            cases.append((f'openai/{model}/effort={effort or "empty"}', {
                'LLMGuide.Provider': 'openai',
                'LLMGuide.OpenAI.ApiKey': 'test-key',
                'LLMGuide.OpenAI.Model': model,
                'LLMGuide.OpenAI.ReasoningEffort': effort,
            }))
    cases += [
        ('google/default', {
            'LLMGuide.Provider': 'google',
            'LLMGuide.Google.ApiKey': 'test-key',
        }),
        ('openrouter/default', {
            'LLMGuide.Provider': 'openrouter',
            'LLMGuide.OpenRouter.ApiKey': 'test-key',
        }),
        ('ollama/default', {
            'LLMGuide.Provider': 'ollama',
        }),
    ]
    return cases


def completion_body(model):
    return {
        'id': 'snapshot', 'object': 'chat.completion', 'created': 0,
        'model': model,
        'choices': [{
            'index': 0, 'finish_reason': 'stop',
            'message': {'role': 'assistant', 'content': 'ok'},
        }],
        'usage': {
            'prompt_tokens': 1, 'completion_tokens': 1, 'total_tokens': 2,
        },
    }


def digest(value):
    text = json.dumps(value, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode('utf-8')).hexdigest()[:16]


def reduced(body):
    """Keep request options literal; hash the large payloads."""
    result = dict(body)
    for key in ('messages', 'tools'):
        if key in result:
            result[key] = 'sha256:' + digest(result[key])
    return result


class RecordingTransport:
    """Answer every request and remember each request body."""

    def __init__(self, respond=None):
        self.bodies = []
        self.paths = []
        self.respond = respond

    def __call__(self, request):
        body = json.loads(request.content.decode('utf-8'))
        self.bodies.append(body)
        self.paths.append(request.url.path)
        if self.respond:
            response = self.respond(len(self.bodies), body)
            if response is not None:
                return response
        return httpx.Response(200, json=completion_body(body['model']))


@contextmanager
def isolated_sdk_environment():
    """Hide OPENAI_* overrides of endpoints and headers from the SDK."""
    with patch.dict(os.environ):
        for name in list(os.environ):
            if name.upper().startswith('OPENAI_'):
                del os.environ[name]
        yield


def make_bridge(config):
    bridge = LLMBridge(dict(config))
    bridge.deadline = time.monotonic() + 60
    return bridge


def send(bridge, transport, routing):
    """Run one guide call with the transport in place of the network."""
    real_client = openai.OpenAI

    def client_factory(**kwargs):
        # trust_env=False: no proxy or certificate settings from the
        # environment can reach the mock transport.
        kwargs['http_client'] = httpx.Client(
            transport=httpx.MockTransport(transport),
            trust_env=False,
        )
        return real_client(**kwargs)

    with isolated_sdk_environment(), \
            patch.object(openai, 'OpenAI', client_factory):
        return bridge.call_llm(
            'hello', 'Snapshot system prompt.', routing=routing,
        )


def first_requests(config):
    """Return the first routing and answer request of one config."""
    recorded = {}
    for label, routing in (('routing', True), ('answer', False)):
        llm_compat.reset_compatibility_cache()
        transport = RecordingTransport()
        send(make_bridge(config), transport, routing)
        recorded[label] = {
            'path': transport.paths[0],
            'body': reduced(transport.bodies[0]),
        }
    return recorded


def current_snapshots():
    return {name: first_requests(config) for name, config in snapshot_cases()}


@unittest.skipIf(openai is None or httpx is None, 'openai/httpx not installed')
class RequestSnapshotTests(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        llm_compat.reset_compatibility_cache()

    def tearDown(self):
        llm_compat.reset_compatibility_cache()

    def test_first_requests_match_snapshots(self):
        snapshots = current_snapshots()
        if os.environ.get('UPDATE_REQUEST_SNAPSHOTS') == '1':
            SNAPSHOT_FILE.write_text(
                json.dumps(snapshots, indent=2, sort_keys=True) + '\n',
                encoding='utf-8',
                newline='\n',
            )
        expected = json.loads(SNAPSHOT_FILE.read_text(encoding='utf-8'))
        self.assertEqual(sorted(snapshots), sorted(expected))
        for name, requests in snapshots.items():
            with self.subTest(case=name):
                self.assertEqual(requests, expected[name])


@unittest.skipIf(openai is None or httpx is None, 'openai/httpx not installed')
class SharedCompatDeltaTests(unittest.TestCase):
    """Deliberate request changes from the shared llm_compat.py."""

    def setUp(self):
        llm_compat.reset_compatibility_cache()

    def tearDown(self):
        llm_compat.reset_compatibility_cache()

    def test_gpt6_luna_and_sol_send_explicit_none_effort(self):
        for model in ('gpt-6-luna', 'gpt-6-sol'):
            with self.subTest(model=model):
                body = first_requests({
                    'LLMGuide.Provider': 'openai',
                    'LLMGuide.OpenAI.ApiKey': 'test-key',
                    'LLMGuide.OpenAI.Model': model,
                    'LLMGuide.OpenAI.ReasoningEffort': 'none',
                })['answer']['body']
                self.assertEqual(body['reasoning_effort'], 'none')
                self.assertEqual(body['temperature'], 0.7)
                # No hidden reasoning, so no MaxTokensMultiplier budget.
                self.assertEqual(body['max_completion_tokens'], 300)

    def test_other_gpt6_models_keep_the_reasoning_fallback(self):
        for model in ('gpt-6-astra', 'gpt-6.1-sol'):
            with self.subTest(model=model):
                body = first_requests({
                    'LLMGuide.Provider': 'openai',
                    'LLMGuide.OpenAI.ApiKey': 'test-key',
                    'LLMGuide.OpenAI.Model': model,
                    'LLMGuide.OpenAI.ReasoningEffort': 'none',
                })['answer']['body']
                self.assertNotIn('reasoning_effort', body)
                self.assertNotIn('temperature', body)
                self.assertEqual(body['max_completion_tokens'], 1200)

    def test_deprecated_parameter_is_dropped_and_retried(self):
        def reject_temperature_once(count, body):
            if count == 1 and 'temperature' in body:
                return httpx.Response(400, json={'error': {
                    'message': "The 'temperature' parameter is deprecated "
                               "for this model.",
                    'type': 'invalid_request_error',
                    'param': 'temperature',
                    'code': None,
                }})
            return None

        transport = RecordingTransport(reject_temperature_once)
        bridge = make_bridge({
            'LLMGuide.Provider': 'openai',
            'LLMGuide.OpenAI.ApiKey': 'test-key',
            'LLMGuide.OpenAI.Model': 'gpt-4o-mini',
        })
        text, _, _ = send(bridge, transport, routing=False)

        self.assertEqual(text, 'ok')
        self.assertEqual(len(transport.bodies), 2)
        self.assertIn('temperature', transport.bodies[0])
        self.assertNotIn('temperature', transport.bodies[1])


if __name__ == '__main__':
    unittest.main()
