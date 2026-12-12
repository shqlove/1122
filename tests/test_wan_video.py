import io
import json
import ssl
from email import policy as email_policy
from email.parser import BytesParser

from PIL import Image
import subprocess
from urllib.request import Request
from pathlib import Path

import pytest

from dialogue_tool import wan_video as wan
from dialogue_tool.agent import AgentManager
from dialogue_tool.service import Service
from dialogue_tool.settings import settings
from dialogue_tool.video_queue import VideoQueue
from dialogue_tool.workbench import PostWorkbench


CONFIG = {'model': wan.MODEL, 'common_prompt': '小猫在屋顶奔跑', 'resolution': '480P', 'ratio': 'adaptive', 'duration': 5}


@pytest.fixture
def host(tmp_path, monkeypatch):
    service = Service({**settings(), 'data': str(tmp_path / 'data'), 'video_archive': str(tmp_path / 'archive')})
    queue = VideoQueue(service)
    api = PostWorkbench(service)
    api._video_queue = queue
    def immediate(jid, operation):
        operation()
        return True
    monkeypatch.setattr(queue, '_start', immediate)
    monkeypatch.setattr(queue, '_ensure_scheduler', lambda: None)
    monkeypatch.setattr(wan, 'api_key', lambda cfg: 'test-key')
    return api


def test_text_job_approval_poll_and_delivery(host, monkeypatch, tmp_path):
    queue = host._video_queue
    requests = []
    states = iter(['PENDING', 'RUNNING', 'SUCCEEDED'])
    def transport(key, path, body=None):
        assert key == 'test-key'
        requests.append((path, body))
        if body:
            assert body == {'model': wan.MODEL, 'input': {'prompt': CONFIG['common_prompt']},
                            'parameters': {'resolution': '480P', 'duration': 5, 'ratio': 'adaptive'}}
            assert queue.rows()[0]['submit_id']
            return {'output': {'task_id': 'remote', 'task_status': 'PENDING'}}
        assert path == '/tasks/remote'
        return {'output': {'task_id': 'remote', 'task_status': next(states), 'video_url': 'https://cdn.example/video'}}
    monkeypatch.setattr(wan, 'request', transport)
    sample = tmp_path / 'sample.mp4'
    subprocess.run([queue.service.config['ffmpeg'], '-loglevel', 'error', '-f', 'lavfi', '-i',
                    'color=s=32x32:d=5', '-c:v', 'mpeg4', str(sample)], check=True)
    monkeypatch.setattr(wan, 'open_video', lambda url: sample.open('rb'))
    result = host.workbench_wan_prepare(CONFIG, 'a'*32)
    assert host.workbench_wan_prepare(CONFIG, 'a'*32) == result
    row, = queue.rows()
    assert not requests and not row['references']
    assert row['card']['ceiling'] == 150 and row['card']['currency'] == 'CNY'
    jid = row['id']
    card = {'job_id': jid, 'card_id': row['card']['id'], 'ceiling': 150}
    with pytest.raises(ValueError):
        host.workbench_video_approve_batch([{**card, 'ceiling': 1}], jid)
    assert host.workbench_video_approve_batch([card], jid)[0]['ok']
    with pytest.raises(ValueError):
        host.workbench_video_approve_batch([card], jid)
    queue._watch(jid)
    queue._watch(jid)
    row, = queue.rows()
    assert row['complete_ready'] and row['task_id'] == 'remote'
    assert Path(row['complete_output']).read_bytes() == Path(row['archive_path']).read_bytes() == sample.read_bytes()
    assert len(requests) == 4
    assert host.workbench_tasks()['items'][0]['provider'] == 'wan'


@pytest.mark.parametrize('empty_response', [False, True], ids=['timeout', 'null-output'])
def test_unknown_submission_never_reposts(host, monkeypatch, empty_response):
    calls = []
    def disconnected(key, path, body=None):
        calls.append(path)
        if empty_response:
            return {'output': None}
        raise TimeoutError('timeout')
    monkeypatch.setattr(wan, 'request', disconnected)
    queue = host._video_queue
    jid = host.workbench_wan_prepare(CONFIG, 'b'*32)['batch_id']
    card = queue.rows()[0]['card']
    with pytest.raises(wan.WanError):
        queue.approve(jid, card['id'], card['ceiling'])
    queue.resume()
    queue.refresh(jid)
    assert calls == [wan.CREATE]
    row = queue.rows()[0]
    assert row['phase'] == 'attention' and row['submit_id'] and not row['task_id']
    if empty_response:
        assert '缺少有效的 output' in row['task_error']


def test_async_headers(monkeypatch):
    seen = []
    class Opener:
        def open(self, req, timeout):
            seen.append(req)
            return io.BytesIO(b'{"output":{"task_id":"x"}}')
    monkeypatch.setattr(wan, 'build_opener', lambda handler: Opener())
    wan.request('secret', wan.CREATE, wan.payload(CONFIG))
    wan.request('secret', '/tasks/x')
    post, get = seen
    assert post.get_method() == 'POST' and json.loads(post.data)['input']['prompt'] == CONFIG['common_prompt']
    assert dict(post.header_items())['X-dashscope-async'] == 'enable'
    assert get.get_method() == 'GET' and get.data is None
    assert all(req.get_header('Authorization') == 'Bearer secret' for req in seen)


@pytest.mark.parametrize('changes', [{'duration': 1}, {'duration': 31}, {'duration': 2.5},
                                     {'resolution': '4K'}, {'ratio': '2:1'}, {'common_prompt': ' '}])
def test_invalid_parameters(changes):
    with pytest.raises(ValueError):
        wan.payload({**CONFIG, **changes})


def test_agent_follows_text_job_only_in_own_project(host, monkeypatch, tmp_path):
    queue = host._video_queue
    monkeypatch.setattr('dialogue_tool.video_queue.queue_for', lambda service: queue)
    agent = AgentManager(queue.source)
    source = tmp_path / 'source.mp4'
    source.write_bytes(b'source')
    pid = queue.source.projects.create(source)['id']
    other = queue.source.projects.create(source)['id']

    def call(project, name, **args):
        result = agent._tool(project, {'tool': 'workbench_' + name, 'callId': name, 'arguments': args}, [])
        return json.loads(result['contentItems'][0]['text'])

    jid, = call(pid, 'create_wan_text_job', common_prompt='雨中小猫')['job_ids']
    assert [r['id'] for r in call(pid, 'read_video_jobs')['jobs']] == [jid]
    assert call(pid, 'refresh_video_job', job_id=jid)['jobs'][0]['phase'] == 'awaiting_approval'
    with pytest.raises(ValueError, match='没有参考图片'):
        call(pid, 'view_video_job', job_id=jid)
    with pytest.raises(ValueError, match='没有参考图片'):
        call(pid, 'review_video_job', job_id=jid, sha_a='a', sha_b='b')
    with pytest.raises(ValueError, match='不属于当前来源项目'):
        call(other, 'refresh_video_job', job_id=jid)


def test_key_whitespace_and_local_configuration(monkeypatch, tmp_path):
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    monkeypatch.setenv('DASHSCOPE_API_KEY', '  env-key\n')
    assert wan.api_key({}) == 'env-key'
    monkeypatch.delenv('DASHSCOPE_API_KEY')
    monkeypatch.setattr(wan, 'credentials', lambda config: (' file-key\r\n', ''))
    assert wan.api_key({}) == 'file-key'
    monkeypatch.setenv('DASHSCOPE_API_KEY', '  ')
    with pytest.raises(wan.WanError, match='配置阿里云语音识别.bat'):
        wan.api_key({})


def test_dedicated_wan_key_precedes_shared_credentials(monkeypatch, tmp_path):
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    monkeypatch.setenv('DASHSCOPE_API_KEY', 'other-account')
    path = tmp_path / '.dialogue-workbench' / 'wan-video-api-key.txt'
    path.parent.mkdir()
    path.write_text('wan-test-key\n', encoding='utf-8-sig')
    assert wan.api_key({}) == 'wan-test-key'
    path.write_text('', encoding='utf8')
    with pytest.raises(wan.WanError, match='万相专用文件'):
        wan.api_key({})


def test_local_wan_settings_never_return_key_or_request_network(qc_media, tmp_path, monkeypatch):
    host, _, _ = qc_media
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    monkeypatch.delenv('DASHSCOPE_API_KEY', raising=False)
    monkeypatch.setattr(wan, 'credentials', lambda cfg: ('', ''))
    monkeypatch.setattr(wan, 'request', lambda *a: pytest.fail('settings must stay offline'))
    assert host.wan_key_status() == {'source': '未配置', 'valid': False}
    monkeypatch.setenv('DASHSCOPE_API_KEY', 'bad key')
    assert host.wan_key_status() == {'source': '环境变量 DASHSCOPE_API_KEY', 'valid': False}
    result = host.wan_save_key('sk-test-private')
    assert result == host.wan_key_status() == {'source': '万相专用文件', 'valid': True}
    with pytest.raises(ValueError, match='百炼') as error:
        host.wan_save_key('bad-private')
    assert 'bad-private' not in str(error.value)
    assert wan._key_path().read_text('utf8') == 'sk-test-private'


def saved_submission(host, duration=5):
    queue = host._video_queue
    jid = host.workbench_wan_prepare({**CONFIG, 'duration': duration}, 'c'*32)['batch_id']
    job = queue.service.projects.get(jid)
    cfg = job['generation']
    del cfg['pending_approval']
    cfg['tasks'] = {jid: {'group_id': jid, 'submit_id': 'local-id', 'task_id': 'remote-id', 'status': 'submitted'}}
    queue.service.projects.save(job)
    return job


@pytest.mark.parametrize('duration, actual, width, height, valid', [
    (15, 16.5, 1280, 720, True), (30, 27, 1280, 720, True), (15, 16.6, 1280, 720, False),
    (30, 30, 1280, None, False), (30, 30, 0, 720, False)])
def test_download_validates_duration_and_dimensions(host, monkeypatch, duration, actual, width, height, valid):
    job = saved_submission(host, duration)
    task = job['generation']['tasks'][job['id']]
    task.update(status='completed', video_url='https://example.test/video')
    monkeypatch.setattr(wan, 'open_video', lambda url: io.BytesIO(b'video'))
    monkeypatch.setattr(wan, 'probe', lambda *args: {'format': {'duration': actual}, 'streams': [
        {'codec_type': 'video', 'width': width, 'height': height}]})
    if valid:
        wan.download(host._video_queue.service, job)
        assert Path(task['output']).is_file()
    else:
        with pytest.raises(wan.WanError, match='时长或视频轨道异常'):
            wan.download(host._video_queue.service, job)
        assert 'output' not in task


@pytest.mark.parametrize('failure', [ssl.SSLError('interrupted'), OSError('reset'), wan.MediaError('truncated')])
def test_download_retry_requeries_by_original_id(host, monkeypatch, failure):
    queue = host._video_queue
    job = saved_submission(host)
    jid = job['id']
    queried, downloaded = [], []
    def query(key, path):
        queried.append(path)
        return {'output': {'task_id': 'remote-id', 'task_status': 'SUCCEEDED',
                           'video_url': f'https://example.test/{len(queried)}'}}
    def open_video(url):
        downloaded.append(url)
        if len(downloaded) == 1 and isinstance(failure, OSError):
            raise failure
        return io.BytesIO(b'video')
    def probe(*args):
        if len(downloaded) == 1:
            raise failure
        return {'format': {'duration': 5}, 'streams': [{'codec_type': 'video', 'width': 32, 'height': 32}]}
    monkeypatch.setattr(wan, 'request', query)
    monkeypatch.setattr(wan, 'open_video', open_video)
    monkeypatch.setattr(wan, 'probe', probe)
    queue._watch(jid)
    row, = queue.rows()
    assert row['phase'] == 'retry_wait' and row['tracking']['retry_counts']['download'] == 1
    assert not list(Path(job['directory']).rglob('video.partial'))
    monkeypatch.setattr('dialogue_tool.video_queue.time.time', lambda: row['tracking']['next_attempt_at'] + 1)
    queue._run_due()
    row, = queue.rows()
    assert row['complete_ready'] and row['submit_id'] == 'local-id'
    assert queried == ['/tasks/remote-id'] * 2
    assert downloaded == ['https://example.test/1', 'https://example.test/2']


@pytest.mark.parametrize('response', [OSError('reset'), ssl.SSLError('interrupted'), b'not json',
                                      b'null', b'[]', b'{"output":null}', b'{"output":[]}'])
def test_invalid_query_responses_are_retryable(host, monkeypatch, response):
    class Opener:
        def open(self, req, timeout):
            assert req.get_method() == 'GET'
            if isinstance(response, OSError):
                raise response
            return io.BytesIO(response)
    monkeypatch.setattr(wan, 'build_opener', lambda handler: Opener())
    job = saved_submission(host)
    with pytest.raises(wan.WanError) as error:
        wan.query(host._video_queue.service, job)
    assert error.value.retryable


def test_download_redirect_requires_https():
    handler = wan.HttpsVideoRedirect()
    req = Request('https://example.test/initial')
    for url in ('http://example.test/unsafe', 'ftp://example.test/unsafe'):
        with pytest.raises(wan.WanError, match='非 HTTPS'):
            handler.redirect_request(req, None, 302, 'Found', {}, url)
    target = 'https://cdn.example.test/file'
    assert handler.redirect_request(req, None, 302, 'Found', {}, target).full_url == target


@pytest.fixture
def scene(host, tmp_path):
    from dialogue_tool.scene_sheet import SceneSheets
    queue = host._video_queue
    store = SceneSheets(queue.source.projects.root)
    assets = {}
    for i, slot in enumerate(('a_image', 'b_image', 'scene_image', 'a_audio', 'b_audio')):
        if i < 3:
            path = tmp_path / (slot + '.png')
            Image.new('RGB', (8, 8), (i, 10, 30)).save(path)
        else:
            path = tmp_path / (slot + ('.flac' if i == 3 else '.wav'))
            subprocess.run([queue.service.config['ffmpeg'], '-v', 'error', '-f', 'lavfi', '-i',
                            f'sine=f={220*i}:d=7.5', str(path)], check=True)
        assets[slot] = store.import_file(slot, path, queue.service.config, channel='wan')['asset_id']
    shot = {'speaker': 'A', 'focus': 'A', 'seconds': 5.5, 'text': '台词' * 9}
    sheet = store.save({'name': '40岁以后赚大钱', 'revision': 0, 'channel': 'wan', 'assets': assets,
                        'a_name': '甲', 'b_name': '乙', 'setting': '窗边茶室',
                        'shots': [shot] * 4 + [dict(shot, seconds=6)]})
    return queue, store, sheet


def test_policy_upload_and_resolve_header(tmp_path, monkeypatch):
    path = tmp_path / '中文参考图.png'
    path.write_bytes(b'image bytes')
    data = dict(upload_host='https://bucket.oss-cn-beijing.aliyuncs.com', upload_dir='tmp/resources',
                oss_access_key_id='id', policy='policy', signature='sig', x_oss_object_acl='private',
                x_oss_forbid_overwrite='true')
    requests = []
    class Opener:
        def open(self, req, timeout):
            requests.append(req)
            if req.get_method() == 'GET':
                assert req.full_url == wan.BASE + '/uploads?action=getPolicy&model=wan3.0-video'
                assert req.get_header('Authorization') == 'Bearer key'
                return io.BytesIO(json.dumps({'data': data}).encode())
            if req.full_url == data['upload_host']:
                assert req.get_header('Authorization') is None
                reply = io.BytesIO()
                reply.status = 204
                return reply
            return io.BytesIO(b'{}')
    def opener(handler):
        assert isinstance(handler, wan.NoRedirect)
        return Opener()
    monkeypatch.setattr(wan, 'build_opener', opener)
    url = wan.upload_media('key', path)
    post = requests[1]
    message = BytesParser(policy=email_policy.default).parsebytes(
        ('Content-Type: ' + post.get_header('Content-type') + '\r\n\r\n').encode() + post.data)
    parts = {v.get_param('name', header='content-disposition'): v for v in message.iter_parts()}
    assert parts['file'].get_payload(decode=True) == path.read_bytes()
    assert parts['file'].get_filename().isascii() and parts['file'].get_filename().endswith('.png')
    assert url == 'oss://' + parts['key'].get_content() and url.startswith('oss://tmp/resources/')
    assert [parts[k].get_content() for k in ('OSSAccessKeyId', 'policy', 'Signature', 'x-oss-object-acl',
                                              'x-oss-forbid-overwrite')] == ['id', 'policy', 'sig', 'private', 'true']
    body = wan.payload(dict(CONFIG, prompt_extend=False))
    body['input']['media'] = [{'type': 'reference_image', 'url': url}]
    wan.request('key', wan.CREATE, body)
    assert requests[-1].get_header('X-dashscope-ossresourceresolve') == 'enable'
    for host in ('http://bucket.aliyuncs.com', 'https://aliyuncs.com.evil.example', 'https://evilaliyuncs.com'):
        data['upload_host'] = host
        with pytest.raises(wan.WanError, match='官方'):
            wan.upload_media('key', path)
        assert requests[-1].get_method() == 'GET'


@pytest.mark.parametrize('two_parts', [False, True])
def test_scene_roundtrip_and_lossless_assembly(scene, host, monkeypatch, tmp_path, two_parts):
    queue, store, sheet = scene
    if two_parts:
        sheet = store.save(dict(sheet, shots=sheet['shots'] + [dict(sheet['shots'][0], seconds=4)]))
    preview = queue.preview_scene_sheet(store, sheet, {})
    assert preview['currency'] == 'CNY' and preview['provider'] == 'wan'
    assert preview['total_fee_fen'] == (960 if two_parts else 840)
    assert [p['duration'] for p in preview['segments']] == ([28, 4] if two_parts else [28])
    first = preview['segments'][0]
    tokens = ['图片1', '图片2', '图片3', '音频1', '音频2']
    assert [r['token'] for r in first['references']] == tokens
    assert all(t in first['bound_prompt'] for t in tokens)
    assert first['estimated_fee_fen'] == 840 and not first['warnings']
    created = queue.create_from_scene_sheet(store, sheet, {})
    uploads, posts, cards = [], [], []
    def upload(key, path):
        assert path.suffix in ('.png', '.wav')
        if path.suffix == '.wav':
            assert path.read_bytes()[:4] == b'RIFF'
        uploads.append(path)
        return f'oss://tmp/{len(uploads)}'
    monkeypatch.setattr(wan, 'upload_media', upload)
    clips = {}
    def transport(key, route, body=None):
        if body is None:
            jid = route.split('/')[-1]
            return {'output': {'task_id': jid, 'task_status': 'SUCCEEDED', 'video_url': 'https://test/' + jid}}
        jid = created['job_ids'][len(posts)]
        persisted = queue.service.projects.get(jid)['generation']
        assert persisted['tasks'][jid]['submit_id'] and 'pending_approval' not in persisted
        params = body['parameters']
        assert params['prompt_extend'] is False
        assert [r['type'] for r in body['input']['media']] == ['reference_image']*3 + ['reference_audio']*2
        assert [r['url'] for r in body['input']['media']] == [f'oss://tmp/{i}' for i in range(len(uploads)-4, len(uploads)+1)]
        assert body['input']['prompt'] == preview['segments'][len(posts)]['bound_prompt']
        path = tmp_path / (jid + '.mp4')
        subprocess.run([queue.service.config['ffmpeg'], '-v', 'error', '-f', 'lavfi', '-i',
                        'color=s=32x32:r=5', '-f', 'lavfi', '-i', 'sine=f=440:r=24000', '-t', str(params['duration']),
                        '-c:v', 'mpeg4', '-c:a', 'aac', str(path)], check=True)
        clips[jid] = path
        posts.append(body)
        return {'output': {'task_id': jid}}
    monkeypatch.setattr(wan, 'request', transport)
    monkeypatch.setattr(wan, 'open_video', lambda url: clips[url.split('/')[-1]].open('rb'))
    for jid in created['job_ids']:
        job = queue.service.projects.get(jid)
        row = next(r for r in queue.rows() if r['id'] == jid)
        assert row['phase'] == 'needs_review' and not row['card']
        assert row['scene_sheet_id'] == sheet['id'] and row['sheet_revision'] == sheet['revision']
        assert [r['token'] for r in row['references']] == tokens
        assert all(Path(r['path']).is_relative_to(job['directory']) and wan._sha(Path(r['path'])) == r['sha256']
                   for r in row['references'])
        assert queue.review(jid)
        row = next(r for r in queue.rows() if r['id'] == jid)
        assert row['phase'] == 'awaiting_approval'
        cards.append(dict(job_id=jid, card_id=row['card']['id'], ceiling=row['card']['ceiling']))
    assert not uploads and not posts
    with pytest.raises(ValueError):
        host.workbench_video_approve_batch([dict(cards[0], ceiling=1), *cards[1:]], created['batch_id'])
    assert all(r['ok'] for r in host.workbench_video_approve_batch(cards, created['batch_id']))
    assert all(r['complete_ready'] and Path(r['archive_path']).exists() for r in queue.rows())
    assert all(not p.exists() for p in uploads)
    items = queue.library_items()
    assert all(i['scene_sheet_id'] == sheet['id'] and i['project_name'] == sheet['name'] for i in items)
    assert all(len(i['references']) == 5 for i in items if i['kind'] == 'generation')
    from dialogue_tool.scene_qc import SceneQC
    qc = SceneQC(queue.source.projects.root, queue.source.config)
    complete = next(i for i in items if i['kind'] == ('assembly' if two_parts else 'generation'))
    target = qc.target(complete)
    assert qc.record(target)['scene_sheet_id'] == sheet['id']
    assert [line['expected_text'] for line in qc.skeleton(target, sheet['id'])] == [s['text'] for s in sheet['shots']]
    task_item = next(i for i in host.workbench_tasks()['items'] if i.get('job_id'))
    assert task_item['project_name'] == sheet['name'] and task_item['provider'] == 'wan'
    assert all(host.workbench_history_reference(task_item['id'], r['sha256'])['url']
               for r in task_item['references'])
    if two_parts:
        merged, = [i for i in items if i['kind'] == 'assembly']
        assert merged['duration'] == pytest.approx(32, abs=.3)
        def packet_hashes(path, stream):
            return subprocess.check_output([queue.service.config['ffprobe'], '-v', 'error', '-select_streams', stream,
                '-show_packets', '-show_data_hash', 'sha256', '-show_entries', 'packet=data_hash',
                '-of', 'json', str(path)])
        for stream in ('v', 'a'):
            def hashes(path):
                return [p['data_hash'] for p in json.loads(packet_hashes(path, stream))['packets']]
            assert hashes(merged['path']) == [h for jid in created['job_ids'] for h in hashes(clips[jid])]
    queue.resume()
    assert len(posts) == len(cards)


def test_scene_preflight_duration_upload_failure_and_tamper(scene, monkeypatch, tmp_path):
    queue, store, sheet = scene
    long = tmp_path / 'long.wav'
    subprocess.run([queue.service.config['ffmpeg'], '-v', 'error', '-f', 'lavfi', '-i', 'sine=d=8', str(long)], check=True)
    asset = store.import_file('b_audio', long, queue.service.config)
    longer = dict(sheet, assets={**sheet['assets'], 'b_audio': asset['asset_id']})
    for invoke in (queue.preview_scene_sheet, queue.create_from_scene_sheet):
        with pytest.raises(wan.WanError, match=r'7.500.*8.000.*15.500.*取消勾选'):
            invoke(store, longer, {})
    assert not queue.rows()
    refs = queue.preview_scene_sheet(store, longer, {'include_b_audio': False})['segments'][0]['references']
    assert len(refs) == 4
    with pytest.raises(wan.WanError, match='15.500'):
        wan.prepare_media('key', [*refs, dict(refs[-1], path=str(long), sha256=asset['asset_id'])], queue.service.config)
    jid, = queue.create_from_scene_sheet(store, sheet, {})['job_ids']
    queue.review(jid)
    card = queue.rows()[0]['card']
    def fail(*args):
        raise wan.WanError('临时上传中断')
    monkeypatch.setattr(wan, 'upload_media', fail)
    monkeypatch.setattr(wan, 'request', lambda *a: pytest.fail('unexpected synthesis'))
    queue.approve(jid, card['id'], card['ceiling'])
    row, = queue.rows()
    assert row['phase'] == 'awaiting_approval' and row['card'] == card and not row['submit_id']
    Path(row['references'][-1]['path']).write_bytes(b'changed')
    monkeypatch.setattr(wan, 'upload_media', lambda *a: pytest.fail('unexpected upload'))
    queue.approve(jid, card['id'], card['ceiling'])
    row, = queue.rows()
    assert 'SHA-256' in row['error'] and row['card'] == card and not row['submit_id']


def test_scene_download_rejects_missing_audio(host, monkeypatch, tmp_path):
    job = saved_submission(host)
    job['video_job']['scene_sheet_id'] = 'scene'
    task = job['generation']['tasks'][job['id']]
    task.update(status='completed', video_url='https://test/video')
    clip = tmp_path / 'silent.mp4'
    cfg = host._video_queue.service.config
    subprocess.run([cfg['ffmpeg'], '-v', 'error', '-f', 'lavfi', '-i', 'color=s=32x32:d=5', str(clip)], check=True)
    monkeypatch.setattr(wan, 'open_video', lambda _: clip.open('rb'))
    with pytest.raises(wan.WanError, match='有效音轨'):
        wan.download(host._video_queue.service, job)
    assert 'output' not in task

def test_reference_format_size_count_and_order(scene, monkeypatch, tmp_path):
    queue, store, sheet = scene
    refs = queue.preview_scene_sheet(store, sheet, {})['segments'][0]['references']
    for invalid in ([refs[0]] * 11, [refs[-1]] * 6):
        with pytest.raises(wan.WanError, match='最多'):
            wan.validate_references(invalid, queue.service.config)
    for ref, limit in ((refs[0], 20), (refs[-1], 15)):
        path = tmp_path / ('large' + Path(ref['path']).suffix)
        with path.open('wb') as f:
            f.truncate(limit * 1024**2 + 1)
        with pytest.raises(wan.WanError, match=f'{limit} MiB'):
            wan.validate_references([dict(ref, path=str(path))], queue.service.config)
    with pytest.raises(wan.WanError, match='格式'):
        wan.validate_references([dict(refs[0], path='file.gif')], queue.service.config)
    monkeypatch.setattr(wan, 'upload_media', lambda key, path: 'oss://tmp/' + path.name)
    result = wan.prepare_media('key', [refs[3], refs[0], refs[4], refs[1], refs[2]], queue.service.config)
    assert [m['type'] for m in result] == ['reference_image'] * 3 + ['reference_audio'] * 2

def test_batch_preview_reuses_only_verified_audio_per_request(scene, monkeypatch):
    queue, store, sheet = scene
    calls, real_probe = [], wan.probe
    def counted(path, ffprobe):
        calls.append(path)
        return real_probe(path, ffprobe)
    monkeypatch.setattr(wan, 'probe', counted)
    first, missing, second = queue.preview_scene_batch(store, [sheet, dict(sheet, assets={}), sheet])
    assert 'error' in missing and first == second and 'segments' not in first
    assert len(calls) == 2 and not queue.rows()
    assert queue.preview_scene_batch(store, [sheet]) == [first] and len(calls) == 4
    Path(calls[0]).write_bytes(b'changed')
    assert '变化' in queue.preview_scene_batch(store, [sheet])[0]['error']
