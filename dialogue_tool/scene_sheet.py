"""Local scene preparation. Produces a portable reference package for a chosen video channel."""
import json
import math
import os
import re
import tempfile
import uuid
from pathlib import Path
from zipfile import ZipFile

from . import wan_video
from .assets import AUDIO, IMAGES, catalog, import_asset
from .media import probe
from .providers import run
from .projects import file_digest
from .project_run import workflow_lock

SLOTS = {
    'a_image': ('A三视图', 'image'), 'b_image': ('B三视图', 'image'),
    'scene_image': ('场景图', 'image'), 'a_audio': ('A音色', 'audio'), 'b_audio': ('B音色', 'audio'),
}


WAN_BINDINGS = (
    ('a_image', '男主', 'a', '图片1'), ('b_image', '聆听者', 'b', '图片2'),
    ('scene_image', '场景', 'scene', '图片3'), ('a_audio', '音色', 'a_audio', '音频1'),
    ('b_audio', '配角音色', 'b_audio', '音频2'),
)


def normalize_sheet(data):
    sheet = {'ratio': '4:3', 'limit': 15, 'channel': 'compshare', 'resolution': '480P',
             'use_context_ir': True, 'source_copy': {}, 'rounds': {}, 'a_look': '', 'b_look': '',
             'a_voice_desc': '', 'b_voice_desc': '', 'asset_reviews': {}, 'assets': {}, **data}
    sheet['archived'] = data.get('archived') is True
    if sheet['channel'] == 'wan':
        sheet.setdefault('prompt_extend', False)
        sheet.setdefault('include_b_audio', True)
        sheet['limit'] = data.get('limit', 30)
    if isinstance(sheet['source_copy'], str):
        sheet['source_copy'] = {'original': sheet['source_copy']}
    sheet['shots'] = [{'camera': '', 'lighting_blocking': '', 'action': '', 'visual': '',
                       'segment_break_after': False, **s} for s in data.get('shots', [])]
    sheet['asset_reviews'] = {k: v for k, v in sheet['asset_reviews'].items()
                              if k in sheet['assets'] and isinstance(v, dict)
                              and v.get('sha256') == sheet['assets'][k] and v.get('verified') is True}
    return sheet


def validate_shot(shot):
    if shot['speaker'] not in ('A', 'B') or shot['focus'] not in ('A', 'B', 'AB'):
        raise ValueError('请为每个镜头选择说话人和画面人物')
    seconds = shot['seconds']
    if type(seconds) not in (int, float) or not 0 <= seconds <= 120 or seconds * 2 % 1:
        raise ValueError('单镜时长为 0（自动估时）或 0.5 至 120 秒，以 0.5 秒为步长')
    if type(shot.get('segment_break_after', False)) is not bool:
        raise ValueError('导演切点须为布尔值')


def validate_sheet(data):
    if not data['name'].strip():
        raise ValueError('请填写制作单名称')
    if data.get('channel', 'compshare') == 'wan':
        if data['limit'] not in (15, 30) or data['ratio'] not in wan_video.RATIOS or data.get('resolution', '480P') not in wan_video.RATES:
            raise ValueError('万相片段上限、分辨率或画幅无效')
        if type(data.get('prompt_extend', False)) is not bool or type(data.get('include_b_audio', True)) is not bool:
            raise ValueError('提示词智能优化和配角音色须为布尔值')
    else:
        if data['limit'] not in (15, 30) or data['ratio'] not in ('4:3', '9:16', '16:9'):
            raise ValueError('片段上限或画幅无效')
        if data.get('channel', 'compshare') != 'compshare' or data.get('resolution', '480P') not in ('480P', '768P', '1080P'):
            raise ValueError('请选择 H3 通道及支持的分辨率')
        if type(data.get('use_context_ir', True)) is not bool or type(data.get('include_b_audio', False)) is not bool:
            raise ValueError('Context-IR 和配角音色开关须为布尔值')
    for shot in data['shots']:
        validate_shot(shot)
    if any(k not in SLOTS or not re.fullmatch('[0-9a-f]{64}', v) for k, v in data['assets'].items()):
        raise ValueError('素材引用无效')


def plan_segments(sheet):
    segments = []
    wan = sheet.get('channel') == 'wan'
    limit = sheet.get('limit', 30 if wan else 15)
    provider = '万相' if wan else 'H3'
    explicit = any(s.get('segment_break_after') for s in sheet['shots'])
    new_part = True
    for number, shot in enumerate(sheet['shots'], 1):
        validate_shot(shot)
        speech = shot['text'].strip()
        if not speech and not (shot['seconds'] and (shot.get('action') or shot.get('visual'))):
            raise ValueError(f'镜头 {number} 缺少台词或定时反应动作')
        seconds = shot['seconds'] or max(1, math.ceil(len(re.findall(r'\w', speech)) / 5))
        if seconds > (30 if explicit and not wan else limit):
            raise ValueError(f'镜头 {number} 超过时长上限，请在自然停顿处拆开')
        if new_part or (not explicit and segments[-1]['seconds'] + seconds > limit):
            segments.append({'seconds': 0, 'shots': [], 'warnings': []})
        part = segments[-1]
        start = part['seconds']
        part['seconds'] += seconds
        cap = limit if wan else 30
        if part['seconds'] > cap:
            raise ValueError(f'镜头 {number} 所在分段超过 {provider} 的 {cap} 秒上限，请增加导演切点')
        part['shots'].append({**shot, 'number': number, 'start': start, 'end': part['seconds'], 'seconds': seconds})
        new_part = shot.get('segment_break_after', False)
    if not segments:
        raise ValueError('请至少添加一镜台词')
    for i, part in enumerate(segments):
        shots, warnings = part['shots'], part['warnings']
        part['duration'] = max(2 if wan else 4, math.ceil(part['seconds']))
        if not wan:
            if part['seconds'] > 15:
                warnings.append('单段超过 15 秒，建议 12–15 秒')
            elif part['seconds'] < 12:
                warnings.append('单段不足 12 秒，建议 12–15 秒')
            if len(shots) < 3:
                warnings.append('单段不足 3 镜，建议 3–4 镜')
            if len(shots) > 4:
                warnings.append('单段超过 4 镜，建议 3–4 镜')
            if sum(len(re.findall(r'[\u3400-\u4dbf\u4e00-\u9fff]', s['text'])) for s in shots) > 65:
                warnings.append('单段台词超过 65 个汉字，建议 50–60 字')
        for s in shots:
            if s['seconds'] <= 1.5:
                warnings.append(f"镜头 {s['number']} 为 ≤1.5 秒碎镜")
            if s['text'].strip() and s['focus'] not in (s['speaker'], 'AB'):
                warnings.append(f"镜头 {s['number']} 说话人与正脸焦点互斥，有 {provider} 串嘴风险")
            if not s['text'].strip() and s is not shots[-1]:
                warnings.append(f"镜头 {s['number']} 的无台词反应建议移到尾拍")
        if i and segments[i-1]['shots'][-1]['focus'] == shots[0]['focus']:
            warnings.append('接头前后焦点相同，请错开景别防跳切')
    return segments


def image_prompts(sheet):
    template = (Path(__file__).with_name('resources') / 'lesson4-character.txt').read_text('utf8').strip()
    director = sheet.get('rounds', {}).get('director', {})
    room = director.get('scene_prompt') or sheet.get('scene_prompt') or ''
    return {**{role: template.replace('（此处填入识别出来的提示词）', sheet.get(role + '_look') or sheet.get(role + '_name', ''))
               for role in ('a', 'b')},
            'scene': room.strip() or sheet.get('setting', '') + '。无人场景空镜，交代空间、陈设和光源方向。'}


def render_h3_segments(sheet, include_b_audio=False):
    return render_scene_segments(dict(sheet, channel='compshare'), include_b_audio)


def render_scene_segments(sheet, include_b_audio=None):
    from .generation import bind_prompt
    wan = sheet.get('channel') == 'wan'
    if include_b_audio is None:
        include_b_audio = sheet.get('include_b_audio', wan)
    parts = plan_segments(sheet)
    names = {'A': sheet['a_name'], 'B': sheet['b_name']}
    if wan:
        tokens = {role: token for slot, role, _, token in WAN_BINDINGS if slot != 'b_audio' or include_b_audio}
        extract = '提取 {ref} 中的全部音色特征、音高、语速、口音和说话质感，{name}严格使用 {ref} 的原声说话。'
        voice_lines = ['【音色与台词】' + extract.format(ref='@音色', name=names['A'])]
        speech = {'A': '严格使用 @音色 的原声'}
        if include_b_audio:
            voice_lines.append(extract.format(ref='@配角音色', name=names['B']))
            speech['B'] = '严格使用 @配角音色 的原声'
        else:
            contrast = f"与{names['A']}明显区分的对比声线"
            voice_lines.append(f"{names['B']}不得使用 @音色，须使用{contrast}。" +
                               (sheet.get('b_voice_desc') or '年轻、明亮清晰，与主角区分。'))
            speech['B'] = f'使用{contrast}'
        rules = ['【输出规范】角色仅说出各镜引号内指定台词，语速自然，口型与台词精准同步，听者全程闭唇不串嘴。'
                 '无字幕，无背景音乐，无画外音或内心独白；保持真实电影实拍光影质感，无塑料磨皮或3D动画感。']
    else:
        tokens = {'男主': '<Picture 1>', '聆听者': '<Picture 2>', '场景': '<Picture 3>', '音色': '<Audio 1>'}
        if include_b_audio:
            tokens['配角音色'] = '<Audio 2>'
        voice_a = '严格绑定 @音色，保持原声的音高、语速、口音和质感。' + sheet.get('a_voice_desc', '')
        voice_b = ('严格绑定 @配角音色。' if include_b_audio else
                   '绝对不能使用 @音色，必须使用与主角截然不同的对比声线。') + (sheet.get('b_voice_desc') or '年轻、明亮清晰，与主角区分。')
        voice_lines = [f"{names['A']} {voice_a}", f"{names['B']} {voice_b}"]
        anchors = {'A': '（@音色 声线）', 'B': '（@配角音色 声线）' if include_b_audio else '（非 @音色 对比声线）'}
        rules = ['【最高优先级：音频规则】', ' '.join(voice_lines),
                 '绝对禁止复现参考录音中的具体语句、原句、语气词碎片、杂音或非台词声音。两人只说各镜指定台词，不替换、增删或改写。文本台词优先于录音内容；冲突时无条件服从文本。每秒约五字，自然停顿。',
                 '【全局禁止项】禁止额外发言、字幕、背景音乐、画外音、内心独白及电话另一端语音。禁止因对口型扭曲姿态、说话闭嘴或听者串嘴。禁止突兀人造强光、夸张丁达尔光束、塑料磨皮或3D动画质感。']
    director = sheet.get('rounds', {}).get('director', {})
    for part in parts:
        lines = [f"{sheet.get('ratio', '4:3')} 真人电影同期对话。@男主 {names['A']}，@聆听者 {names['B']}，分别锁定各自三视图的脸、服装与发型。",
                 f"@场景 锁定无人空镜的空间、陈设与光线。{sheet['setting']}。保持左右站位与180度轴线，画面只出现这两人。",
                 ' '.join(str(director.get(k, '')) for k in ('a_character', 'b_character', 'height_difference')).strip(),
                 *voice_lines]
        for shot in part['shots']:
            who = shot['speaker']
            other = names['B' if who == 'A' else 'A']
            focus = '双人同框' if shot['focus'] == 'AB' else '拍 ' + shot['focus']
            lines.append(f"{shot['start']:g}–{shot['end']:g}秒 镜头 {shot['number']} · {focus}" +
                         (f" · 仅 {who} 说" if shot['text'].strip() else ' · 无台词反应'))
            lines.extend(shot.get(k, '') for k in ('camera', 'lighting_blocking', 'action', 'visual'))
            if not shot['text'].strip():
                lines.append('两人闭唇，无对白。')
            elif wan:
                lines.append(f"{names[who]}正脸可见，明显张嘴，{speech[who]}说出：“{shot['text']}” "
                             f"口型精准同步，{other}全程闭唇，句末收口。")
            else:
                lines.append(f"{names[who]}正脸可见，明显张嘴说话，{anchors[who]} {names[who]}：“{shot['text']}” "
                             f"口型精准同步，{other}闭唇，句末收口。")
        lines.extend(rules)
        part['prompt'] = '\n'.join(s for s in lines if s)
        part['bound_prompt'] = bind_prompt(part['prompt'], tokens)
    return parts


def audio_quality(path, config, channel="compshare"):
    duration = float(probe(path, config['ffprobe'])['format']['duration'])
    if channel == 'compshare' and not 2 <= duration <= 15.08:
        raise ValueError('H3 参考音频须为 2–15.08 秒')
    result = run([config['ffmpeg'], '-nostdin', '-hide_banner', '-i', str(path), '-map', '0:a:0',
                  '-af', 'silencedetect=noise=-40dB:d=0.12', '-f', 'null', '-'], 30)
    if result.returncode:
        raise ValueError('无法检测音频静音：' + result.stderr[-300:])
    intervals = []
    start = None
    for event, value in re.findall(r'silence_(start|end):\s*([\d.eE+-]+)', result.stderr):
        at = max(0, min(duration, float(value)))
        if event == 'start':
            start = at
        elif start is not None:
            intervals.append((start, at))
            start = None
    if start is not None:
        intervals.append((start, duration))
    effective = max(0, duration - sum(b - a for a, b in intervals))
    return {'duration': duration, 'speech_seconds': round(effective, 3),
            'leading_silence': intervals[0][1] if intervals and intervals[0][0] < .01 else 0,
            'trailing_silence': duration - intervals[-1][0] if intervals and intervals[-1][1] >= duration - .02 else 0,
            'warnings': ['净有效语音估计不足 3.5 秒'] if effective < 3.5 else []}


class SceneSheets:
    def __init__(self, root):
        self.folder = Path(root) / 'scene-sheets'
        self.folder.mkdir(parents=True, exist_ok=True)
        self.assets = self.folder / 'assets'
        self.batches = self.folder / 'batches'
        self.review_file = self.assets / 'reviews' / 'verified_sha256.json'

    def verified(self):
        return set(json.loads(self.review_file.read_text('utf8'))) if self.review_file.exists() else set()

    def verify_asset(self, asset_id):
        from .workbench import save_json
        with workflow_lock(self.folder):
            self._local_asset(asset_id)
            verified = self.verified()
            verified.add(asset_id)
            save_json(self.review_file, sorted(verified))
        return asset_id

    def _local_asset(self, asset_id, kind=None):
        asset = next((a for a in catalog(self.assets) if a['asset_id'] == asset_id), None)
        if not asset or (kind and asset['kind'] != kind):
            raise ValueError('本地素材缺失或类型不匹配，请重新选择素材')
        path = Path(asset['path']).resolve(strict=True)
        if not path.is_relative_to(self.assets.resolve()) or file_digest(path) != asset_id:
            raise ValueError('素材文件已变化，请重新导入')
        return asset

    def reviewed(self, sheet, verified=None):
        if verified is None:
            verified = self.verified()
        sheet['asset_reviews'].update({k: {'sha256': v, 'verified': True}
                                       for k, v in sheet['assets'].items() if v in verified})
        return sheet

    def _path(self, key):
        if not isinstance(key, str) or not re.fullmatch('[0-9a-f]{32}', key):
            raise ValueError('制作单编号无效')
        name = key + '.json'
        return next(self.batches.glob('*/' + name), self.folder / name)

    def sheets(self):
        paths = [*self.folder.glob('*.json'), *self.batches.glob('*/*.json')]
        verified = self.verified()
        return [self.reviewed(normalize_sheet(json.loads(p.read_text('utf8'))), verified)
                for p in sorted(paths, key=lambda p: p.stat().st_mtime, reverse=True)]

    def import_batch(self, payload):
        from .workbench import save_json
        if isinstance(payload, str):
            payload = json.loads(payload.lstrip('\ufeff'))
        wrapped = isinstance(payload, dict) and 'sheets' in payload
        if wrapped and (type(payload.get('schema_version')) is not int or payload['schema_version'] != 1):
            raise ValueError('请选择 schema_version 为 1 的批量制作单')
        rows = payload['sheets'] if wrapped else payload if isinstance(payload, list) else [payload]
        if not isinstance(rows, list) or not rows:
            raise ValueError('批量制作单不能为空')
        batch_name = payload.get('batch_name', '') if wrapped else ''
        if not isinstance(batch_name, str):
            raise ValueError('批次名称须为文字')
        with workflow_lock(self.folder):
            local = {a['asset_id']: a for a in catalog(self.assets)}
            verified = self.verified()
            sheets, details = [], []
            checked = set()
            for index, raw in enumerate(rows, 1):
                try:
                    sheet = normalize_sheet({'channel': 'wan', **raw, 'id': uuid.uuid4().hex, 'revision': 1})
                    sheet['batch_name'] = batch_name or sheet.get('batch_name', '')
                    if not isinstance(sheet['batch_name'], str):
                        raise ValueError('批次名称须为文字')
                    if any(not isinstance(sheet.get(k), str) or not sheet[k].strip()
                           for k in ('a_name', 'b_name', 'setting')):
                        raise ValueError('请补全两个角色名和场景设定')
                    validate_sheet(sheet)
                    parts = plan_segments(sheet)
                    if wrapped and any(s['seconds'] <= 1.5 or
                                       (s['text'].strip() and s['focus'] not in (s['speaker'], 'AB'))
                                       for s in sheet['shots']):
                        raise ValueError('分镜须大于 1.5 秒，有台词时焦点须包含说话人')
                    self.reviewed(sheet, verified)
                    missing = []
                    for slot, (_, kind) in SLOTS.items():
                        asset_id = sheet['assets'].get(slot)
                        if local.get(asset_id, {}).get('kind') != kind:
                            sheet['asset_reviews'].pop(slot, None)
                            if slot != 'b_audio' or sheet.get('include_b_audio'):
                                missing.append(slot)
                        elif slot in sheet['asset_reviews'] and asset_id not in checked:
                            self._local_asset(asset_id, kind)
                            checked.add(asset_id)
                    sheets.append(sheet)
                    details.append({'id': sheet['id'], 'name': sheet['name'], 'missing_slots': missing,
                                    'warnings': [w for part in parts for w in part['warnings']]})
                except (KeyError, AttributeError, TypeError, ValueError) as exc:
                    raise ValueError(f'第 {index} 张制作单：{exc}') from exc
            # A directory rename publishes all sheets at once, including across a process interruption.
            self.batches.mkdir(exist_ok=True)
            with tempfile.TemporaryDirectory(dir=self.folder) as staging:
                folder = Path(staging) / 'sheets'
                folder.mkdir()
                for sheet in sheets:
                    (folder / (sheet['id'] + '.json')).write_text(json.dumps(sheet, ensure_ascii=False), 'utf8')
                if wrapped:
                    metadata = {k: v for k, v in payload.items() if k != 'sheets'}
                    save_json(folder / 'metadata' / 'batch.json', metadata)
                if checked - verified:
                    save_json(self.review_file, sorted(verified | checked))
                folder.rename(self.batches / uuid.uuid4().hex)
        return {'count': len(sheets), 'items': details}

    def duplicate(self, key):
        with workflow_lock(self.folder):
            sheet = self.load(key)
            return self.save(dict(sheet, id='', revision=0, archived=False, name=sheet['name'] + '（副本）'))

    def set_archived(self, sheet_id, archived: bool):
        from .workbench import save_json
        if type(archived) is not bool:
            raise ValueError('归档状态须为布尔值')
        with workflow_lock(self.folder):
            path = self._path(sheet_id)
            data = json.loads(path.read_text('utf8'))
            if data.get('archived', False) != archived:
                save_json(path, {**data, 'archived': archived})
            return self.load(sheet_id)

    def delete(self, key):
        with workflow_lock(self.folder):
            path = self._path(key)
            trash = self.folder / 'trash'
            trash.mkdir(exist_ok=True)
            path.rename(trash / path.name)
        return True

    def apply_asset_batch(self, sheet_ids, slot, asset_id):
        if slot not in SLOTS or not isinstance(sheet_ids, list) or not sheet_ids or len(set(sheet_ids)) != len(sheet_ids):
            raise ValueError('请选择制作单和素材槽位')
        with workflow_lock(self.folder):
            self._local_asset(asset_id, SLOTS[slot][1])
            sheets = [self.load(key) for key in sheet_ids]
            for sheet in sheets:
                if sheet['assets'].get(slot) != asset_id:
                    sheet['assets'][slot] = asset_id
                    self.save(sheet)
        return {'count': len(sheets)}

    def save(self, data):
        data = normalize_sheet(data)
        validate_sheet(data)
        key = data.get('id') or uuid.uuid4().hex
        with workflow_lock(self.folder):
            target = self._path(key)
            self.reviewed(data)
            old = json.loads(target.read_text('utf8')) if target.exists() else {}
            revision = old.get('revision', 0)
            if revision != data['revision'] or (data.get('id') and not old):
                raise ValueError('制作单已在其他窗口更改，请重新载入')
            if old:
                data['archived'] = old.get('archived') is True
                from .workbench import save_json
                snapshot = self.folder / 'revisions' / key / f'{revision}.json'
                if not snapshot.exists():
                    save_json(snapshot, old)
            saved = {**data, 'id': key, 'revision': revision + 1}
            temp = target.with_suffix('.tmp')
            temp.write_text(json.dumps(saved, ensure_ascii=False, indent=2), 'utf8')
            os.replace(temp, target)
        return saved

    def load(self, sheet_id):
        return self.reviewed(normalize_sheet(json.loads(self._path(sheet_id).read_text('utf8'))))

    def at_revision(self, sheet_id, revision=None):
        try:
            sheet = self.load(sheet_id)
        except FileNotFoundError:
            sheet = normalize_sheet(json.loads((self.folder / 'trash' / (sheet_id + '.json')).read_text('utf8')))
        if revision is None or sheet['revision'] == revision:
            return sheet
        if type(revision) is int:
            snapshot = self.folder / 'revisions' / sheet_id / f'{revision}.json'
            if snapshot.is_file():
                return normalize_sheet(json.loads(snapshot.read_text('utf8')))
        raise ValueError('制作单版本已变化，缺少该次历史分镜，请按原片复核')

    def import_file(self, slot, file_path, config, sheet_id=None, channel=None):
        label, kind = SLOTS[slot]
        if Path(file_path).suffix.lower() not in (IMAGES if kind == 'image' else AUDIO):
            raise ValueError(f'请选择{label}文件')
        with workflow_lock(self.folder):
            sheet = self.load(sheet_id) if sheet_id else None
            quality = audio_quality(Path(file_path), config, channel or (sheet or {}).get('channel', 'compshare')) if kind == 'audio' else {}
            asset = import_asset(file_path, self.assets, config, voice=kind == 'audio')
            if kind == 'audio':
                asset.update(quality)
                target = self.assets / (asset['asset_id'] + '.json')
                temp = target.with_suffix('.tmp')
                temp.write_text(json.dumps(asset, ensure_ascii=False), 'utf8')
                os.replace(temp, target)
            if sheet:
                sheet['assets'][slot] = asset['asset_id']
                self.save(sheet)
            return asset

    def asset_catalog(self, config):
        records = catalog(self.assets)
        verified = self.verified()
        for asset in records:
            asset['verified'] = asset['asset_id'] in verified
            if asset['kind'] == 'audio' and 'speech_seconds' not in asset:
                try:
                    asset.update(audio_quality(Path(asset['path']), config))
                except (ValueError, OSError, RuntimeError) as exc:
                    asset['warnings'] = [str(exc)]
        return [{k: v for k, v in a.items() if k != 'path'} for a in records]

    def references(self, sheet, include_b_audio):
        assets = {a['asset_id']: a for a in catalog(self.assets)}
        records = {}
        for key, (label, kind) in SLOTS.items():
            if key == 'b_audio' and not include_b_audio:
                continue
            asset = assets.get(sheet['assets'].get(key))
            if not asset or asset['kind'] != kind:
                raise ValueError(f'请先选择{label}')
            path = Path(asset['path']).resolve(strict=True)
            if not path.is_relative_to(self.assets.resolve()) or file_digest(path) != asset['asset_id']:
                raise ValueError(f'{label}文件已变化，请重新导入')
            records[key] = asset
        return records

    def export(self, sheet, target):
        sheet = normalize_sheet(sheet)
        validate_sheet(sheet)
        dual = sheet.get('include_b_audio', False)
        assets = self.references(sheet, dual or (sheet['channel'] == 'compshare' and bool(sheet['assets'].get('b_audio'))))
        records = {k: (Path(a['path']), SLOTS[k][0] + Path(a['path']).suffix) for k, a in assets.items()}
        if not all(sheet[k].strip() for k in ('a_name', 'b_name', 'setting')):
            raise ValueError('请补全两个角色名和场景设定')
        segments = render_scene_segments(sheet, dual)
        text = [f"第 {i} 段 · {part['duration']} 秒\n" + part['bound_prompt']
                for i, part in enumerate(segments, 1)]
        manifest = {**sheet, 'segments': segments, 'files': {k: n for k, (_, n) in records.items()}}
        target = Path(target)
        with tempfile.NamedTemporaryFile(dir=target.parent, suffix='.tmp', delete=False) as f:
            temp = Path(f.name)
        try:
            with ZipFile(temp, 'w') as z:
                for path, name in records.values():
                    z.write(path, name)
                z.writestr('制作单.json', json.dumps(manifest, ensure_ascii=False, indent=2))
                z.writestr('分段视频提示词.txt', '\n'.join(text))
            os.replace(temp, target)
        finally:
            temp.unlink(missing_ok=True)
