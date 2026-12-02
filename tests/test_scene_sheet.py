import json
from zipfile import ZipFile

import pytest
from PIL import Image

from dialogue_tool.assets import import_asset
from dialogue_tool.projects import file_digest
from dialogue_tool.scene_sheet import SLOTS, SceneSheets, plan_segments


def sheet():
    return {'name': '茶楼', 'revision': 0, 'setting': '窗边桌子，A左B右', 'a_name': '甲', 'b_name': '乙',
            'ratio': '4:3', 'limit': 15, 'assets': {}, 'shots': [
                {'speaker': 'A', 'focus': 'B', 'seconds': 9, 'text': '你听我说。', 'action': '乙闭口点头'},
                {'speaker': 'B', 'focus': 'AB', 'seconds': 8, 'text': '后来呢？', 'action': '顺接点头动作'}]}


def test_plan_respects_speaker_reaction_and_limit():
    draft = sheet()
    parts = plan_segments(draft)
    assert [(s['speaker'], s['focus'], s['text']) for p in parts for s in p['shots']] == [
        ('A', 'B', '你听我说。'), ('B', 'AB', '后来呢？')]
    assert [p['seconds'] for p in parts] == [9, 8]
    draft['limit'] = 30
    assert len(plan_segments(draft)) == 1
    draft['shots'][0]['seconds'] = 31
    with pytest.raises(ValueError, match='镜头 1'):
        plan_segments(draft)


def test_save_reopen_and_stale_update(tmp_path):
    store = SceneSheets(tmp_path)
    saved = store.save(sheet())
    assert SceneSheets(tmp_path).sheets() == [saved]
    assert store.save(saved)['revision'] == 2
    with pytest.raises(ValueError, match='重新载入'):
        store.save(saved)


@pytest.mark.parametrize('channel,dual', [('compshare', False), ('wan', False), ('wan', True)])
def test_export_validates_materials_and_writes_a_portable_bundle(tmp_path, channel, dual):
    store = SceneSheets(tmp_path)
    draft = dict(sheet(), channel=channel, include_b_audio=dual,
                 a_voice_desc='低沉沧桑的中年男声', b_voice_desc='清亮的少年声')
    target = tmp_path / '成品.zip'
    target.write_bytes(b'previous')
    with pytest.raises(ValueError, match='三视图'):
        store.export(draft, target)
    assert target.read_bytes() == b'previous'
    for idx, (slot, (_, kind)) in enumerate(SLOTS.items()):
        if kind == 'image':
            path = tmp_path / (slot + '.png')
            Image.new('RGB', (8, 8), (idx, 10, 30)).save(path)
            record = import_asset(path, store.assets, {})
        else:
            import wave
            path = store.assets / (slot + '.wav')
            with wave.open(str(path), 'wb') as stream:
                stream.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
                stream.writeframes(bytes([idx, 0]) * 1600)
            digest = file_digest(path)
            record = {'asset_id': digest, 'kind': 'audio', 'name': path.name, 'path': str(path)}
            (store.assets / (digest + '.json')).write_text(json.dumps(record), encoding='utf8')
        draft['assets'][slot] = record['asset_id']
    store.export(draft, target)
    with ZipFile(target) as z:
        manifest = json.loads(z.read('制作单.json'))
        assert manifest['a_voice_desc'] == draft['a_voice_desc']
        assert manifest['b_voice_desc'] == draft['b_voice_desc']
        assert all(name in z.namelist() for name in manifest['files'].values())
        assert len(manifest['segments']) == 2
        prompts = z.read('分段视频提示词.txt').decode()
        assert prompts.count('你听我说。') == prompts.count('后来呢？') == 1
        assert '拍 B · 仅 A 说' in prompts
        if channel == 'wan':
            assert ('b_audio' in manifest['files']) == dual
            for part in manifest['segments']:
                bound = part['bound_prompt']
                assert all(ref in bound for ref in ('图片1', '图片2', '图片3', '提取 音频1 中的全部音色特征', '【输出规范】'))
                assert all(term not in bound for term in ('@', draft['a_voice_desc'], '绝对禁止复现参考录音', '文本台词优先于录音内容'))
                assert (draft['b_voice_desc'] in bound) == (not dual)
                assert ('音频2' in bound) == dual
            assert '甲正脸可见，明显张嘴，严格使用 音频1 的原声说出：“你听我说。” 口型精准同步，乙全程闭唇，句末收口。' in prompts
            if dual:
                assert '提取 音频2 中的全部音色特征' in prompts
                assert '乙正脸可见，明显张嘴，严格使用 音频2 的原声说出：“后来呢？” 口型精准同步，甲全程闭唇，句末收口。' in prompts
            else:
                assert '乙不得使用 音频1，须使用与甲明显区分的对比声线。' in prompts
                assert '乙正脸可见，明显张嘴，使用与甲明显区分的对比声线说出：“后来呢？” 口型精准同步，甲全程闭唇，句末收口。' in prompts
        else:
            assert 'b_audio' in manifest['files'] and '<Picture 3>' in prompts


@pytest.mark.parametrize('invalid', [True, float('nan'), float('inf'), -0.5, 1.25, 120.5])
def test_invalid_shot_seconds(invalid):
    draft = sheet()
    draft['shots'][0]['seconds'] = invalid
    with pytest.raises(ValueError, match='0.5'):
        plan_segments(draft)


def test_explicit_half_seconds_and_director_audit():
    from dialogue_tool.scene_sheet import render_h3_segments
    draft = sheet()
    shot = dict(draft['shots'][0], seconds=4, text='字' * 14, camera='缓推', lighting_blocking='侧光',
                visual='双手握杯', action='转身')
    draft['shots'] = [dict(shot, seconds=s) for s in (1.5, 2.5, 4, 4, 4.5, 5)]
    draft['shots'][4]['segment_break_after'] = True
    one, two = render_h3_segments(draft)
    assert (one['seconds'], one['duration'], two['duration']) == (16.5, 17, 5)
    assert '1.5–4秒' in one['prompt'] and '0–5秒' in two['prompt']
    assert all(w in one['prompt'] for w in ('缓推','侧光','转身','双手握杯','闭唇','【最高优先级：音频规则】'))
    assert all(any(word in w for w in one['warnings']) for word in ('15 秒','4 镜','碎镜','65','串嘴'))
    assert any('跳切' in w for w in two['warnings'])
    assert '<Picture 3>' in one['bound_prompt'] and '<Audio 2>' not in one['bound_prompt']
    assert '@配角音色' not in one['prompt']
    assert '@配角音色' in render_h3_segments(draft, True)[0]['prompt']


def test_course_template_and_legacy_defaults():
    from dialogue_tool.scene_sheet import image_prompts, normalize_sheet
    draft = normalize_sheet(dict(name='空镜', a_look='短发蓝衣', setting='窗边茶室'))
    assert (draft['limit'], draft['ratio'], draft['channel'], draft['resolution'], draft['use_context_ir']) == (15,'4:3','compshare','480P',True)
    prompts = image_prompts(draft)
    assert all(v in prompts['a'] for v in ('短发蓝衣','纯白无缝背景','16:9','ARRI Alexa 65','左侧 1/5','右侧 2/5','下侧 2/5','中性、微笑、严肃、愤怒、惊讶、思考','反向负面词'))
    assert '窗边茶室' in prompts['scene']
    draft['rounds'] = {'director': {'scene_prompt':'无人的西窗'}}
    assert image_prompts(draft)['scene'] == '无人的西窗'


def test_silent_reaction_and_subminimum_h3_duration():
    draft = sheet()
    draft['shots'] = [dict(draft['shots'][0], text='', seconds=2.5)]
    part, = plan_segments(draft)
    assert part['seconds'] == 2.5 and part['duration'] == 4
    assert not any('串嘴' in w for w in part['warnings'])


@pytest.mark.parametrize('dual,b_anchor', [(False, '非 <Audio 1> 对比声线'), (True, '<Audio 2> 声线')])
def test_voice_rules_surround_shots_with_short_anchors(dual, b_anchor):
    from dialogue_tool.scene_sheet import render_scene_segments
    prompt = render_scene_segments(dict(sheet(), channel='compshare', limit=30, a_voice_desc='沉稳偏低', b_voice_desc='清亮少年'), dual)[0]['bound_prompt']
    assert prompt.count('沉稳偏低') == prompt.count('清亮少年') == 2
    assert '（<Audio 1> 声线）' in prompt and f'（{b_anchor}）' in prompt
    assert '绝对禁止复现参考录音' in prompt and '文本台词优先于录音内容' in prompt


@pytest.mark.parametrize('events,expected', [
    ('silence_start: 0\nsilence_end: 1\nsilence_start: 3.25', (1, 1.75, 2.25)),
    ('silence_start: 0', (5, 5, 0)), ('', (0, 0, 5))])
def test_audio_quality_closes_open_tail(monkeypatch, events, expected):
    from types import SimpleNamespace
    from dialogue_tool import scene_sheet
    monkeypatch.setattr(scene_sheet, 'probe', lambda *a: {'format': {'duration': '5'}})
    monkeypatch.setattr(scene_sheet, 'run', lambda *a: SimpleNamespace(returncode=0, stderr=events))
    quality = scene_sheet.audio_quality('voice.wav', {'ffmpeg': '', 'ffprobe': ''})
    assert tuple(quality[k] for k in ('leading_silence', 'trailing_silence', 'speech_seconds')) == expected

@pytest.mark.parametrize('changes', [{'resolution': '768P'}, {'channel': 'unknown'}, {'ratio': '2:1'},
                                     {'limit': 20}, {'include_b_audio': 1}, {'prompt_extend': 'false'}])
def test_wan_sheet_channel_validation(tmp_path, changes):
    store = SceneSheets(tmp_path)
    draft = dict(sheet(), channel='wan', resolution='720P', ratio='adaptive', limit=30)
    saved = store.save(draft)
    assert saved['prompt_extend'] is False and saved['include_b_audio'] is True
    with pytest.raises(ValueError):
        store.save({**saved, **changes})
