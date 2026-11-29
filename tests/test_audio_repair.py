import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from dialogue_tool import speech
from dialogue_tool.projects import file_digest
from dialogue_tool.workbench import read_json, save_json


@pytest.fixture
def tts(qc_media, monkeypatch):
    api, target, _ = qc_media
    calls = []
    pricing = {'enabled': True, 'unit_characters': 10, 'costs': {'text_to_speech': 1}, 'point_precision': 2}
    def request(method, route, *args):
        calls.append((method, route, args))
        if route == 'pricing':
            assert method == 'GET'
            return pricing
        if route == 'speech/jobs':
            assert method == 'POST'
            return {'task_id': 'remote'}
        assert route == 'speech/jobs/remote' and method == 'GET'
        return {'task': {'task_id': 'remote', 'status': 'succeeded', 'output_url': 'mock'}}
    client = Mock()
    client.request.side_effect = request
    monkeypatch.setattr(speech, 'SpeechClient', lambda cfg: client)
    upload = Mock(return_value='asset')
    monkeypatch.setattr(speech, 'upload_reference', upload)
    def download(url, dst, cfg):
        subprocess.run([cfg['ffmpeg'], '-v', 'error', '-f', 'lavfi', '-i', 'sine=f=770:r=48000:d=1.15', str(dst)], check=True)
    monkeypatch.setattr(speech, 'download_audio', download)
    return api, target, calls, upload, pricing


def quote_line(api, target, start=2, end=3, ref=None):
    return api.repair_audio_quote(target['id'], start, end, '快坐下', ref or {'kind':'window','ref_start':0,'ref_end':2}, '平静')


def test_quote_requires_exact_confirmation_and_preserves_original_tracks(tts):
    api, target, calls, upload, _ = tts
    q = quote_line(api, target)
    for ceiling in (None, False, .29, float('nan'), float('inf')):
        with pytest.raises(ValueError, match='确认'):
            api.repair_audio_apply(q['quote_id'], ceiling)
    assert q['credits'] == .3 and len(calls) == 1
    upload.assert_not_called()
    item = api.repair_audio_apply(q['quote_id'], .3)
    assert item['parent_id'] == target['id'] and item['parent_sha256'] == target['sha256']
    assert file_digest(Path(target['path'])) == target['sha256']
    assert item['kind'] == 'repair' and item['path'] != target['path'] and item['sha256'] != target['sha256']
    assert api.repair_audio_apply(q['quote_id'], .3)['id'] == item['id']
    posted = [args for method, route, args in calls if route == 'speech/jobs']
    body, request_id = posted[0]
    assert len(posted) == 1 and request_id == item['request_id'] and body['text'] == '快坐下'
    assert body['emotion_description'] == '平静'
    def stream(path, args):
        return subprocess.check_output([api._service.config['ffmpeg'], '-v', 'error', '-i', path, *args, '-'])
    vid = ['-map', '0:v', '-c:v', 'copy', '-f', 'hash']
    pcm = ['-map', '0:a', '-c:a', 'pcm_s16le', '-f', 's16le']
    assert stream(item['path'], vid) == stream(target['path'], vid)
    old, new = (stream(v['path'], pcm) for v in (target, item))
    a, b = 2 * 48000 * 2, 3 * 48000 * 2
    assert len(old) == len(new) and old[:a] == new[:a] and old[b:] == new[b:] and old[a:b] != new[a:b]
    assert api.workbench_media(item['id'])['url'].startswith('http://127.0.0.1:')


def test_duration_factor_blocks_output_after_download(tts):
    api, target, calls, _, _ = tts
    q = quote_line(api, target, end=2.4)
    for _ in range(2):
        with pytest.raises(ValueError, match='倍率'):
            api.repair_audio_apply(q['quote_id'], q['credits'])
    assert sum(route == 'speech/jobs' for _, route, _ in calls) == 1
    assert [i['id'] for i in api.workbench_library()['items']] == [target['id']]


def test_sheet_reference_and_fingerprint(tts, tmp_path):
    api, target, calls, upload, _ = tts
    wav = tmp_path / 'voice.wav'
    subprocess.run([api._service.config['ffmpeg'], '-v', 'error', '-f', 'lavfi', '-i', 'sine=d=4', str(wav)], check=True)
    asset = api.scene_import_file('a_audio', str(wav))
    sheet = api.scene_save({'name':'参考音','revision':0,'shots':[],'assets':{'a_audio':asset['asset_id']}})
    row = api.qc_state(target['id'])['record']
    api.qc_save(target['id'], dict(row, scene_sheet_id=sheet['id']))
    q = quote_line(api, target, ref={'kind':'sheet', 'slot':'a_audio'})
    path = api._repair().folder / q['quote_id'].split('-')[0] / 'quote.json'
    record = read_json(path)
    assert record['plan']['source_sha256'] == asset['asset_id']
    record['plan']['text'] = '修改'
    save_json(path, record)
    with pytest.raises(ValueError, match='指纹'):
        api.repair_audio_apply(q['quote_id'], q['credits'])
    assert len(calls) == 1
    upload.assert_not_called()


def test_resume_uncertain_submission_with_persisted_request_id(tts, monkeypatch):
    api, target, calls, upload, pricing = tts
    q = quote_line(api, target)
    client = speech.SpeechClient({})
    original = client.request.side_effect
    ids = []
    def interrupted(method, route, *args):
        if route == 'speech/jobs':
            ids.append(args[-1])
            if len(ids) == 1:
                raise OSError('response lost')
        return original(method, route, *args)
    client.request.side_effect = interrupted
    with pytest.raises(OSError):
        api.repair_audio_apply(q['quote_id'], q['credits'])
    calls_before = len(calls)
    state = api.qc_state(target['id'])
    assert len(calls) == calls_before and state['pending_repairs'][0]['quote_id'] == q['quote_id']
    assert api.repair_audio_apply(q['quote_id'], q['credits'])['request_id'] == ids[0] == ids[1]
    upload.assert_called_once()


def test_price_increase_and_invalid_windows_never_submit(tts):
    api, target, calls, upload, pricing = tts
    for start, end in ((-1, 1), (1, 1), (2, 7), (float('nan'), 3)):
        with pytest.raises(ValueError):
            quote_line(api, target, start, end)
    with pytest.raises(ValueError, match='2–15'):
        quote_line(api, target, ref={'kind':'window', 'ref_start':0, 'ref_end':1})
    assert calls == []
    q = quote_line(api, target)
    pricing['costs']['text_to_speech'] = 5
    with pytest.raises(ValueError, match='超出报价'):
        api.repair_audio_apply(q['quote_id'], q['credits'])
    upload.assert_not_called()
