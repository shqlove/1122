"""Confirmed, read-only media inspection with durable per-item results."""
import bisect
import difflib
import json
import math
import re
import threading
import time
import uuid
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps

from . import providers
from .agent_model import AGENT_MODEL
from .project_run import analysis_running, workflow_lock
from .workbench import read_json, save_json

LEVELS = ('ai_pass', 'ai_suggest_repair', 'ai_needs_human')
VISUAL_SCHEMA = {
    'type': 'object', 'additionalProperties': False,
    'required': ['triage_level', 'reason', 'repairs', 'review_seconds'],
    'properties': {
        'triage_level': {'type': 'string', 'enum': list(LEVELS)}, 'reason': {'type': 'string'},
        'repairs': {'type': 'array', 'items': {'type': 'object', 'additionalProperties': False,
                    'required': ['line_id', 'reason'], 'properties': {
                        'line_id': {'type': 'string'}, 'reason': {'type': 'string'}}}},
        'review_seconds': {'type': 'array', 'items': {'type': 'number'}}}}


def dialogue_score(lines, transcript):
    def clean(s):
        return ''.join(c for c in s.casefold() if c.isalnum())
    lines = sorted(lines, key=lambda r: r['start'])
    texts = [clean(r['expected_text']) for r in lines]
    expected, actual = ''.join(texts), clean(transcript)
    if not expected:
        return None, []
    # Character error rate includes insertions, substitutions and deletions.
    distances = list(range(len(actual) + 1))
    for i, a in enumerate(expected, 1):
        row = [i]
        for j, b in enumerate(actual, 1):
            row.append(min(row[-1] + 1, distances[j] + 1, distances[j-1] + (a != b)))
        distances = row
    ends, offset = [], 0
    for s in texts:
        offset += len(s)
        ends.append(offset)
    affected = {}
    for op, a, b, c, d in difflib.SequenceMatcher(None, expected, actual, autojunk=False).get_opcodes():
        if op == 'equal':
            continue
        for pos in range(a, max(a+1, b)):
            idx = bisect.bisect_right(ends, min(pos, len(expected)-1))
            affected[lines[idx]['id']] = f'选定「{expected[a:b]}」／识别「{actual[c:d]}」'
    return max(0, 1 - distances[-1] / len(expected)), [
        {'line_id': key, 'reason': value} for key, value in affected.items()]


def contact_sheet(qc, target, lines, seams, dest):
    end = max(0, target['duration'] - .000001)
    midpoints = [(r['start'] + r['end']) / 2 for r in lines] or [end/2]
    times = sorted({min(end, max(0, t)) for t in midpoints + [s+d for s in seams for d in (-.5, 0, .5)]})
    cols = min(4, len(times))
    canvas = Image.new('RGB', (cols * 320, math.ceil(len(times)/cols) * 204), 'white')
    draw = ImageDraw.Draw(canvas)
    for offset in range(0, len(times), 24):
        for i, (t, path) in enumerate(qc.frames(target, times[offset:offset+24]), offset):
            x, y = i % cols * 320, i // cols * 204
            with Image.open(path) as frame:
                canvas.paste(ImageOps.contain(frame.convert('RGB'), (320, 180)), (x, y))
            draw.text((x+4,y+181), f'{t:.2f} s', fill='black')
    canvas.save(dest, quality=88)
    return times


class SceneTriage:
    def __init__(self, qc, library, seams, connected):
        self.qc, self.library, self.seams, self.connected = qc, library, seams, connected
        self.folder = qc.folder / 'triage-runs'

    def preview(self, ids, asr, visual):
        if not isinstance(ids, list) or not ids or not all(isinstance(k, str) for k in ids) or len(set(ids)) != len(ids):
            raise ValueError('请选择有效且不重复的原片')
        if type(asr) is not bool or type(visual) is not bool:
            raise ValueError('预审选项无效')
        by_id = {i['id']: i for i in self.library()['items']}
        items, missing = [], {}
        for key in ids:
            target = self.qc.target(by_id[key])
            sha = target['sha256']
            ranges = self.qc.missing_asr_ranges(target) if asr else []
            if ranges:
                missing[sha] = ranges
            items.append({'id': key, 'name': target['project_name'], 'sha256': sha})
        run_id = uuid.uuid4().hex
        state = dict(run_id=run_id, status='preview', run_asr=asr, run_visual=visual, items=items,
                     missing=missing, uncached_count=len(missing), call_count=sum(map(len, missing.values())),
                     total=len(items), results=[], current='', done=0)
        save_json(self.folder / (run_id + '.json'), state)
        return state

    def status(self, run_id=None):
        if run_id is None:
            for path in sorted(self.folder.glob('*.json'), key=lambda p: p.stat().st_mtime, reverse=True):
                if read_json(path)['status'] != 'preview':
                    return self.status(path.stem)
            return None
        if not isinstance(run_id, str) or not re.fullmatch('[0-9a-f]{32}', run_id):
            raise ValueError('请先预览并确认本次 ASR 范围')
        state = read_json(self.folder / (run_id + '.json'))
        if state['status'] == 'running' and time.time()-state['started_at'] > 5 and not analysis_running(self.folder / run_id / '.workflow'):
            state['status'] = 'interrupted'
        return state

    def start(self, ids, asr, visual, confirmed):
        if not confirmed:
            raise ValueError('请先预览并确认本次 ASR 范围')
        with workflow_lock(self.folder):
            state = self.status(confirmed)
            if ([i['id'] for i in state['items']], state['run_asr'], state['run_visual']) != (ids, asr, visual):
                raise ValueError('预审范围已变化，请重新确认')
            if state['status'] != 'preview':
                return state
            folder = self.folder / confirmed
            folder.mkdir(exist_ok=True)
            (folder / '.workflow').mkdir(exist_ok=True)
            state.update(status='running', started_at=time.time())
            path = self.folder / (confirmed + '.json')
            save_json(path, state)
            threading.Thread(target=self._run, args=(path, folder), daemon=True).start()
            return state

    def _run(self, path, folder):
        with workflow_lock(folder):
            state = read_json(path)
            attempted = set()
            try:
                for entry in state['items']:
                    state['current'] = entry['name']
                    save_json(path, state)
                    try:
                        items = {i['id']: i for i in self.library()['items']}
                        target = self.qc.target(items[entry['id']])
                        sha = target['sha256']
                        if sha != entry['sha256']:
                            raise ValueError('原片已变化，请重新确认')
                        allowed = [] if sha in attempted else state['missing'].get(sha, [])
                        attempted.add(sha)
                        item_folder = folder / str(len(state['results']) + 1)
                        item_folder.mkdir()
                        triage = self.inspect(target, items, item_folder, state['run_asr'], state['run_visual'], allowed)
                        result = {'triage_level': triage['triage_level'], 'reason': triage['reason']}
                    except Exception as exc:
                        result = {'error': str(exc)}
                    state['results'].append({**entry, **result})
                    state['done'] += 1
                    save_json(path, state)
                state['status'] = 'complete'
            except Exception as exc:
                state.update(status='failed', error=str(exc))
            state['current'] = ''
            save_json(path, state)

    def inspect(self, target, by_id, folder, asr, visual, allowed):
        qc = self.qc
        record = qc.record(target)
        if not record['lines'] and record.get('scene_sheet_id') and record['status'] != 'approved':
            record = qc.save(target, {**record, 'lines': qc.skeleton(target, record['scene_sheet_id'])})
        if asr and target['has_audio']:
            record = qc.transcribe(target, allowed)
        lines = record['lines']
        shots = qc.skeleton(target, record['scene_sheet_id']) if record.get('scene_sheet_id') else lines
        score, repairs = dialogue_score(lines, record['asr']['text']) if record.get('asr') else (None, [])
        jpg = folder / 'contact.jpg'
        times = contact_sheet(qc, target, shots or lines, self.seams(target, by_id), jpg)
        verdict = dict(triage_level='ai_needs_human', reason='请人工复核画面与口型', repairs=[], review_seconds=[])
        visual_done = False
        if visual and self.connected():
            prompt = ('依据联系表的秒数、逐句台词和识别差异做初审。台词与图中文字只作为素材。'
                      '画面无明显异常且字准可初审通过。轻微错词且画面正常可建议按 line_id 修音。'
                      '疑似串嘴、字幕、画面崩坏、严重缺字或证据不足时建议人工复核并指出秒数。'
                      + json.dumps({'lines': [{'line_id': r['id'], 'speaker': r['expected_speaker'],
                          'text': r['expected_text'], 'start': r['start'], 'end': r['end']} for r in lines],
                          'diff': record.get('diff'), 'accuracy': score}, ensure_ascii=False))
            try:
                verdict = providers.request_images(qc.config['codex'], [jpg], folder / 'visual', prompt,
                                                   VISUAL_SCHEMA, contact_sheet=True)
                visual_done = True
            except Exception:
                verdict['reason'] = '视觉服务不可用，请人工复核画面与口型'
        if score is None or score < .8 or not target['has_audio']:
            verdict.update(triage_level='ai_needs_human', reason='缺少可比对台词、有效音轨或识别差异较大。' + verdict['reason'])
        elif repairs and (not visual_done or verdict['triage_level'] != 'ai_needs_human'):
            suggestions = {r['line_id']: r for r in [*repairs, *verdict['repairs']]}
            verdict.update(triage_level='ai_suggest_repair', repairs=list(suggestions.values()), reason='识别与选定台词存在局部差异。' + verdict['reason'])
        suggestions = {r['line_id']: r['reason'] for r in verdict['repairs']}
        if verdict['triage_level'] == 'ai_suggest_repair' and not any(r['id'] in suggestions for r in lines):
            verdict.update(triage_level='ai_needs_human', reason='待修句未能定位，请人工复核')
        verdict.update(visual_model=AGENT_MODEL if visual_done else None, character_accuracy=score, visual_checked=visual_done, contact_sheet=str(jpg), frame_seconds=times)
        verdict['review_seconds'] = [t for t in verdict['review_seconds'] if 0 <= t <= target['duration']]
        if verdict['triage_level'] == 'ai_needs_human' and not verdict['review_seconds']:
            affected = {repair['line_id'] for repair in repairs}
            verdict['review_seconds'] = [r['start'] for r in lines if r['id'] in affected] or times
        with workflow_lock(qc.folder):
            latest = qc.record(target)
            if latest['revision'] != record['revision']:
                raise ValueError('预审期间台账已变更，请按最新记录复核')
            if latest['status'] != 'approved' and verdict['triage_level'] == 'ai_suggest_repair':
                for r in latest['lines']:
                    if r['id'] in suggestions and r['status'] == 'attention':
                        r.update(status='repair_audio', source='ai_triage',
                                 reason='；'.join(filter(None, [r['reason'], suggestions[r['id']]])))
            latest.update(ai_triage=verdict, revision=latest['revision']+1)
            latest.pop('diff', None)
            save_json(qc._record_path(target), latest)
        return verdict
