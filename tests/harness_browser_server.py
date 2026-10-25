"""Disposable browser-test server. All AI/email transports are synthetic.

Launch only through harness_browser.cjs, never as a normal application entry point.
"""
import json
import os
from pathlib import Path
from types import SimpleNamespace

import requests
import uvicorn

assert os.getenv('LIFE_INBOX_AUDIT') == '1', 'Explicit disposable audit opt-in required'
audit_root = Path(os.environ['LIFE_INBOX_LOCAL_DATA_DIR']).resolve()
assert audit_root.name.startswith('harness-audit-')
assert Path(os.environ['DATABASE_URL'].removeprefix('sqlite:///')).resolve().is_relative_to(audit_root)
assert os.environ.get('PYTHON_DOTENV_DISABLED') == '1'

from app import assistant_ai as ai, ai_provider


def content(model, messages):
    probe = isinstance(messages, str)
    if probe:
        return 'OK'
    data = json.loads(next(m['content'] for m in messages if m['role'] == 'user'))
    if 'evidence' in data and 'required_detail' in data:
        return json.dumps({'answer': data['evidence'][0]['text'],
            'citation_ids':[data['evidence'][0]['id']], 'insufficient':False})
    if 'message' in data:
        return json.dumps({'reply':'Synthetic provider output; actions are never executed.', 'proposals':[]})
    return json.dumps({'text':'Synthetic editable draft.'})


def envelope(text):
    return {'id':'resp_audit','object':'response','created_at':1,'model':'audit-model','status':'completed',
        'error':None,'incomplete_details':None,'output':[{'id':'msg_audit','type':'message','role':'assistant',
        'status':'completed','content':[{'type':'output_text','text':text,'annotations':[]}]}],
        'usage':{'input_tokens':8,'output_tokens':2,'total_tokens':10}}


# Use the installed SDK and real adapter parsers, replacing only HTTP transport.
try:
    import httpx2 as transport
except ImportError:
    import httpx as transport
from openai import OpenAI


def openai_transport(request):
    body = json.loads(request.content)
    probe = isinstance(body.get('input'), str)
    if not probe and body.get('model') == 'audit-quota':
        return transport.Response(429,json={'error':{'code':'insufficient_quota','message':'Synthetic quota'}})
    if '/embeddings' in request.url.path:
        return transport.Response(200,json={'object':'list','data':[
            {'object':'embedding','index':i,'embedding':[1.,0.]} for i in range(len(body['input']))],
            'model':body['model'],'usage':{'prompt_tokens':1,'total_tokens':1}})
    return transport.Response(200,json=envelope(content(body['model'],body['input'])))


def mocked_post(url, **kwargs):
    if not url.startswith(ai_provider.ENDPOINT):
        raise AssertionError('External POST blocked by browser audit')
    body=kwargs['json']; model=url[len(ai_provider.ENDPOINT):].split(':')[0]
    if ':batchEmbedContents' in url:
        data={'embeddings':[{'values':[1.,0.]} for _ in body['requests']]}
    else:
        parts=body['contents']; raw=parts[-1]['parts'][0]['text']
        probe=raw == 'Reply with OK.'
        if not probe and model == 'audit-quota':
            return SimpleNamespace(status_code=429,json=lambda:{'error':{'message':'Synthetic quota limit: 0'}})
        text='OK' if probe else content(model,[{'role':'user','content':raw}])
        data={'candidates':[{'finishReason':'STOP','content':{'parts':[{'text':text}]}}],
              'usageMetadata':{'totalTokenCount':10}}
    return SimpleNamespace(status_code=200,json=lambda:data)


requests.post = mocked_post
requests.get = lambda *a, **kw: (_ for _ in ()).throw(AssertionError('External GET blocked by browser audit'))
original_client = ai.client
ai.client = lambda value: original_client(value) if value.provider == 'gemini' else OpenAI(
    api_key=value.key,max_retries=0,timeout=25,
    http_client=transport.Client(transport=transport.MockTransport(openai_transport),trust_env=False))

if __name__ == '__main__':
    uvicorn.run('app.main:app',host='127.0.0.1',port=int(os.environ['LIFE_INBOX_AUDIT_PORT']))
