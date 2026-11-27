"""Guide use of the shared incomplete-answer retry and reasoning options.

Runs the guide's own call_llm through the real openai SDK with a mocked
transport, replying with cut-off, empty or wrapped answers.
"""

import sys
import time
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIR.parent))
sys.path.insert(0, str(TESTS_DIR))

from test_request_flow_snapshots import (  # noqa: E402
    KEYS, ROUTING_PROMPT, TOOL_QUESTION, Recorder, make_bridge,
    mocked_sdks, openai,
)
import llm_compat  # noqa: E402

GOOGLE = dict(KEYS, **{'LLMGuide.Provider': 'google'})
COMPATIBLE = {
    'LLMGuide.Provider': 'openai_compatible',
    'LLMGuide.Model': 'local-model',
    'LLMGuide.OpenAICompatible.BaseUrl': 'http://a.test/v1',
    'LLMGuide.OpenAICompatible.ReasoningEffort': 'none',
    'LLMGuide.OpenAICompatible.ReasoningFormat': 'reasoning',
}
TOOL_CALL = [{'id': 'call_1', 'type': 'function', 'function': {
    'name': 'find_npc', 'arguments': '{"npc_name": "Hogger"}'}}]


def chat(http, body, content='ok', finish='stop', tool_calls=None):
    message = {'role': 'assistant', 'content': content}
    if tool_calls:
        message['tool_calls'] = tool_calls
    return http.Response(200, json={
        'id': 'r', 'object': 'chat.completion', 'created': 0,
        'model': body['model'],
        'choices': [{'index': 0, 'finish_reason': finish,
                     'message': message}],
        'usage': {'prompt_tokens': 1, 'completion_tokens': 1,
                  'total_tokens': 2},
    })


def script(*steps):
    """Reply with steps[n] for request n+1; plain 'ok' afterwards."""
    def respond(http, count, body):
        if count > len(steps):
            return chat(http, body)
        step = steps[count - 1]
        return step(http, body) if callable(step) else chat(
            http, body, **step)
    return respond


def run(config, *steps, routing=False, question='hello', rounds=None,
        prepare=None):
    llm_compat.reset_compatibility_cache()
    bridge = make_bridge(config)
    if rounds is not None:
        bridge.max_tool_rounds = rounds
    if prepare:
        prepare(bridge)
    recorder = Recorder(respond=script(*steps))
    try:
        with mocked_sdks(recorder):
            if routing:
                result = bridge.call_llm(
                    question, ROUTING_PROMPT, routing=True)
            else:
                result = bridge.call_llm(question, 'System prompt.')
        return result, recorder.requests, None
    except Exception as error:  # noqa: BLE001 - returned for asserts
        return None, recorder.requests, error
    finally:
        llm_compat.reset_compatibility_cache()


def bodies(requests):
    return [request['body'] for request in requests]


@unittest.skipIf(openai is None, 'openai not installed')
class GuideAnswerRetryTests(unittest.TestCase):
    maxDiff = None

    def test_cut_off_routing_is_retried_with_double_budget(self):
        result, requests, error = run(
            GOOGLE, {'content': None, 'finish': 'length'},
            {'content': None, 'finish': 'tool_calls',
             'tool_calls': TOOL_CALL},
            routing=True, question=TOOL_QUESTION)
        self.assertIsNone(error)
        self.assertEqual([b['max_tokens'] for b in bodies(requests)],
                         [600, 1200])
        self.assertIn('find_npc', result[0])
        self.assertEqual(result[1], 4)

    def test_empty_routing_plan_is_not_retried(self):
        result, requests, error = run(
            GOOGLE, {'content': ''}, routing=True, question=TOOL_QUESTION)
        self.assertIsNone(error)
        self.assertEqual(len(requests), 1)
        self.assertEqual(result[0], '[]')

    def test_empty_answer_is_retried_once_and_both_are_counted(self):
        for content in ('', '<think>private</think>', '<think>open'):
            with self.subTest(content=content):
                result, requests, error = run(GOOGLE, {'content': content})
                self.assertIsNone(error)
                self.assertEqual(len(requests), 2)
                self.assertEqual(requests[0]['body'], requests[1]['body'])
                self.assertEqual(result[:2], ('ok', 4))

    def test_still_incomplete_after_the_retry_is_an_error(self):
        for steps in (({'content': ''}, {'content': '  '}),
                      ({'content': None, 'finish': 'length'},
                       {'content': None, 'finish': 'length'})):
            with self.subTest(first=steps[0]):
                _, requests, error = run(GOOGLE, *steps)
                self.assertIsInstance(error, ValueError)
                self.assertIn('complete answer', str(error))
                self.assertEqual(len(requests), 2)

    def test_switches_turn_each_trigger_off(self):
        for key, step in (
                ('LLMGuide.EmptyAnswerRetry', {'content': ''}),
                ('LLMGuide.TruncationRetryMaxTokens',
                 {'content': None, 'finish': 'length'})):
            with self.subTest(key=key):
                _, requests, error = run(dict(GOOGLE, **{key: '0'}), step)
                self.assertIsInstance(error, ValueError)
                self.assertEqual(len(requests), 1)

    def test_final_round_retry_resends_the_same_request(self):
        result, requests, error = run(
            GOOGLE,
            {'content': None, 'finish': 'tool_calls',
             'tool_calls': TOOL_CALL},
            {'content': ''},
            question=TOOL_QUESTION, rounds=1)
        self.assertIsNone(error)
        self.assertEqual(len(requests), 3)
        self.assertEqual(requests[1]['body']['tool_choice'], 'none')
        self.assertEqual(requests[1]['body'], requests[2]['body'])
        self.assertEqual(result, ('ok', 6, True))

    def test_retry_shares_the_request_deadline(self):
        state = {}

        def empty_then_expire(http, body):
            state['bridge'].deadline = time.monotonic() - 1
            return chat(http, body, content='')

        _, requests, error = run(
            GOOGLE, empty_then_expire,
            prepare=lambda bridge: state.update(bridge=bridge))
        self.assertIsInstance(error, TimeoutError)
        self.assertEqual(len(requests), 1)

    def test_list_content_uses_the_same_text_extraction(self):
        parts = [{'type': 'text', 'text': '<think>hidden</think>'},
                 {'type': 'text', 'text': 'Answer.'}]
        result, requests, error = run(GOOGLE, {'content': parts})
        self.assertIsNone(error)
        self.assertEqual(result[0], 'Answer.')
        self.assertEqual(len(requests), 1)
        only = [{'type': 'text', 'text': '<think>hidden</think>'}]
        _, requests, error = run(GOOGLE, {'content': only},
                                 {'content': only})
        self.assertIsInstance(error, ValueError)
        self.assertEqual(len(requests), 2)

    def test_reasoning_wrappers_never_reach_the_player(self):
        result, _, error = run(
            GOOGLE, {'content': '<think>a</think><think>b</think> Answer.'})
        self.assertIsNone(error)
        self.assertEqual(result[0], 'Answer.')


def reasoning_rejected(http, body):
    return http.Response(400, json={'error': {
        'message': 'Unsupported parameter: reasoning',
        'type': 'invalid_request_error', 'param': 'reasoning',
        'code': 'unsupported_parameter'}})


@unittest.skipIf(openai is None, 'openai not installed')
class GuideCompatibleReasoningTests(unittest.TestCase):
    def setUp(self):
        llm_compat.reset_compatibility_cache()

    def tearDown(self):
        llm_compat.reset_compatibility_cache()

    def send(self, config, *steps):
        bridge = make_bridge(config)
        recorder = Recorder(respond=script(*steps))
        with mocked_sdks(recorder):
            result = bridge.call_llm('hello', 'System prompt.')
        return result, recorder.requests

    def test_nested_validation_error_is_not_learned(self):
        def nested_rejection(http, body):
            return http.Response(422, json={'detail': [{
                'type': 'extra_forbidden',
                'loc': ['body', 'messages', 0, 'reasoning'],
                'msg': 'Extra inputs are not permitted'}]})

        bridge = make_bridge(COMPATIBLE)
        recorder = Recorder(respond=script(nested_rejection))
        with mocked_sdks(recorder), self.assertRaises(Exception):
            bridge.call_llm('hello', 'System prompt.')
        self.assertEqual(len(recorder.requests), 1)
        _, requests = self.send(COMPATIBLE)
        self.assertEqual(requests[0]['body']['reasoning'],
                         {'effort': 'none'})

    def test_unsendable_setting_is_warned_once_across_startup(self):
        import logging
        import llm_providers
        llm_providers.reset_setting_warnings()
        config = dict(COMPATIBLE, **{
            'LLMGuide.OpenAICompatible.ReasoningEffort': 'high',
            'LLMGuide.OpenAICompatible.ReasoningFormat': 'thinking'})
        warnings = []

        class Collect(logging.Handler):
            def emit(self, record):
                if record.levelno >= logging.WARNING:
                    warnings.append(record.getMessage())

        handler = Collect()
        root = logging.getLogger()
        root.addHandler(handler)
        try:
            bridge = make_bridge(config)
            bridge.wait_for_database = lambda: False
            with self.assertRaises(SystemExit):
                bridge.run()
            result, requests = self.send(config)
        finally:
            root.removeHandler(handler)
            llm_providers.reset_setting_warnings()
        self.assertEqual(result[0], 'ok')
        self.assertNotIn('thinking', requests[0]['body'])
        self.assertEqual(
            len([text for text in warnings
                 if 'can only switch reasoning off' in text]), 1)

    def test_reasoning_switch_on_the_wire_and_recovery_per_server(self):
        result, requests = self.send(COMPATIBLE, reasoning_rejected)
        self.assertEqual(result[0], 'ok')
        self.assertEqual(requests[0]['body']['reasoning'],
                         {'effort': 'none'})
        self.assertNotIn('reasoning', requests[1]['body'])
        # Learned for this server: the next request omits it at once.
        _, requests = self.send(COMPATIBLE)
        self.assertNotIn('reasoning', requests[0]['body'])
        # Another server with the same model ID still gets it.
        other = dict(COMPATIBLE, **{
            'LLMGuide.OpenAICompatible.BaseUrl': 'http://b.test/v1'})
        _, requests = self.send(other)
        self.assertEqual(requests[0]['body']['reasoning'],
                         {'effort': 'none'})


if __name__ == '__main__':
    unittest.main()
