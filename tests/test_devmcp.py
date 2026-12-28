import asyncio
import hashlib
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit, urlencode

import httpx
import pytest
from starlette.applications import Starlette

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from auth import OAuth, Settings, OAuthError, BearerGate, b64
from machine import Machine, checked_path


@pytest.fixture
def oauth(tmp_path):
    return OAuth(Settings('https://example.up.railway.app','p'*30,'s'*42,str(tmp_path/'auth.sqlite')))


class FakeFiles:
    def __init__(self, root): self.root=root
    def local(self,p):
        assert p.startswith('/home/user')
        return self.root / Path(p).relative_to('/home/user')
    def write(self,p,data):
        f=self.local(p);f.parent.mkdir(parents=True,exist_ok=True);f.write_text(data)
    def read(self,p):return self.local(p).read_text()
    def list(self,p):
        return [SimpleNamespace(name=f.name,path=f'/home/user/{f.relative_to(self.root)}',type='file',size=f.stat().st_size) for f in self.local(p).iterdir()]


class FakeCommands:
    def __init__(self,root): self.root=root
    def run(self,cmd,timeout=None,cwd=None,background=False):
        if background:
            return SimpleNamespace(pid=531)
        p=subprocess.run(cmd.replace('python ', 'python3 '),shell=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=timeout,cwd=self.root,text=True)
        return SimpleNamespace(stdout=p.stdout,stderr=p.stderr,exit_code=p.returncode)
    def list(self): return [SimpleNamespace(pid=531,cmd='python server.py')]
    def kill(self,pid): return True


class FakeSandbox:
    items={}
    next_id=0
    @classmethod
    def create(cls,timeout=1800,metadata=None):
        cls.next_id+=1
        obj=cls.__new__(cls)
        obj.sandbox_id=f'sandbox-{cls.next_id}'
        obj.root=Path(tempfile.mkdtemp(prefix='dev-mcp-fake-'))
        obj.files=FakeFiles(obj.root)
        obj.commands=FakeCommands(obj.root)
        obj.dead=False
        obj.metadata=metadata or {}
        cls.items[obj.sandbox_id]=obj
        return obj
    @classmethod
    def connect(cls,sandbox_id):
        obj=cls.items[sandbox_id]
        if obj.dead:raise ValueError('expired')
        return obj
    def kill(self):self.dead=True
    def get_host(self,port):return f'{port}-{self.sandbox_id}.e2b.app'


@pytest.fixture
def machine(oauth): return Machine(oauth,FakeSandbox)


def test_real_command_and_file_round_trip(machine):
    sid=machine.create()['workspace_id']
    machine.write(sid,'src/hello.py','print("Hello from persistent workspace")')
    x=machine.run(sid,'python src/hello.py')
    assert x['exit_code']==0
    assert x['stdout'].strip()=='Hello from persistent workspace'
    assert machine.read(sid,'src/hello.py')['content']=='print("Hello from persistent workspace")'
    assert 'src' in [f['name'] for f in machine.list_files(sid)['files']]


def test_nonzero_exit_is_not_success(machine):
    sid=machine.create()['workspace_id']
    x=machine.run(sid,'python -c "import sys;print(\'problem\',file=sys.stderr);sys.exit(13)"')
    assert x['exit_code']==13
    assert 'problem' in x['stderr']


def test_workspace_is_cryptographically_scoped(machine):
    sid=machine.create()['workspace_id']
    tampered=sid[:-5] + ('a' if sid[-5]!='a' else 'b') + sid[-4:]
    with pytest.raises(OAuthError): machine.status(tampered)
    assert machine.status(sid)['ready']


def test_new_workspaces_are_tagged_for_this_gateway(machine):
    handle = machine.create()['workspace_id']
    sid = machine.oauth.verify(handle, 'workspace')['sandbox_id']
    assert FakeSandbox.items[sid].metadata == {'dev_mcp_issuer': machine.issuer}


def test_workspace_closure(machine):
    sid=machine.create()['workspace_id']
    assert machine.close(sid)=={'closed':True}
    with pytest.raises(ValueError):machine.status(sid)


def test_path_boundaries():
    assert checked_path('app/main.py')=='/home/user/app/main.py'
    assert checked_path('/home/user/notes.txt')=='/home/user/notes.txt'
    for path in ['../etc/passwd','/etc/passwd','/home/user/../root/.ssh/id_rsa','/home/user-other/file','']:
        with pytest.raises(ValueError):checked_path(path)


def test_process_tools_and_preview(machine):
    sid=machine.create()['workspace_id']
    assert machine.start_process(sid,'python -m http.server 3000')['pid']==531
    assert machine.list_processes(sid)['processes'][0]['pid']==531
    assert machine.stop_process(sid,531)['stopped']
    assert machine.preview_url(sid,3000)['url'].startswith('https://3000-sandbox-')
    with pytest.raises(ValueError):machine.preview_url(sid,80)


def test_output_truncation(machine):
    sid=machine.create()['workspace_id']
    machine.output_limit=12
    x=machine.run(sid,'python -c "print(\'x\'*50)"')
    assert x['stdout_truncated'] and len(x['stdout'])==12


def test_token_signing_and_audience(oauth):
    signed=oauth.sign({'typ':'access','aud':oauth.cfg.base_url+'/mcp','scope':'dev:run'},100)
    assert oauth.verify(signed,'access',oauth.cfg.base_url+'/mcp')['scope']=='dev:run'
    with pytest.raises(OAuthError):oauth.verify(signed,'access','https://attacker/mcp')
    with pytest.raises(OAuthError):oauth.verify(signed,'refresh',oauth.cfg.base_url+'/mcp')


def test_redirect_uri_validation():
    assert OAuth.valid_redirect('https://chatgpt.com/connector/oauth/callback')
    assert OAuth.valid_redirect('http://localhost:8181/callback')
    assert not OAuth.valid_redirect('http://evil.com/callback')
    assert not OAuth.valid_redirect('https://alice:pw@example.com/callback')


def test_google_gemini_relay_uses_top_level_navigation(oauth):
    async def workflow():
        callback='https://oauth-redirect.googleusercontent.com/r/user_bound_custom-mcp-test'
        app=Starlette(routes=oauth.routes())
        transport=httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport,base_url='https://devmcp.example',follow_redirects=False) as client:
            registration=await client.post('/register',json={'redirect_uris':[callback]})
            assert registration.status_code==201
            cid=registration.json()['client_id']
            verifier='c'*64
            challenge=b64(hashlib.sha256(verifier.encode()).digest())
            state='gemini-state-preserved'
            q={'client_id':cid,'response_type':'code','redirect_uri':callback,
               'code_challenge':challenge,'code_challenge_method':'S256',
               'state':state,'scope':'dev:run offline_access'}
            page=await client.get('/authorize',params=q)
            assert page.status_code==200
            assert "form-action 'self' https://oauth-redirect.googleusercontent.com" in page.headers['content-security-policy']
            import re,html
            flow=html.unescape(re.search(r"name='request' value='([^']+)",page.text).group(1))
            response=await client.post('/authorize',data={'request':flow,'password':oauth.cfg.password})
            assert response.status_code==200
            assert "http-equiv='refresh'" in response.text
            assert 'Returning to Gemini' in response.text
            assert response.headers['cache-control']=='no-store'
            assert response.headers['referrer-policy']=='no-referrer'
            target_match=re.search(r"http-equiv='refresh' content='0;url=([^