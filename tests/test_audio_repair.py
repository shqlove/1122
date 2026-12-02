import math
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from dialogue_tool import audio_repair, speech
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


def stream(ffmpeg, path, args):
    return subprocess.check_output([ffmpeg, '-v', 'error', '-i', path, *args, '-'])


def check_streams(ffmpeg, source, output, start, end):
    vid = ['-map', '0:v', '-c:v', 'copy', '-f', 'hash']
    pcm = ['-map', '0:a', '-c:a', 'pcm_s16le', '-f', 's16le']
    assert stream(ffmpeg, output, vid) == stream(ffmpeg, source, vid)
    old, new = (stream(ffmpeg, path, pcm) for path in (source, output))
    a, b = (round(t * 48000) * 2 for t in (start, end))
    assert len(old) == len(new) and old[:a] == new[:a] and old[b:] == new[b:]
    assert old[a:b] != new[a:b]
    return old[a:b], new[a:b]


def make_tone(ffmpeg, path, seconds, filters):
    subprocess.run([ffmpeg, '-v', 'error', '-f', 'lavfi', '-i', f'sine=f=770:r=48000:d={seconds}',
                    '-af', filters, str(path)], check=True)


def mean_db(pcm):
    samples = memoryview(pcm).cast('h')
    power = sum(s * s for s in samples) / len(samples) / 32768**2
    return 10 * math.log10(power) if power else -math.inf


@pytest.mark.parametrize(('log', 'bounds'), [
    ('', (0, 3)),
    ('silence_start: 0\nsilence_end: 3', (0, 3)),
    ('silence_start: 0', (0, 3)),
    ('silence_start: 1\nsilence_end: 2', (0, 3)),
    ('silence_start: 0.01\nsilence_end: 0.55\nsilence_start: 1\nsilence_end: 2\nsilence_start: 2.5',
     (.525, 2.525)),
])
def test_speech_bounds_only_trim_edge_silence(log, bounds):
    assert audio_repair._speech_bounds(log, 3) == pytest.approx(bounds)


def test_resume_padded_tts_into_short_window(tts):
    api, target, calls, upload, _ = tts
    ffmpeg = api._service.config['ffmpeg']
    start, end = 2, 3.75
    q = quote_line(api, target, start, end)
    folder = api._repair().folder / q['quote_id'].split('-')[0]
    record = read_json(folder / 'quote.json')
    save_json(folder / 'quote.json', dict(record, request_id='already-paid', task_id='remote'))
    raw = folder / 'original.wav'
    make_tone(ffmpeg, raw, 2.1, 'adelay=550,apad=pad_dur=0.50')
    raw_sha = file_digest(raw)
    calls.clear()
    item = api.repair_audio_apply(q['quote_id'], q['credits'])
    assert not calls and file_digest(raw) == raw_sha
    upload.assert_not_called()
    _, voice = check_streams(ffmpeg, target['path'], item['path'], start, end)
    # The original track's 30 ms crossfade is over. Only the TTS can be heard here.
    bytes_per_ms = 48 * 2
    assert mean_db(voice[40 * bytes_per_ms:80 * bytes_per_ms]) > -30


def test_padded_tts_still_too_long(qc_media, tmp_path):
    api, target, _ = qc_media
    cfg = api._service.config
    raw = tmp_path / 'padded.wav'
    make_tone(cfg['ffmpeg'], raw, 3, 'adelay=550,apad=pad_dur=0.50')
    with pytest.raises(ValueError, match='倍率 .* 超出'):
        audio_repair.replace_audio(cfg, target, raw, 2, 3.75, tmp_path / 'output.mp4')


def test_louder_tts_matches_target_window(qc_media, tmp_path):
    api, target, _ = qc_media
    cfg = api._service.config
    raw, output = tmp_path / 'louder.wav', tmp_path / 'output.mp4'
    # H3 supplies AAC and its video can outlast the audio by a fraction of a frame.
    source = tmp_path / 'h3.mp4'
    subprocess.run([cfg['ffmpeg'], '-v', 'error', '-i', target['path'], '-c:v', 'copy',
                    '-af', 'atrim=end=5.82', '-c:a', 'aac', '-b:a', '192k', str(source)], check=True)
    make_tone(cfg['ffmpeg'], raw, 1.75, 'volume=6dB')
    audio_repair.replace_audio(cfg, dict(target, path=str(source)), raw, 2, 3.75, output)
    old, new = check_streams(cfg['ffmpeg'], source, output, 2, 3.75)
    before = stream(cfg['ffmpeg'], raw, ['-f', 's16le'])
    assert mean_db(before) - mean_db(old) == pytest.approx(6, abs=.1)
    assert mean_db(new) == pytest.approx(mean_db(old), abs=.3)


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
    legacy = read_json(api._repair().folder / q['quote_id'].split('-')[0] / 'quote.json')['plan']
    assert 'model' not in legacy and 'speed' not in legacy
    assert q['quote_id'].endswith(audio_repair.fingerprint(legacy))
    assert 'model' not in body and body['speed'] == 1 and body['auto_emotion'] is False
    assert body['emotion_description'] == '平静'
    check_streams(api._service.config['ffmpeg'], target['path'], item['path'], 2, 3)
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


def test_batch_quote_resume_third_line_and_mux_one_master(tts):
    from dialogue_tool.scene_qc import line_row
    api, parent, calls, upload, _ = tts
    items = [dict(start=start,end=start+1,text=text,ref_source=dict(kind='window',ref_start=0,ref_end=2))
             for start,text in [(0,'第一句'),(2,'第二句'),(4,'第三句')]]
    ledger = api.qc_state(parent['id'])['record']
    lines = [line_row(i['start'],i['end'],text=i['text']) for i in items]
    lines.append(line_row(5,6,text='原声'))
    api.qc_save(parent['id'],dict(ledger,lines=lines))
    with pytest.raises(ValueError,match='重叠'):
        api.repair_audio_batch_quote(parent['id'],[items[0],items[0]])
    q = api.repair_audio_batch_quote(parent['id'],items)
    key = q['batch_quote_id']
    assert q['total_credits'] == .9 and len(calls) == 1 and calls[0][:2] == ('GET','pricing')
    assert all(r['model']=='indextts2' and r['speed']==1.2 for r in q['items'])
    folder = api._qc().folder/'batch-quotes'/key.split('-')[0]
    path = folder/'quote.json'
    approved = read_json(path)
    tampered = read_json(path)
    tampered['plan']['items'][0]['text'] = '篡改'
    save_json(path,tampered)
    with pytest.raises(ValueError,match='指纹'):
        api.repair_audio_batch_apply(key,.9)
    save_json(path,approved)
    with pytest.raises(ValueError,match='精确'):
        api.repair_audio_batch_apply(key,.91)
    upload.assert_not_called()
    posted, polls = [], []
    client = speech.SpeechClient({})
    initial = client.request.side_effect
    def provider(method,route,*args):
        if route == 'speech/jobs':
            assert method == 'POST' and args[0]['speed'] == 1.2
            posted.append(args[-1])
            return {'task_id':str(len(posted))}
        if route.startswith('speech/jobs/'):
            task = route.rsplit('/',1)[-1]
            polls.append(task)
            if polls == ['1','2','3']:
                raise OSError('模拟第三句断网')
            return {'task':{'status':'succeeded','task_id':task,'output_url':'mock'}}
        return initial(method,route,*args)
    client.request.side_effect = provider
    with pytest.raises(OSError,match='第三句'):
        api.repair_audio_batch_apply(key,.9)
    assert api.qc_state(parent['id'])['pending_batches'][0]['done'] == 2
    assert read_json(folder/'2'/'task.json')['task_id'] == '3'
    assert len(api.workbench_library()['items']) == 1
    item = api.repair_audio_batch_apply(key,.9)
    assert api.repair_audio_batch_apply(key,.9)['id'] == item['id']
    assert len(posted) == len(set(posted)) == 3 and polls == ['1','2','3','3']
    assert len(api.workbench_library()['items']) == 2 and api.qc_state(parent['id'])['pending_batches'] == []
    child_lines = api.qc_state(item['id'])['record']['lines']
    assert all('待复听' in r['reason'] for r in child_lines[:3]) and child_lines[3] == lines[3]
    assert api.qc_state(parent['id'])['record']['lines'] == lines
    ffmpeg = api._service.config['ffmpeg']
    video = ['-map','0:v','-c:v','copy','-f','hash']
    assert stream(ffmpeg,item['path'],video) == stream(ffmpeg,parent['path'],video) == stream(ffmpeg,item['preview_path'],video)
    from dialogue_tool.media import probe
    for field,codec in [('path','alac'),('preview_path','aac')]:
        info = probe(Path(item[field]), api._service.config['ffprobe'])
        assert next(s for s in info['streams'] if s['codec_type']=='audio')['codec_name'] == codec
    pcm = ['-map','0:a','-c:a','pcm_s16le','-f','s16le']
    old,new = [stream(ffmpeg,p,pcm) for p in (parent['path'],item['path'])]
    assert len(old) == len(new)
    for second in range(6):
        section = slice(second*96000,(second+1)*96000)
        assert (old[section] == new[section]) == bool(second%2)


def test_batch_uncertain_submission_never_creates_a_second_job(tts):
    api, target, _, upload, _ = tts
    item = dict(start=2, end=3, text='快坐下', ref_source=dict(kind='window', ref_start=0, ref_end=2))
    quote = api.repair_audio_batch_quote(target['id'], [item])
    key, total = quote['batch_quote_id'], quote['total_credits']
    client = speech.SpeechClient({})
    original = client.request.side_effect
    sent = []

    def lost_receipt(method, route, *args):
        if route == 'speech/jobs':
            sent.append(args[-1])
            raise OSError('模拟提交回执丢失')
        return original(method, route, *args)

    client.request.side_effect = lost_receipt
    with pytest.raises(OSError, match='提交回执'):
        api.repair_audio_batch_apply(key, total)
    request_id, = sent
    with pytest.raises(ValueError, match=request_id):
        api.repair_audio_batch_apply(key, total)
    assert sent == [request_id]
    upload.assert_called_once()
    assert api.qc_state(target['id'])['pending_batches'][0]['batch_quote_id'] == key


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

def test_native_speed_and_model_bound_to_quote(tts):
    api, target, calls, _, _ = tts
    ref = {'kind': 'window', 'ref_start': 0, 'ref_end': 2}
    for model, speed in [('unknown', None), (None, True), (None, .49), (None, 2.01),
                         (None, math.nan), (None, math.inf), (None, '1.2')]:
        with pytest.raises(ValueError):
            api.repair_audio_quote(target['id'], 2, 3, '快坐下', ref, '', model, speed)
    assert not calls
    q = api.repair_audio_quote(target['id'], 2, 3, '快坐下', ref, '', 'indextts2', 1.2)
    plan = read_json(api._repair().folder / q['quote_id'].split('-')[0] / 'quote.json')['plan']
    assert (plan['model'], plan['speed']) == ('indextts2', 1.2)
    assert q['quote_id'].endswith(audio_repair.fingerprint(plan))
    api.repair_audio_apply(q['quote_id'], q['credits'])
    body, = [args[0] for _, route, args in calls if route == 'speech/jobs']
    assert body['model'] == 'indextts2' and body['speed'] == 1.2 and body['auto_emotion'] is False
