import base64
import copy
import io
import json
import queue
from pathlib import Path

import pytest
from PIL import Image

from dialogue_tool import scene_astra as astra
from dialogue_tool.scene_sheet import SceneSheets

SHEET = dict(a_name='小路', b_name='小方', setting='书店', channel='wan', ratio='4:3', limit=30,
             assets={'a_image': 'f'*64}, source_copy={'final': '雨停了', 'source': '不应发送的路径'},
             rounds={'dialogue': {'selected': 'A：雨停了。\nB：真的？'}})


def test_isolated_dialogue(monkeypatch):
    calls = []
    class Client:
        def __init__(self, *args):
            self.events = queue.Queue()
        def request(self, method, params):
            calls.append(method)
            assert params['model'] == 'gpt-6.3-astra' and params['environments'] == []
            if method == 'thread/start':
                assert params['ephemeral'] and not params['config']['features']['image_generation']
                return {'thread': {'id': 't'}, 'model': params['model']}
            assert '不应发送' not in str(params) and 'f'*64 not in str(params)
            version = dict(copy='雨停了', lines=[dict(speaker='A', text='雨停了。'),dict(speaker='B',text='真的？')])
            result = json.dumps(dict(direct=version, question=version))
            for method, data in [('item/completed', dict(turnId='a', item=dict(type='agentMessage',text=result))),
                                 ('turn/completed', dict(turn=dict(id='a',status='completed')))]:
                self.events.put(dict(method=method, params=dict(threadId='t', **data)))
            return {'turn': {'id': 'a'}}
        def close(self):
            calls.append('close')
    monkeypatch.setattr(astra, 'AppServerClient', Client)
    res = astra.propose({'codex':'fake'}, SHEET, 'dialogue')
    assert res['result']['direct']['selected'] == SHEET['rounds']['dialogue']['selected']
    assert calls == ['thread/start', 'turn/start', 'close']


def test_director_cannot_rewrite_lines_or_change_sheet(monkeypatch):
    sheet = copy.deepcopy(SHEET)
    shots = [dict(seconds=3, focus=role) for role in 'AB']
    monkeypatch.setattr(astra, '_turn', lambda *args: dict(shots=shots))
    result = astra.propose({}, sheet, 'director')['result']
    assert [(s['speaker'], s['text']) for s in result['shots']] == [('A','雨停了。'), ('B','真的？')]
    assert sheet == SHEET
    shots.pop()
    with pytest.raises(ValueError, match='数量'):
        astra.propose({}, sheet, 'director')
    with pytest.raises(ValueError, match='选定'):
        astra.propose({}, dict(sheet, rounds={}), 'director')
    with pytest.raises(ValueError, match='台词'):
        astra.propose({}, dict(sheet, shots=[]), 'review')
    with pytest.raises(ValueError, match='未知'):
        astra.propose({}, sheet, 'submit')


def test_legacy_selected_dialogue():
    lines = astra._locked_lines('全片113汉字（约27.5s）：A：明天 / 后天？ / B：明天。')
    assert lines == [dict(speaker='A', text='明天 / 后天？'), dict(speaker='B', text='明天。')]


def test_generated_image_only_imported(monkeypatch, tmp_path):
    store = SceneSheets(tmp_path)
    image = io.BytesIO()
    Image.new('RGB', (24,18), 'white').save(image, format='PNG')
    data = astra._image_bytes(dict(result=base64.b64encode(image.getvalue()).decode()))
    monkeypatch.setattr(astra, '_turn', lambda *args: data)
    asset = astra.generate_asset({}, store, SHEET, 'scene_image')
    assert not asset['verified'] and 'path' not in asset
    assert Path(store._local_asset(asset['asset_id'])['path']).read_bytes() == data
    assert store.sheets() == [] and not store.verified()
    with pytest.raises(ValueError):
        astra.generate_asset({}, store, SHEET, 'a_audio')
    with pytest.raises(ValueError):
        astra._image_bytes({'savedPath': str(tmp_path / 'private.txt')})

