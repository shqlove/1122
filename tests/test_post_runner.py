import sys
from contextlib import nullcontext
from types import SimpleNamespace

from dialogue_tool import post_runner
from dialogue_tool.workbench import read_json, save_json


def test_worker_persists_each_start_and_finish_and_preserves_batch_scope(tmp_path, monkeypatch):
    path = tmp_path / 'batches' / 'shared' / 'manifest.json'
    names = ['换牌桌', '换座位', '换灯光']
    items = [dict(source=name + '.mp4', project_name=name, item_id=str(i)) for i, name in enumerate(names)]
    jobs = [dict(id=str(i), source=row['source'], sourceSha256=str(i), status='pending') for i, row in enumerate(items)]
    save_json(path, dict(id='shared', jobs=jobs))
    request = tmp_path / 'run' / 'request.json'
    save_json(request, dict(runtime=str(tmp_path), items=items, recognize=False, state=dict(id='run', count=3)))
    state_file = request.with_name('state.json')
    observed = []

    def save_state(file, data):
        save_json(file, data)
        state = read_json(file)
        if state.get('progress'):
            observed.append(state)

    def run_batch(file, recognize, job_ids):
        assert not recognize and len(job_ids) == 1
        manifest = read_json(file)
        index = int(job_ids[0])
        assert read_json(state_file)['message'].startswith(f'正在处理第 {index + 1}/3 条：{names[index]}')
        status = 'failed' if index == 1 else 'complete'
        manifest['jobs'][index]['status'] = status
        manifest['selectedJobIds'] = job_ids
        save_json(file, manifest)
        return {'counts': {status: 1}}

    runtime = SimpleNamespace(locked=lambda _: nullcontext(), configured=lambda _: {}, load=read_json,
                              plan=lambda *_: path, checked_manifest=read_json, save_json=save_json,
                              run_batch=run_batch, summary=lambda m: {'scope': m['selectedJobIds']})
    monkeypatch.setitem(sys.modules, 'postprocess', runtime)
    monkeypatch.setitem(sys.modules, 'media_pipeline', SimpleNamespace(save_json=save_state, sha256=None, parse_srt=None))
    monkeypatch.setattr(sys, 'argv', ['post_runner', str(request)])
    monkeypatch.setattr(sys, 'path', list(sys.path))
    post_runner.main()
    assert [(s['progress']['done'], s['progress']['failed'], s['progress']['current']) for s in observed[:-1]] == [
        (0, 0, names[0]), (1, 0, names[0]), (1, 0, names[1]), (1, 1, names[1]), (1, 1, names[2]), (2, 1, names[2])]
    assert all(s['progress']['total'] == 3 for s in observed)
    assert observed[-1]['status'] == 'failed' and observed[-1]['counts'] == {'complete': 2, 'failed': 1}
    assert read_json(path)['selectedJobIds'] == ['0', '1', '2']
