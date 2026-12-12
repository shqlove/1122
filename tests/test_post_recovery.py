"""Recovery checks use no real credentials, media or cloud requests."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from dialogue_tool import post_runner
from dialogue_tool.workbench import read_json, save_json


@pytest.fixture
def runtime(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(post_runner.__file__).parent / 'post_runtime'))
    import postprocess as p
    import post_connection as net
    import aliyun_bridge as asr
    monkeypatch.setattr(p, 'HERE', tmp_path)
    monkeypatch.setattr(asr, 'credentials', lambda: ('private', 'wss://example.invalid'))
    monkeypatch.setattr(asr, 'command', lambda args: None)
    monkeypatch.setattr(net, 'getproxies', lambda: {'https': 'http://127.0.0.1:1234'})
    monkeypatch.setattr(net, 'proxy_bypass', lambda _: False)
    monkeypatch.setattr(sys, 'path', list(sys.path))
    return p, net, asr


def test_proxy_route_and_no_audio_in_probe(runtime, monkeypatch, tmp_path):
    p, net, asr = runtime
    calls = []
    def connect(url, **opts):
        calls.append(opts)
        if opts.get('http_proxy_host'):
            raise TimeoutError('private')
        return SimpleNamespace(close=lambda **kw: None)  # no send method
    monkeypatch.setitem(sys.modules, 'websocket', SimpleNamespace(create_connection=connect))
    assert net.probe(tmp_path, 'system')['route'] == '直连'
    assert len(calls) == 2 and calls[1]['http_no_proxy'] == ['*']
    assert calls[0]['sslopt']['check_hostname'] and calls[0]['redirect_limit'] == 0
    assert net.probe(tmp_path, 'direct')['ok'] and len(calls) == 3
    monkeypatch.setattr(net, 'proxy_bypass', lambda _: True)
    assert list(net.routes('wss://example.invalid', 'system')) == [('直连', {'http_no_proxy': ['*']})]


def test_connect_failure_recoverable_but_after_write_no_auto_retry(runtime, monkeypatch, tmp_path):
    p, net, asr = runtime
    calls = []
    def connect(url, **opts):
        calls.append('connect')
        if len(calls) <= 2:
            raise TimeoutError('private')
        def send(raw):
            assert job['aliyun']['status'] == 'submitting'
            calls.append('send')
            raise TimeoutError('private')
        return SimpleNamespace(send=send, close=lambda: None)
    monkeypatch.setitem(sys.modules, 'websocket', SimpleNamespace(create_connection=connect))
    job = dict(source='foo', sourceSha256='hash', media={'duration': 3})
    def run():
        return asr.AliyunCaptions({'ffmpeg': 'mock'}).captions(job, {}, tmp_path, lambda: None, recognize=True)
    with pytest.raises(ValueError, match='未提交音频'):
        run()
    assert job['aliyun']['status'] == 'connection_failed'
    with pytest.raises(ValueError, match='TimeoutError'):
        run()
    assert job['aliyun']['status'] == 'uncertain'
    assert 'private' not in str(job) and len(job['aliyun_attempts']) == 1
    with pytest.raises(ValueError, match='未完整结束'):
        run()
    assert calls == ['connect','connect','connect','send']


def test_confirmed_worker_rejects_replay_and_tampering(runtime, tmp_path, monkeypatch):
    p, net, asr = runtime
    src = tmp_path / 'raw' / 'clip.mp4'
    src.parent.mkdir()
    src.write_bytes(b'original')
    bgm = tmp_path / 'music.wav'
    bgm.write_bytes(b'bgm')
    sha = p.sha256(src)
    cfg = dict(inputRoot=str(src.parent), bgmPath=str(bgm), bgmSha256=p.sha256(bgm),
               audio={}, captions={}, profileVersion='v', export={}, quality={})
    batch = 'a'*16
    profile = p.profile_hash(cfg)
    jid = p.fingerprint({'source': str(src), 'sha256': sha, 'profile': profile})[:16]
    item = f'post:{batch}:{jid}'
    job = dict(id=jid, source=str(src), sourceSha256=sha, status='failed',
               aliyun={'status':'uncertain', 'task_id':'old'})
    manifest = tmp_path / 'batches' / batch / 'manifest.json'
    save_json(manifest, dict(id=batch, profile=cfg, profileHash=profile, jobs=[job],
                             selectedJobIds=[jid], batch=str(src.parent)))
    calls = []
    def execute(row, manifest, path, **options):
        assert row['aliyun_attempts'][0]['task_id'] == 'old' and 'aliyun' not in row
        assert options == {'recognize':True, 'network':'system'}
        calls.append(row['id'])
        row.update(status='complete', captions={'path':'done'})
        save_json(path,manifest)
    monkeypatch.setattr(p, 'run_job', execute)
    monkeypatch.setattr(p, 'configured', lambda _:cfg)
    def run(tid='old'):
        req = tmp_path / 'run' / 'request.json'
        save_json(req, dict(runtime=str(tmp_path), state=dict(id='run',count=1), recognize=True,
                  items=[dict(item_id=item, source=str(src), source_sha256=sha, project_name='test')],
                  network='system', retry=dict(task_id=tid, batch_id=batch, job_id=jid, source_sha256=sha)))
        monkeypatch.setattr(sys,'argv',['runner',str(req)])
        post_runner.main()
        return read_json(req.with_name('state.json'))
    assert run('stale')['status']=='failed' and calls==[]
    src.write_bytes(b'changed')
    assert run()['status']=='failed' and calls==[]
    src.write_bytes(b'original')
    assert run()['status']=='complete'
    assert run()['status']=='failed'
    assert calls==[jid] and read_json(manifest)['jobs'][0]['status']=='complete'
