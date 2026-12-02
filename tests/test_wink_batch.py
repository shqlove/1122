import re
import shutil
import stat
from pathlib import Path
from unittest.mock import Mock

import pytest

from dialogue_tool.media import probe
from dialogue_tool.projects import file_digest
from dialogue_tool.workbench import read_json


def test_twenty_wink_exports_and_isolated_imports(qc_media, monkeypatch, tmp_path):
    api, parent, make = qc_media
    qc = api._qc()
    package = tmp_path / '导出'
    outputs = tmp_path / 'Wink 输出'
    package.mkdir()
    outputs.mkdir()
    choose = Mock(return_value=package)
    opened = Mock()
    monkeypatch.setattr(api, '_choose_wink_dir', choose)
    monkeypatch.setattr(api, '_open_wink_dir', opened)
    api._window = Mock()
    api._window.create_confirmation_dialog.return_value = False
    original = Path(parent['path'])
    targets = []
    for i in range(19):
        path = tmp_path / f'第{i + 1}场 换牌桌.mp4'
        shutil.copyfile(original, path)
        targets.append(qc.external(path))
    master = tmp_path / '修音无损.mp4'
    shutil.copyfile(original, master)
    repair = qc.derivative(dict(parent, project_name='茶楼:修音'), master, 'repair', 'repair-test', '修音')
    targets.append(repair)
    ids = [t['id'] for t in targets]
    assert api.qc_batch_export_for_upscale(ids) is None
    choose.assert_not_called()
    api._window.create_confirmation_dialog.return_value = True
    assert api.qc_batch_export_for_upscale(ids)['count'] == 20
    opened.assert_called_once_with(package)
    manifest = read_json(package / 'upscale-export-manifest.json')
    archived, = (qc.folder / 'upscale-exports').glob('*/upscale-export-manifest.json')
    assert read_json(archived) == manifest
    assert not archived.stat().st_mode & stat.S_IWRITE
    assert not (package / archived.name).stat().st_mode & stat.S_IWRITE
    rows = manifest['items']
    assert len({r['token'] for r in rows}) == 20
    for row, target in zip(rows, targets, strict=True):
        assert re.fullmatch(r'[0-9a-f]{8}', row['token'])
        assert row['export_filename'].startswith(row['token'] + '__')
        assert (row['target_id'], row['parent_sha256']) == (target['id'], target['sha256'])
        assert (row['width'], row['height'], row['duration']) == (96, 64, 6)
    compatible = package / rows[-1]['export_filename']
    assert '茶楼_修音' in compatible.name
    assert file_digest(master.with_stem(master.stem + '_preview')) == file_digest(compatible)
    assert any(s['codec_name'] == 'aac' for s in probe(compatible, qc.config['ffprobe'])['streams'])
    assert file_digest(master) == repair['sha256']
    api.qc_batch_export_for_upscale(ids[-1:])
    assert read_json(package / archived.name)['items'] == rows[-1:]
    package.rename(tmp_path / '已移动的导出包')  # Wink outputs contain no manifest.

    good = make('超清', size='192x128')
    bad = make('时长错误', size='192x128', seconds=6.6)
    for i, row in enumerate(rows):
        suffix = ['_超清', '_2K', '_wink'][i % 3]
        dest = outputs / (Path(row['export_filename']).stem + suffix + '.mp4')
        shutil.copyfile(bad if i == 0 else good, dest)
    shutil.copyfile(good, outputs / '陌生文件.MP4')
    choose.return_value = outputs
    result = api.qc_batch_import_upscaled_dir()
    assert [result[k] for k in ('success', 'failed', 'skipped', 'unmatched')] == [19, 1, 0, 1]
    assert '时长' in next(r['message'] for r in result['rows'] if r['status'] == 'failed')
    children = {i['id']: i for i in api.workbench_library()['items'] if i['kind'] == 'upscale'}
    for row in result['rows']:
        if row['status'] == 'success':
            child = children[row['item_id']]
            expected = next(r for r in rows if row['filename'].startswith(r['token']))
            assert (child['parent_id'], child['parent_sha256']) == (expected['target_id'], expected['parent_sha256'])
            assert child['source_tool'] == 'wink_batch'

    first = next(outputs.glob(rows[0]['token'] + '*'))
    shutil.copyfile(make('仅一边放大', size='192x64'), first)
    retry = api.qc_batch_import_upscaled_dir()
    assert (retry['skipped'], retry['failed'], retry['success']) == (19, 1, 0)
    assert '宽高' in next(r['message'] for r in retry['rows'] if r['status'] == 'failed')
    shutil.copyfile(good, first)
    assert api.qc_batch_import_upscaled_dir()['success'] == 1
    assert api.qc_batch_import_upscaled_dir()['skipped'] == 20
    assert len(list((qc.root / 'scene-derivatives').rglob('upscale_*.mp4'))) == 20
    assert not api.workbench_library()['runs']


def test_export_guards_and_changed_parent(qc_media, monkeypatch, tmp_path):
    api, parent, make = qc_media
    folder = tmp_path / 'wink'
    folder.mkdir()
    monkeypatch.setattr(api, '_choose_wink_dir', lambda: folder)
    monkeypatch.setattr(api, '_open_wink_dir', Mock())
    api._window = Mock()
    for ids in ([], [parent['id']] * 101, ['missing']):
        with pytest.raises(ValueError):
            api.qc_batch_export_for_upscale(ids)
    silent = api._qc().external(make('无声', audio=False))
    with pytest.raises(ValueError, match='音轨'):
        api.qc_batch_export_for_upscale([silent['id']])
    record = api.qc_state(parent['id'])['record']
    api.qc_save(parent['id'], dict(record, status='approved'))
    api.qc_batch_export_for_upscale([parent['id']])
    api._window.create_confirmation_dialog.assert_not_called()
    # A valid upscale from before the parent changed must never attach to its replacement.
    only, = folder.glob('*.mp4')
    shutil.copyfile(make('替换', size='192x128'), only)
    shutil.copyfile(only, parent['path'])
    report = api.qc_batch_import_upscaled_dir()
    assert report['failed'] == 1 and '变化' in report['rows'][0]['message']
