import json
import shutil
import threading
import time
import wave
from pathlib import Path

import pytest
from PIL import Image

from dialogue_tool import wan_video
from dialogue_tool.compshare import H3Client
from dialogue_tool.projects import file_digest
from dialogue_tool.scene_sheet import SceneSheets
from dialogue_tool.video_queue import VideoQueue


def draft(name='换牌桌'):
    return dict(name=name, a_name='豪哥', b_name='阿杰', setting='茶楼', shots=[
        dict(speaker='A', focus='AB', seconds=4, text=name, segment_break_after=False)],
        source_copy={'original': '原文', 'final': name}, rounds={'review': {'camera': '通过'}})


def test_import_validates_whole_file_and_accepts_single_and_array(tmp_path):
    store = SceneSheets(tmp_path)
    sheets = [draft(str(i)) for i in range(20)]
    payload = dict(schema_version=1, batch_name='换装茶楼', sheets=sheets)
    with pytest.raises(ValueError, match='第 20 张'):
        store.import_batch(dict(payload, sheets=[*sheets[:-1], dict(sheets[-1], shots=[])]))
    with pytest.raises(ValueError, match='schema_version'):
        store.import_batch(dict(payload, schema_version=2))
    assert not store.sheets()
    for raw in [json.dumps(payload), [draft()], dict(draft(), id='0'*32, revision=83)]:
        result = store.import_batch(raw)
        assert result['count'] == len(result['items'])
        for item in result['items']:
            sheet = store.load(item['id'])
            assert sheet['id'] != '0'*32 and sheet['revision'] == 1
            assert sheet['channel'] == 'wan' and sheet['limit'] == 30
            assert sheet['rounds']['review']['camera'] == '通过'
            assert set(item['missing_slots']) == {'a_image','b_image','scene_image','a_audio','b_audio'}
    assert len(store.sheets()) == 22


def test_batch_assets_revisions_and_trash(tmp_path):
    store = SceneSheets(tmp_path)
    result = store.import_batch([draft(), draft('第二条')])
    ids = [v['id'] for v in result['items']]
    image = tmp_path / '三视图.png'
    Image.new('RGB', (20,20), 'blue').save(image)
    asset_id = store.import_file('a_image', image, {})['asset_id']
    with pytest.raises(ValueError):
        store.apply_asset_batch([ids[0], '../bad'], 'a_image', asset_id)
    assert store.load(ids[0])['revision'] == 1
    # An imported review must match the bytes in the local asset library.
    reviewed = dict(draft(), assets={'a_image': asset_id},
                    asset_reviews={'a_image': {'sha256': asset_id, 'verified': True}})
    imported_key = store.import_batch(reviewed)['items'][0]['id']
    store.delete(imported_key)
    for _ in range(2):
        store.apply_asset_batch(ids, 'a_image', asset_id)
    store = SceneSheets(tmp_path)
    assert store.asset_catalog({})[0]['verified']
    for key in ids:
        sheet = store.load(key)
        assert sheet['revision'] == 2 and sheet['asset_reviews']['a_image']['sha256'] == asset_id
    copy = store.duplicate(key)
    assert copy['id'] not in ids and copy['revision'] == 1
    for k in ('assets','asset_reviews','shots','channel','rounds'):
        assert copy[k] == sheet[k]
    store.delete(key)
    assert len(store.sheets()) == 2
    assert store.at_revision(key, 1)['assets'] == {} and store.at_revision(key, 2) == sheet
    assert store.asset_catalog({})[0]['asset_id'] == asset_id
    missing = 'f'*64
    imported = store.import_batch(dict(draft(), assets={'scene_image': missing},
        asset_reviews={'scene_image': {'sha256': missing, 'verified': True}}))['items'][0]
    assert 'scene_image' in imported['missing_slots'] and not store.load(imported['id'])['asset_reviews']


def test_mixed_batch_one_approval_eight_workers_and_independent_assemblies(qc_media, tmp_path, monkeypatch):
    api, _, make = qc_media
    q = api._video_jobs()
    store = api._scene_store()
    assets = {}
    for slot, color in [('a_image','red'), ('b_image','green'), ('scene_image','blue')]:
        path = tmp_path / (slot + '.png')
        Image.new('RGB', (320,256), color).save(path)
        assets[slot] = store.import_file(slot, path, q.source.config)['asset_id']
    audio = tmp_path / 'a.wav'
    with wave.open(str(audio), 'wb') as stream:
        stream.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
        stream.writeframes(b'\x00\x10' * 48000)
    assets['a_audio'] = store.import_file('a_audio', audio, q.source.config)['asset_id']
    for sha in assets.values():
        api.scene_verify_asset(sha)
    rows = []
    for i in range(20):
        sheet = dict(draft(f'茶楼第{i}条'), channel='wan' if i == 19 else 'compshare', include_b_audio=False,
                     assets={k: v for k, v in assets.items() if k != 'scene_image'})
        if i < 2:
            sheet['shots'] = [dict(sheet['shots'][0], segment_break_after=True), *sheet['shots']]
        rows.append(sheet)
    report = api.scene_import_batch(dict(schema_version=1, batch_name='茶楼二十条', sheets=rows))
    ids = [r['id'] for r in report['items']]
    assert len(set(ids)) == 20 and all(r['missing_slots'] == ['scene_image'] for r in report['items'])
    api.scene_apply_asset_batch(ids, 'scene_image', assets['scene_image'])
    items = [dict(sheet_id=key, revision=2) for key in ids]
    def balance(client, method, path, *args, **kwargs):
        assert (method, path) == ('GET', 'query/point_usage_summary')
        return {'available_points': 100}
    monkeypatch.setattr(H3Client, 'request', balance)
    monkeypatch.setattr(wan_video, 'request', lambda *a, **kw: pytest.fail('unexpected network request'))
    bad = api.scene_enqueue_batch([items[0], dict(items[1], revision=1)], {}, 'batch-key')
    assert bad['failed'] and not bad['job_ids'] and not q.rows()
    result = api.scene_enqueue_batch(items, {}, 'batch-key')
    assert not result['failed'] and len(set(result['batch_ids'])) == 20 and len(result['job_ids']) == 22
    assert VideoQueue(q.source).create_scene_batch(store, items, {}, 'batch-key') == result
    with pytest.raises(ValueError, match='请求编号'):
        api.scene_enqueue_batch(items[:-1], {}, 'batch-key')

    def wait_workers():
        deadline = time.monotonic() + 90
        while q.active and time.monotonic() < deadline:
            time.sleep(.05)
        assert not q.active

    wait_workers()
    jobs = q.rows()
    assert {r['creation_id'] for r in jobs} == {result['creation_id']}
    assert all(r['phase'] == 'awaiting_approval' and not r['submit_id'] for r in jobs), [
        (r['phase'], r.get('error')) for r in jobs]
    cards = [dict(job_id=r['id'], card_id=r['card']['id'], ceiling=r['card']['ceiling']) for r in jobs]
    for invalid in [cards[:-1], [dict(cards[0], ceiling=0), *cards[1:]], cards]:
        with pytest.raises(ValueError):
            api.workbench_video_approve_batch(invalid, result['creation_id'])
    assert all(not r['submit_id'] for r in q.rows())
    for job in q.service.projects.list():
        card = job['generation']['pending_approval']
        if card['provider'] != 'wan':
            card['available_credits'] = 10000
            q.service.projects.save(job)

    # Only the provider boundary is simulated. Use real queue lanes, ledger, and FFmpeg assembly.
    clip = make('模拟平台片段', seconds=.5)
    first_wave = threading.Barrier(8)
    submitted = []
    guard = threading.Lock()
    def submit(jid, card_id, ceiling):
        job = q.service.projects.get(jid)
        card = job['generation'].pop('pending_approval')
        assert (card['id'], card['ceiling']) == (card_id, ceiling)
        job['generation']['tasks'] = {jid: dict(submit_id=jid, task_id='task-' + jid, status='running')}
        q.service.projects.save(job)
        with guard:
            submitted.append(jid)
            wait = len(submitted) <= 8
        if wait:
            first_wave.wait(timeout=30)

    def follow(jid, action):
        job = q.service.projects.get(jid)
        task = job['generation']['tasks'][jid]
        assert task['task_id'] == 'task-' + jid
        if action == 'refresh_results':
            task['status'] = 'completed'
        else:
            assert action == 'download_results'
            dest = Path(job['directory']) / '测试分段.mp4'
            shutil.copyfile(clip, dest)
            task.update(status='downloaded', output=str(dest), sha256=file_digest(dest))
        q.service.projects.save(job)
    monkeypatch.setattr(q.api, 'approve_submission', submit)
    monkeypatch.setattr(q.api, 'execute', follow)
    monkeypatch.setattr(wan_video, 'api_key', lambda cfg: 'test')
    monkeypatch.setattr(wan_video, 'submit', lambda service, job, *c: submit(job['id'], *c))
    monkeypatch.setattr(wan_video, 'query', lambda service, job: follow(job['id'], 'refresh_results'))
    monkeypatch.setattr(wan_video, 'download', lambda service, job: follow(job['id'], 'download_results'))
    assert all(r['ok'] for r in api.workbench_video_approve_batch(cards, result['creation_id']))
    wait_workers()
    assert sorted(submitted) == sorted(result['job_ids'])
    assert all(r['complete_ready'] and r['phase'] == 'downloaded' for r in q.rows())
    for key, batch in zip(ids[:2], result['batch_ids'][:2]):
        plan = q.service.projects.get('assembly-' + batch)['generation']['dialogue_plans'][key]
        members = sorted((r for r in jobs if r['scene_sheet_id'] == key), key=lambda r: r['part'])
        assert plan['assembly']['order'] == [r['id'] for r in members]
        assert Path(plan['assembly']['output']).is_file()
    api.scene_delete(ids[0])
    assert api.scene_enqueue_batch(items, {}, 'batch-key') == result
    with pytest.raises(ValueError):
        api.workbench_video_approve_batch(cards, result['creation_id'])
