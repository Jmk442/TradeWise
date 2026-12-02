"""Check the external AI path using the real SDK with an isolated HTTP transport."""
import asyncio
import json
import sys
from pathlib import Path

import httpx
import pytest
from openai import AsyncOpenAI

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ai_assess


def output():
    scenario = {'horizon': '1-5 trading days', 'assumptions': 'Conditions persist',
                'evidence': 'Supplied observations', 'price_low': None, 'price_high': None,
                'invalidation': 'New evidence', 'uncertainty': 'Future announcements'}
    return {'bottom_line': 'Compare the evidence.', 'positive': [], 'risks': [], 'next': [],
            'checks': [], 'scenarios': [{**scenario, 'name': n} for n in ('bullish', 'neutral', 'bearish')],
            'news_relevance': [], 'uncertainties': ['No live order book supplied.']}


@pytest.mark.parametrize('refusal', [False, True])
def test_external_provider_uses_validated_output_and_handles_refusal(monkeypatch, refusal):
    requests = []
    def respond(request):
        requests.append(json.loads(request.content))
        content = {'type': 'refusal', 'refusal': 'Cannot assess this input.'} if refusal else {
            'type': 'output_text', 'text': json.dumps(output()), 'annotations': []}
        return httpx.Response(200, json={'id': 'resp_test', 'created_at': 1, 'status': 'completed',
            'model': 'test-model', 'object': 'response', 'output': [
                {'id': 'msg_test', 'type': 'message', 'role': 'assistant', 'status': 'completed', 'content': [content]}]})
    monkeypatch.setenv('OPENAI_API_KEY', 'local-test-placeholder')
    monkeypatch.setenv('OPENAI_MODEL', 'test-model')
    def client(**kwargs):
        return AsyncOpenAI(api_key='local-test-placeholder',
                           http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)), **kwargs)
    monkeypatch.setattr(ai_assess, 'AsyncOpenAI', client)
    if refusal:
        with pytest.raises(ValueError, match='incomplete or could not be validated'):
            asyncio.run(ai_assess.run_assessment({'symbol': 'BHP.AX'}))
    else:
        assert asyncio.run(ai_assess.run_assessment({'symbol': 'BHP.AX'})) == output()
    assert requests[0]['store'] is False
    assert requests[0]['model'] == 'test-model'
    assert requests[0]['text']['format']['type'] == 'json_schema'


def test_missing_credentials_report_the_required_configuration(monkeypatch):
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    monkeypatch.delenv('EMERGENT_LLM_KEY', raising=False)
    with pytest.raises(RuntimeError, match='OPENAI_API_KEY'):
        asyncio.run(ai_assess.run_assessment({}))
