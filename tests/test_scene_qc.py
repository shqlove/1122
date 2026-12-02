from pathlib import Path
from unittest.mock import Mock
from urllib.request import urlopen

import pytest

from dialogue_tool import aliyun_asr
from dialogue_tool.projects import file_digest
from dialogue_tool.scene_qc import line_row
from dialogue_tool.workbench import read_json, save_json


def test_three_voice_swaps_persist_and_asr_is_explicit(qc_media, monkeypatch):
    api, target, _ = qc_media
    key = target['id']
    asr = Mock(return_value={'text': '先坐下听我说再决定', 'sha256': target['sha256'],
                             'timestamp_type': 'clip_bounds_only', 'cached': True})
    monkeypatch.setattr(aliyun_asr, 'transcribe', asr)
    saved = api.qc_state(key)['record']
    lines = [dict(line_row(a, b, '配角', text), actual_speaker='配角', heard_voice='豪哥',
                  status='repair_audio', reason='配角开口，却听到豪哥低音')
             for a, b, text in [(0, 1.5, '先坐下'), (2, 3, '听他说'), (4, 5.5, '再作决定')]]
    saved.update(lines=lines, voice_conclusion='needs_work', lips_conclusion='pass',
                 splice_conclusion='pass', lines_conclusion='pending', status='needs_work')
    new = api.qc_save(key, saved)
    assert new['lines'] == lines and api.qc_state(key)['record'] == new
    with pytest.raises(ValueError, match='重新载入'):
        api.qc_save(key, saved)
    api.workbench_library()
    asr.assert_not_called()
    reviewed = api.qc_transcribe(key)
    asr.assert_called_once_with(api._service.config, target['path'], api._service.projects.root / 'asr-results',
                                alternate_caches=())
    assert reviewed['lines'] == lines and reviewed['asr']['cached']
    assert [(d['expected'], d['actual']) for d in reviewed['diff'] if d['op'] != 'equal'] == [('他', '我'), ('作', '')]
    assert api.qc_state(key)['record'] == reviewed and asr.call_count == 1
    reviewed['lines'][1]['expected_text'] = '听我说'
    assert not any(d['op'] == 'replace' for d in api.qc_save(key, reviewed)['diff'])


def test_external_skeleton_segment_offsets_and_frame_urls(qc_media):
    api, target, _ = qc_media
    sheet = api.scene_save({'name': '两段', 'revision': 0, 'a_name': '豪哥', 'b_name': '阿文',
                            'shots': [{'speaker': 'A', 'focus': 'A', 'text': '说吧', 'seconds': 1, 'segment_break_after': True},
                                      {'speaker': 'B', 'focus': 'B', 'text': '来了', 'seconds': 2}]})
    rows = api.qc_initialize_lines(target['id'], sheet['id'])
    assert [(r['expected_speaker'], r['expected_text'], r['start'], r['end']) for r in rows] == [
        ('豪哥', '说吧', 0, 1), ('阿文', '来了', 4, 6)]
    part = dict(target, scene_sheet_id=sheet['id'], sheet_revision=sheet['revision'], segment={'index': 2})
    sheet['shots'][1]['text'] = '下一轮台词'
    api.scene_save(sheet)
    assert api._qc().skeleton(part, sheet['id'])[0]['expected_text'] == '来了'
    assert api._qc().skeleton(part, sheet['id'])[0]['start'] == 0
    with pytest.raises(ValueError, match='版本已变化'):
        api._qc().skeleton(dict(part, sheet_revision=10), sheet['id'])
    result = api.qc_extract_frames(target['id'], [0, .5, 1, 5.999])
    assert [f['seconds'] for f in result] == [0, .5, 1, 5.999]
    for frame in result:
        with urlopen(frame['url']) as response:
            assert response.headers['Content-Type'] == 'image/jpeg'
            assert response.read().startswith(b'\xff\xd8')
    with pytest.raises(ValueError):
        api.qc_extract_frames(target['id'], [-1])


@pytest.mark.parametrize('kwargs,error', [({'seconds': 6.6}, '时长'), ({'audio': False}, '音轨'),
                                         ({'size': '64x64'}, '宽高')])
def test_upscale_rejects_invalid_media(qc_media, kwargs, error):
    api, target, make = qc_media
    with pytest.raises(ValueError, match=error):
        api.register_upscaled_video(target['id'], str(make('bad', **kwargs)))
    assert not list((api._service.projects.root / 'scene-derivatives').rglob('*.mp4'))
    assert [i['id'] for i in api.workbench_library()['items']] == [target['id']]


@pytest.mark.parametrize('kind', ['upscale', 'external'])
def test_verified_version_reaches_post_archive(qc_media, monkeypatch, kind):
    api, target, make = qc_media
    item = target
    if kind == 'upscale':
        item = api.register_upscaled_video(target['id'], str(make('wink', size='192x128')))
        assert (item['parent_id'], item['parent_sha256'], item['source_tool']) == (target['id'], target['sha256'], 'wink_manual')
        assert (item['source_resolution'], item['resolution']) == ('96×64', '192×128')
    assert file_digest(Path(target['path'])) == target['sha256']
    monkeypatch.setattr('dialogue_tool.workbench.subprocess.Popen', Mock())
    run = api.workbench_start_post([item['id']], False)
    request = read_json(api._post_run_root() / run['id'] / 'request.json')['items'][0]
    path = Path(request['source'])
    assert path.parts[-3] == '工作台原片'
    assert path.parent.name.startswith(item['project_name'] + '_')
    assert path.name == f"第00组_外部原片_{item['project_name']}_{kind}_{item['sha256'][:12]}.mp4"
    assert file_digest(path) == request['source_sha256'] == item['sha256']
    assert request['item_id'] == item['id'] and path != Path(item['path'])


def test_changed_external_file_is_not_a_previous_review(qc_media):
    api, target, _ = qc_media
    Path(target['path']).write_bytes(b'changed content')
    with pytest.raises(ValueError, match='变化'):
        api.qc_state(target['id'])
    with pytest.raises(ValueError, match='变化'):
        api.workbench_start_post([target['id']])


def test_long_asr_uses_real_clip_bounds_only(qc_media, monkeypatch):
    api, target, _ = qc_media
    def transcribe(config, path, cache, start, end, **kwargs):
        return {'sha256': target['sha256'], 'text': str(start), 'start': start, 'end': end, 'cached': True}
    monkeypatch.setattr(aliyun_asr, 'transcribe', transcribe)
    result = api._qc().transcribe(dict(target, duration=361.5))['asr']
    assert [(p['start'], p['end']) for p in result['parts']] == [(0, 180), (180, 360), (360, 361.5)]
    assert result['text'] == '0180360' and result['timestamp_type'] == 'clip_bounds_only'


def test_cloud_status_is_local_and_contains_no_secrets(monkeypatch):
    from dialogue_tool.upscale import PROVIDERS
    for name in ('ALIBABA_CLOUD_ACCESS_KEY_ID', 'ALIBABA_CLOUD_ACCESS_KEY_SECRET', 'FAL_KEY'):
        monkeypatch.delenv(name, raising=False)
    for provider in PROVIDERS.values():
        state = provider.status({})
        assert not state['configured'] and not state['available'] and 'Wink' in state['note']
    monkeypatch.setenv('FAL_KEY', 'test-private')
    state = PROVIDERS['fal_vsr'].status({})
    assert state['configured'] and not state['available'] and 'test-private' not in str(state)


def test_missing_audio_original_can_be_reviewed_but_not_quoted_or_sent(qc_media, monkeypatch):
    api, _, make = qc_media
    silent = api._qc().external(make('no-audio', audio=False))
    assert not api.qc_state(silent['id'])['target']['has_audio']
    monkeypatch.setattr('dialogue_tool.speech.SpeechClient', Mock(side_effect=AssertionError('unexpected pricing')))
    with pytest.raises(ValueError, match='音轨'):
        api.repair_audio_quote(silent['id'], 0, 1, '听我说', {'kind':'window','ref_start':0,'ref_end':2})
    with pytest.raises(ValueError, match='音轨'):
        api.workbench_start_post([silent['id']])


def test_derived_ledgers_inherit_review_windows_independently(qc_media):
    api, parent, make = qc_media
    sheet = api.scene_save({'name': '换牌桌', 'revision': 0, 'shots': []})
    saved = api.qc_state(parent['id'])['record']
    lines = [dict(line_row(i, i + 1, '阿文', text), status='pass', reason='已核对')
             for i, text in enumerate(('第一句', '第二句', '第三句'))]
    saved = api.qc_save(parent['id'], dict(saved, scene_sheet_id=sheet['id'], lines=lines, status='approved'))
    qc = api._qc()
    repair = qc.derivative(parent, make('repair'), 'repair', 'r1', '局部修音', start=1, end=2)
    child = api.qc_state(repair['id'])['record']
    assert (child['target_id'], child['status'], child['revision'], child['scene_sheet_id']) == (
        repair['id'], 'pending', 0, sheet['id'])
    assert child['lines'] == [lines[0], dict(lines[1], status='attention', reason='已核对；已修音，待复听确认'), lines[2]]
    upscale = api.register_upscaled_video(repair['id'], str(make('wink', size='192x128')))
    inherited = api.qc_state(upscale['id'])['record']
    assert inherited['lines'] == child['lines'] and inherited['scene_sheet_id'] == sheet['id']
    api.qc_save(upscale['id'], inherited)
    child['lines'][1]['reason'] = '复听通过'
    api.qc_save(repair['id'], dict(child, status='approved'))
    assert api.qc_state(parent['id'])['record'] == saved
    assert api._library_item(repair['id'])['qc_status'] == 'approved'
    assert api.qc_state(upscale['id'])['record']['lines'] == inherited['lines']


def test_shorter_wink_ledger_clamps_and_discards_tail_before_save(qc_media):
    api, parent, make = qc_media
    record = api.qc_state(parent['id'])['record']
    lines = [line_row(4, 5.8), line_row(5.8, 6)]
    api.qc_save(parent['id'], dict(record, lines=lines))
    version = api.register_upscaled_video(parent['id'], str(make('shorter', size='192x128', seconds=5.6)))
    state = api.qc_state(version['id'])
    saved = api.qc_save(version['id'], state['record'])
    row, = saved['lines']
    assert row['id'] == lines[0]['id'] and row['end'] == state['target']['duration']
    assert api.qc_state(parent['id'])['record']['lines'] == lines


def test_wink_reveal_generates_and_reuses_aac(qc_media, monkeypatch):
    import subprocess
    from dialogue_tool import audio_repair
    from dialogue_tool.media import probe
    api, parent, make = qc_media
    path = make('repaired')
    repair = api._qc().derivative(parent, path, 'repair', 'r2', '局部修音', start=0, end=1)
    preview = path.with_name('repaired_preview.mp4')
    opened = []
    popen = subprocess.Popen

    def open_or_run(args, *rest, **kwargs):
        if args[0] in ('explorer.exe', 'open', 'xdg-open'):
            opened.append(args)
            return
        return popen(args, *rest, **kwargs)

    monkeypatch.setattr(subprocess, 'Popen', open_or_run)
    assert not preview.exists()
    assert api.workbench_reveal(repair['id'], True)
    info = probe(preview, api._service.config['ffprobe'])
    assert next(s for s in info['streams'] if s['codec_type'] == 'audio')['codec_name'] == 'aac'
    monkeypatch.setattr(audio_repair, 'ffmpeg', lambda *a: pytest.fail('preview already exists'))
    api.workbench_reveal(repair['id'], True)
    api.workbench_reveal(repair['id'])
    assert len(opened) == 3
    if opened[0][0] != 'xdg-open':
        assert [Path(cmd[-1]) for cmd in opened] == [preview, preview, path]

def test_archive_preserves_revisions_media_and_qc(qc_media, monkeypatch):
    api, _, make = qc_media
    store = api._scene_store()
    first = api.scene_save({'name': '茶楼', 'revision': 0, 'shots': [], 'timing': {'legacy_note': '保留'}})
    key = first['id']
    current = api.scene_save(dict(first, name='茶楼第二版'))
    path = make('generated')
    raw = dict(id='scene-job', kind='generation', project_id='scene-' + key, group_id='scene',
               project_name=current['name'], status='downloaded', available=True, path=str(path),
               sha256=file_digest(path), scene_sheet_id=key, sheet_revision=2, duration=6)
    monkeypatch.setattr('dialogue_tool.video_queue.VideoQueue.library_items', lambda self: [raw.copy()])
    record = api.qc_state(raw['id'])['record']
    record = api.qc_save(raw['id'], dict(record, status='approved'))
    parent = api.qc_state(raw['id'])['target']
    repair = api._qc().derivative(parent, make('repair'), 'repair', 'r1', '修音')
    upscale = api.register_upscaled_video(repair['id'], str(make('upscale', size='192x128')))
    output = make('final')
    save_json(api._post_root() / 'batches/final/manifest.json', {
        'id': 'final', 'batch': '茶楼', 'jobs': [{'id': 'one', 'source': upscale['path'],
        'workbench': {'item_id': upscale['id']}, 'output': str(output), 'status': 'complete'}]})
    sheet_file = store._path(key)
    for archived in (True, False):
        assert api.scene_archive(key, archived)['archived'] is archived
        assert sheet_file.is_file() and not (store.folder / 'trash').exists()
        assert store.at_revision(key, 1)['name'] == '茶楼'
        assert store.at_revision(key, 2)['name'] == current['name']
        assert store.at_revision(key, 2)['timing'] == first['timing']
        lib = api.workbench_library()
        assert lib['scene_projects'] == [{'id': 'scene-' + key, 'name': current['name'],
                                          'batch_name': '', 'archived': archived}]
        for item_id in [raw['id'], repair['id'], upscale['id'], 'post:final:one']:
            row = next(i for i in lib['items'] if i['id'] == item_id)
            assert row['available'] and row['qc_scene_sheet_id'] == key
            with urlopen(api.workbench_media(item_id)['url']) as stream:
                assert b'ftyp' in stream.read(32)
        assert api.qc_state(raw['id'])['record'] == record
    api.scene_archive(key)
    assert api.scene_save(current)['archived']  # A stale editor cannot silently restore a sheet.
