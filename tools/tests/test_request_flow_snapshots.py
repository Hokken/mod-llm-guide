"""Request-flow snapshots for every guide provider path.

Each case runs the guide's own call_llm through the real openai /
anthropic SDK, with a mock HTTP transport in place of the network, and
records every request on the wire: routing, context routing, a one-round
answer, and a two-round answer whose first reply calls a tool (so the
second request carries the tool history and the final-round rules).
Strings longer than 160 characters are reduced to hashes; everything
else, including roles, tool ids and options, is compared literally.

Regenerate only for a deliberate request change:
    UPDATE_REQUEST_SNAPSHOTS=1 python -m unittest \
        tests.test_request_flow_snapshots
"""

import hashlib
import importlib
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
    import anthropic
    import openai
except ImportError:  # pragma: no cover - SDKs are bridge requirements
    anthropic = openai = None

import llm_compat  # noqa: E402
from guide_routing import ROUTING_PROMPT  # noqa: E402
from guide_conversation import CONTEXT_PROMPT  # noqa: E402
from llm_guide_bridge import LLMBridge  # noqa: E402


SNAPSHOT_FILE = Path(__file__).with_name('request_flow_snapshots.json')
RECORDED_HEADERS = (
    'authorization', 'x-api-key', 'http-referer', 'x-openrouter-title',
)
TOOL_QUESTION = 'Where can I find Hogger?'
KEYS = {
    'LLMGuide.Anthropic.ApiKey': 'test-anthropic',
    'LLMGuide.OpenAI.ApiKey': 'test-openai',
    'LLMGuide.Google.ApiKey': 'test-google',
    'LLMGuide.OpenRouter.ApiKey': 'test-openrouter',
}


def case(provider, **settings):
    config = dict(KEYS, **{'LLMGuide.Provider': provider})
    config.update({f'LLMGuide.{key}': value
                   for key, value in settings.items()})
    return config


CASES = {
    'anthropic/default': case('anthropic'),
    'anthropic/model-haiku-verbatim': case(
        'anthropic', **{'Anthropic.Model': 'haiku'}),
    'openai/gpt-4o-mini': case('openai'),
    'openai/gpt-5.2-multiplier': case(
        'openai', **{'OpenAI.Model': 'gpt-5.2'}),
    'openai/model-haiku-verbatim': case(
        'openai', **{'OpenAI.Model': 'haiku'}),
    'google/default': case('google'),
    'google/alias': case('google', **{'Google.Model': 'google-3-flash'}),
    'google/thinking-budget-0': case(
        'google', **{'Google.ThinkingBudget': '0'}),
    'google/effort-none': case('google', **{'Google.ReasoningEffort': 'none'}),
    'google/multiplier-2': case(
        'google', **{'Google.MaxTokensMultiplier': '2'}),
    'openrouter/attribution': case(
        'openrouter', **{'OpenRouter.HttpReferer': 'https://example.test',
                         'OpenRouter.Title': 'Snapshot'}),
    'openrouter/alias': case(
        'openrouter', **{'OpenRouter.Model': 'openrouter-auto'}),
    'ollama/default': case('ollama'),
    'ollama/thinking-on': case('ollama', **{'Ollama.DisableThinking': '0'}),
    'ollama/model-alias-verbatim': case(
        'ollama', **{'Ollama.Model': 'google-3-flash'}),
}


def sdk_http_library(sdk):
    """Return the HTTP package whose Client the installed SDK accepts."""
    client = next(cls for cls in sdk.DefaultHttpxClient.__mro__
                  if cls.__name__ == 'Client')
    return importlib.import_module(client.__module__.split('.')[0])


@contextmanager
def isolated_sdk_environment():
    """Hide OPENAI_* / ANTHROPIC_* overrides of endpoints and headers."""
    with patch.dict(os.environ):
        for name in list(os.environ):
            if name.upper().startswith(('OPENAI_', 'ANTHROPIC_')):
                del os.environ[name]
        yield


def reduce_tools(body):
    """Replace the tool catalog by its hash and tool count."""
    if 'tools' in body:
        text = json.dumps(body['tools'], sort_keys=True)
        digest = hashlib.sha256(text.encode('utf-8')).hexdigest()[:16]
        body = dict(body, tools=f'sha256:{digest}:{len(body["tools"])} tools')
    return body


def reduce(value):
    """Hash long strings so prompts and catalogs stay comparable."""
    if isinstance(value, str) and len(value) > 160:
        digest = hashlib.sha256(value.encode('utf-8')).hexdigest()[:16]
        return f'sha256:{digest}:{len(value)}'
    if isinstance(value, list):
        return [reduce(item) for item in value]
    if isinstance(value, dict):
        return {key: reduce(item) for key, item in value.items()}
    return value


def chat_reply(model, call_tool):
    message = {'role': 'assistant', 'content': 'ok'}
    finish = 'stop'
    if call_tool:
        message = {'role': 'assistant', 'content': None, 'tool_calls': [{
            'id': 'call_1', 'type': 'function',
            'function': {'name': 'find_npc',
                         'arguments': '{"npc_name": "Hogger"}'},
        }]}
        finish = 'tool_calls'
    return {
        'id': 'snapshot', 'object': 'chat.completion', 'created': 0,
        'model': model,
        'choices': [{'index': 0, 'finish_reason': finish,
                     'message': message}],
        'usage': {'prompt_tokens': 1, 'completion_tokens': 1,
                  'total_tokens': 2},
    }


def anthropic_reply(model, call_tool):
    content = [{'type': 'text', 'text': 'ok'}]
    stop = 'end_turn'
    if call_tool:
        content = [{'type': 'tool_use', 'id': 'toolu_1', 'name': 'find_npc',
                    'input': {'npc_name': 'Hogger'}}]
        stop = 'tool_use'
    return {
        'id': 'snapshot', 'type': 'message', 'role': 'assistant',
        'model': model, 'content': content, 'stop_reason': stop,
        'stop_sequence': None,
        'usage': {'input_tokens': 1, 'output_tokens': 1},
    }


class Recorder:
    """Answer requests and record them; the first can call a tool."""

    def __init__(self, tool_first=False, respond=None):
        self.requests = []
        self.tool_first = tool_first
        self.respond = respond

    def handler(self, http):
        return lambda request: self.answer(http, request)

    def answer(self, http, request):
        body = json.loads(request.content.decode('utf-8'))
        self.requests.append({
            'url': f'{request.method} {request.url}',
            'headers': {name: request.headers[name]
                        for name in RECORDED_HEADERS
                        if name in request.headers},
            'body': reduce_tools(body),
        })
        if self.respond:
            response = self.respond(http, len(self.requests), body)
            if response is not None:
                return response
        call_tool = self.tool_first and len(self.requests) == 1
        if request.url.path.endswith('/messages'):
            return http.Response(
                200, json=anthropic_reply(body['model'], call_tool))
        return http.Response(200, json=chat_reply(body['model'], call_tool))


def make_bridge(config):
    bridge = LLMBridge(dict(config))
    bridge.deadline = time.monotonic() + 60
    bridge.tool_executor.execute_tool = (
        lambda name, arguments: 'Hogger is in Elwynn Forest.'
    )
    return bridge


@contextmanager
def mocked_sdks(recorder):
    """Route every SDK client the bridge creates through the recorder."""
    real_openai, real_anthropic = openai.OpenAI, anthropic.Anthropic

    def with_transport(real, http):
        def factory(**kwargs):
            kwargs['http_client'] = http.Client(
                transport=http.MockTransport(recorder.handler(http)),
                trust_env=False,
            )
            return real(**kwargs)
        return factory

    with isolated_sdk_environment(), \
            patch.object(openai, 'OpenAI', with_transport(
                real_openai, sdk_http_library(openai))), \
            patch.object(anthropic, 'Anthropic', with_transport(
                real_anthropic, sdk_http_library(anthropic))):
        yield


def run_flow(config, flow):
    """Run one guide call flow and return (result, recorded requests)."""
    llm_compat.reset_compatibility_cache()
    bridge = make_bridge(config)
    recorder = Recorder(tool_first=(flow == 'tools'))
    with mocked_sdks(recorder):
        if flow == 'routing':
            result = bridge.call_llm(
                TOOL_QUESTION, ROUTING_PROMPT + ' Select at most 3 calls.',
                routing=True)
        elif flow == 'context':
            result = bridge.call_llm(
                TOOL_QUESTION, CONTEXT_PROMPT + '\nConversation data:\n[]',
                routing='context')
        elif flow == 'answer':
            result = bridge.call_llm(
                'hello', bridge.static_system_prompt() + '\nPlayer: test')
        else:
            bridge.max_tool_rounds = 1
            result = bridge.call_llm(
                TOOL_QUESTION,
                bridge.static_system_prompt() + '\nPlayer: test')
    llm_compat.reset_compatibility_cache()
    return list(result), recorder.requests


FLOWS = ('routing', 'context', 'answer', 'tools')


def current_snapshots():
    snapshots = {}
    for name, config in CASES.items():
        for flow in FLOWS:
            result, requests = run_flow(config, flow)
            snapshots[f'{name}/{flow}'] = reduce({
                'result': result, 'requests': requests,
            })
    return snapshots


@unittest.skipIf(None in (anthropic, openai), 'anthropic/openai not installed')
class RequestFlowSnapshotTests(unittest.TestCase):
    maxDiff = None

    def test_request_flows_match_snapshots(self):
        snapshots = current_snapshots()
        if os.environ.get('UPDATE_REQUEST_SNAPSHOTS') == '1':
            SNAPSHOT_FILE.write_text(
                json.dumps(snapshots, indent=2, sort_keys=True) + '\n',
                encoding='utf-8',
                newline='\n',
            )
        expected = json.loads(SNAPSHOT_FILE.read_text(encoding='utf-8'))
        self.assertEqual(sorted(snapshots), sorted(expected))
        for name, snapshot in snapshots.items():
            with self.subTest(case=name):
                self.assertEqual(snapshot, expected[name])


if __name__ == '__main__':
    unittest.main()
