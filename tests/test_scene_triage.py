import shutil
import time
from pathlib import Path

import pytest
from PIL import Image

from dialogue_tool import aliyun_asr, providers
from dialogue_tool.scene_qc import line_row
from dialogue_tool.scene_triage import dialogue_score


def finish(api, plan):
    ids = [i['id'] for i in plan['items']]
    api.qc_batch_triage_start(ids, plan['run_asr'], plan['run_visual'], plan['run_id'])
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        state = api.qc_batch_triage_status(plan['run_id'])
        if state['status'] != 'running':
            assert state['status'] == 'complete'
            return state
        time.sleep(.03)
    pytest.fail('预审超时')


def test_confirmed_triage_shared_sha_and_manual_approval(qc_media, monkeypatch, tmp_path):
    api, first, _ = qc_media
    twin = tmp_path / '相同原片.mp4'
    shutil.copy(first['path'], twin)
    second = api._qc().external(twin)
    sheet = api.scene_save({'name':'茶楼','a_name':'豪哥','b_name':'阿杰','revision':0,
        'shots':[dict(speaker='A',focus='A',seconds=2,text='现在就出发'),
                 dict(speaker='B',focus='B',seconds=3,text='马上就回来')]})
    for target in (first,second):
        rec = api.qc_state(target['id'])['record']
        rec['scene_sheet_id'] = sheet['id']
        if target == second:
            rec.update(status='approved', lines=[dict(line_row(0,2,'豪哥','现在就出发'),status='pass')],
                       voice_conclusion='pass')
        api.qc_save(target['id'], rec)
    asr, visual = [], []
    monkeypatch.setattr(aliyun_asr, 'request_transcription', lambda cfg, wav:
                        asr.append(len(wav)) or {'text':'现在就出发马上就回家'})
    monkeypatch.setattr(aliyun_asr,'credentials',lambda cfg: ('mock','https://mock.invalid'))
    monkeypatch.setattr(api._agent, 'connection_state', lambda: {'connected': True})
    monkeypatch.setattr(api, '_qc_seams', lambda target, items: [2])
    def inspect(codex, images, output, prompt, schema, **options):
        visual.append(prompt)
        assert len(images) == 1 and options['contact_sheet']
        with Image.open(images[0]) as im:
            assert im.format == 'JPEG'
        assert 'diff' in prompt and 'accuracy' in prompt
        return dict(triage_level='ai_pass', reason='画面无明显异常', repairs=[], review_seconds=[])
    monkeypatch.setattr(providers,'request_images',inspect)
    api._service.config['codex'] = 'mock'
    ids = [first['id'],second['id']]
    plan = api.qc_batch_triage_preview(ids)
    assert plan['uncached_count'] == plan['call_count'] == 1
    with pytest.raises(ValueError, match='确认'):
        api.qc_batch_triage_start(ids)
    with pytest.raises(ValueError, match='范围'):
        api.qc_batch_triage_start(ids[::-1],True,True,plan['run_id'])
    assert not asr and not visual
    before = api.qc_state(second['id'])['record']
    state = finish(api, plan)
    assert state['done'] == 2 and not any('error' in r for r in state['results'])
    assert len(asr) == 1 and len(visual) == 2
    rec = api.qc_state(first['id'])['record']
    triage = rec['ai_triage']
    assert triage['visual_model'] == 'gpt-6.3-astra'
    assert triage['triage_level'] == 'ai_suggest_repair' and triage['character_accuracy'] == .9
    assert triage['frame_seconds'] == [1,1.5,2,2.5,3.5] and Path(triage['contact_sheet']).is_file()
    assert rec['lines'][1]['status'] == 'repair_audio' and rec['lines'][1]['source'] == 'ai_triage'
    after = api.qc_state(second['id'])['record']
    assert (after['status'],after['voice_conclusion'],after['lines']) == ('approved','pass',before['lines'])
    assert api._library_item(first['id'])['ai_triage'] == 'ai_suggest_repair'
    assert api.qc_batch_triage_start(ids,True,True,plan['run_id'])['done'] == 2
    monkeypatch.setattr(api._agent,'connection_state',lambda:{'connected':False})
    plan = api.qc_batch_triage_preview(ids)
    assert plan['uncached_count'] == 0
    assert finish(api, plan)['done'] == 2 and len(asr) == 1 and len(visual) == 2
    assert api.qc_state(first['id'])['record']['ai_triage']['visual_checked'] is False


def test_lost_cache_cannot_expand_consent_and_visual_only_can_finish(qc_media, monkeypatch):
    api, target, _ = qc_media
    qc = api._qc()
    identity = aliyun_asr.cache_identity(qc.config, target['sha256'], 0, target['duration'])
    from dialogue_tool.workbench import save_json
    path = qc.root / 'legacy' / 'asr-results' / aliyun_asr.cache_filename(identity)
    save_json(path, {**identity, 'text':'旧缓存'})
    monkeypatch.setattr(aliyun_asr,'request_transcription',lambda *a: pytest.fail('超范围 ASR'))
    plan = api.qc_batch_triage_preview([target['id']])
    assert plan['uncached_count'] == 0
    path.unlink()
    assert '缓存' in finish(api, plan)['results'][0]['error']
    plan = api.qc_batch_triage_preview([target['id']],False,False)
    assert finish(api, plan)['results'][0]['triage_level'] == 'ai_needs_human'


def test_latest_leaf_and_trashed_intermediate(qc_media):
    api, root, make = qc_media
    qc = api._qc()
    child = qc.derivative(root,make('repair'),'repair','r','修音')
    older = qc.derivative(root,make('old'),'repair','other','另一分支')
    leaf = qc.derivative(child,make('leaf',size='192x128'),'upscale','u','高清')
    api.workbench_media_batch([child['id']], 'trash')
    rows = {r['id']:r for r in api.workbench_library()['items']}
    assert rows[root['id']]['has_children'] and rows[child['id']]['has_children']
    assert not rows[older['id']]['is_latest_version'] and rows[leaf['id']]['is_latest_version']
    assert dialogue_score([line_row(0,1,text='好，啊！')], '好啊') == (1,[])


def test_library_reads_qc_summary_for_legacy_item_without_sha(qc_media):
    from dialogue_tool.workbench import read_json, save_json
    api, target, _ = qc_media
    qc = api._qc()
    ledger = qc.record(target)
    api.qc_save(target['id'], dict(ledger, status='approved'))
    manifest, = (qc.folder / 'media').glob('*.json')
    legacy = read_json(manifest)
    legacy.pop('sha256')
    save_json(manifest, legacy)
    assert api._library_item(target['id'])['qc_status'] == 'approved'
    assert 'sha256' not in read_json(manifest)
