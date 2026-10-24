"""Real installed OpenAI SDK + mocked HTTP; no live keys, provider calls or inbox data."""
import json

import httpx2
import pytest
from openai import OpenAI

from tests.test_assistant import assistant_env

KEY = 'sk-fake-private-connection-test-only'


def completed(**changes):
    return {'id':'resp_test','object':'response','created_at':1,'model':'gpt-5-mini','status':'completed',
        'error':None,'incomplete_details':None,'output':[{'id':'msg_test','type':'message','role':'assistant',
        'status':'completed','content':[{'type':'output_text','text':'OK','annotations':[]}]}],
        'usage':{'input_tokens':8,'output_tokens':2,'total_tokens':10}, **changes}


@pytest.fixture()
def probe(assistant_env, monkeypatch):
    from app import assistant_ai as ai
    monkeypatch.delenv('OPENAI_BASE_URL',raising=False)
    ai._sessions.clear()
    calls = []
    def install(reply):
        def transport(request):
            calls.append(request)
            return reply(request)
        monkeypatch.setattr(ai,'client',lambda value: OpenAI(api_key=value.key,timeout=25,max_retries=0,
            http_client=httpx2.Client(transport=httpx2.MockTransport(transport),trust_env=False)))
    install(lambda req: httpx2.Response(200,json=completed()))
    yield (*assistant_env,ai,calls,install)
    ai._sessions.clear()


def connect(client, **changes):
    return client.post('/api/assistant/ai/settings',json={'api_key':KEY,'model':'gpt-5-mini','consent':True,**changes})


def test_success_uses_real_sdk_supported_parameters_and_no_inbox_content(probe):
    client, _, _, _, calls, _ = probe
    response = connect(client)
    assert response.status_code == 200 and response.json()['connected'] is True
    assert len(calls) == 1
    payload = json.loads(calls[0].content)
    assert payload == {'model':'gpt-5-mini','input':'Reply with OK.','store':False,'max_output_tokens':1024}
    assert calls[0].url.path == '/v1/responses'
    assert client.get('/api/assistant/ai/settings').json()['tokens'] == 10
    assert KEY not in response.text


def test_reasoning_only_accepted_response_is_not_mislabeled_connection_failure(probe):
    client, _, _, _, calls, install = probe
    install(lambda req: httpx2.Response(200,json=completed(status='incomplete',
        incomplete_details={'reason':'max_output_tokens'},output=[{'id':'rs_test','type':'reasoning','summary':[]}],
        usage={'input_tokens':8,'output_tokens':1024,'total_tokens':1032})))
    response = connect(client)
    assert response.status_code == 200 and response.json()['connected'] is True
    assert 'output-token limit' in response.json()['notice']
    assert len(calls) == 1  # No extra paid probe or silent budget increase.
    assert client.get('/api/assistant/ai/settings').json()['tokens'] == 1032


@pytest.mark.parametrize('status,code,kind,category',[(401,'invalid_api_key','invalid_request_error','authentication'),
    (429,'insufficient_quota','insufficient_quota','quota'),
    (429,'rate_limit_exceeded','rate_limit_error','rate_limit'),
    (404,'model_not_found','invalid_request_error','model_access'),
    (403,'permission_denied','permission_error','permission'),
    (400,'unsupported_parameter','invalid_request_error','invalid_request'),
    (422,'invalid_value','invalid_request_error','invalid_request'),
    (503,'server_error','server_error','provider_error')])
def test_provider_status_code_type_and_safe_message_are_preserved(probe,caplog,status,code,kind,category):
    client, _, _, _, _, install = probe
    message = 'Provider detail for ' + code + '. Credential ' + KEY + '; Authorization: Bearer other-secret'
    install(lambda req: httpx2.Response(status,headers={'x-request-id':'req_fake'},json={
        'error':{'code':code,'type':kind,'message':message}}))
    response = connect(client)
    assert response.status_code == status
    info = response.json()['ai_error']
    assert info['status_code'] == status and info['stage'] == 'provider_request'
    assert (info['code'],info['type'],info['category']) == (code,kind,category)
    assert 'Provider detail' in info['message']
    assert info['sdk_version'] and info['diagnostic_id']
    assert KEY not in response.text + caplog.text and 'other-secret' not in response.text + caplog.text
    assert response.headers['cache-control'] == 'no-store'
    assert not client.get('/api/assistant/ai/settings').json()['connected']


@pytest.mark.parametrize('exception,status,category',[(httpx2.ConnectError,502,'network'),(httpx2.ReadTimeout,504,'timeout')])
def test_transport_errors_are_distinct_and_do_not_log_chained_secrets(probe,caplog,exception,status,category):
    client, _, _, _, _, install = probe
    def fail(request):
        raise exception(KEY,request=request)
    install(fail)
    response = connect(client)
    assert response.status_code == status
    assert response.json()['ai_error']['category'] == category
    assert response.json()['ai_error']['status_code'] is None
    assert KEY not in response.text + caplog.text


def test_unusable_http_200_is_an_after_response_failure_not_authentication(probe):
    client, _, _, _, calls, install = probe
    install(lambda req: httpx2.Response(200,json=completed(output=[])))
    response = connect(client)
    assert response.status_code == 502 and len(calls) == 1
    info = response.json()['ai_error']
    assert (info['stage'],info['category'],info['status_code']) == ('response_validation','response_validation',200)
    assert info['code'] == 'unusable_test_response'


def test_constructor_failure_is_before_request_with_safe_traceback(probe,monkeypatch,caplog):
    client, _, _, ai, calls, _ = probe
    def broken(value):
        raise TypeError('Unexpected client parameter ' + KEY)
    monkeypatch.setattr(ai,'client',broken)
    response = connect(client)
    assert response.status_code == 500 and not calls
    info = response.json()['ai_error']
    assert info['stage'] == 'client_initialization' and info['exception_class'] == 'TypeError'
    assert 'Traceback (most recent call last)' in caplog.text and 'broken' in caplog.text
    assert KEY not in response.text + caplog.text


def test_credential_storage_failure_is_after_request_and_not_hidden_as_bad_key(probe,monkeypatch,caplog):
    client, _, _, ai, calls, _ = probe
    def broken(*args):
        raise RuntimeError(KEY)
    monkeypatch.setattr(ai,'remember',broken)
    response = connect(client)
    assert response.status_code == 500 and len(calls) == 1
    assert response.json()['ai_error']['stage'] == 'credential_storage'
    assert KEY not in response.text + caplog.text


@pytest.mark.parametrize('changes,status', [({'api_key':' '*20},422),({'api_key':'sk-line\nbreak-not-valid'},422),
    ({'model':'bad model'},422),({'consent':False},400)])
def test_invalid_local_input_fails_before_sdk_request(probe,changes,status):
    client, _, _, _, calls, _ = probe
    assert connect(client,**changes).status_code == status
    assert not calls


def test_failed_new_connection_preserves_previous_valid_session(probe):
    client, _, _, _, _, install = probe
    assert connect(client).status_code == 200
    old_cookie = client.cookies.get('life_inbox_ai')
    install(lambda req: httpx2.Response(401,json={'error':{'code':'invalid_api_key','type':'invalid_request_error','message':'Bad key'}}))
    assert connect(client,api_key='sk-another-fake-invalid-key').status_code == 401
    assert client.cookies.get('life_inbox_ai') == old_cookie
    assert client.get('/api/assistant/ai/settings').json()['connected'] is True
