"""Explicitly quoted, resumable IndexTTS replacement of a single dialogue window."""
import hashlib
import json
import math
import re
import tempfile
import time
import uuid
from decimal import Decimal
from pathlib import Path
from urllib.parse import quote

from . import speech
from .assets import catalog
from .media import probe
from .project_run import workflow_lock
from .projects import file_digest
from .providers import ProviderError, run
from .scene_qc import window
from .scene_sheet import SceneSheets
from .workbench import read_json, save_json


def ffmpeg(config, args):
    result = run([config['ffmpeg'], '-nostdin', '-v', 'error', '-n', *map(str, args)], 600)
    if result.returncode:
        raise ValueError('本地音轨处理失败：' + result.stderr[-500:])


def _audio_analysis(config, source, filters):
    # Both detection filters report their measurements at info level on stderr.
    try:
        result = run([config['ffmpeg'], '-nostdin', '-hide_banner', '-nostats', '-v', 'info',
                      '-i', source, '-map', '0:a:0', '-af', filters, '-f', 'null', '-'], 600)
    except ProviderError:
        return ''
    return result.stderr if result.returncode == 0 else ''


def _speech_bounds(log, duration):
    left, right = 0., duration
    events = re.findall(r'silence_(start|end):\s*([-+.\deE]+)', log)
    pending = None
    # Some FFmpeg versions leave the final interval open at EOF.
    for event, timestamp in [*events, ('end', duration)]:
        if event == 'start':
            pending = float(timestamp)
        elif pending is not None:
            end = float(timestamp)
            if pending <= .01:
                left = end
            if end >= duration - .00001:
                right = pending
            pending = None
    if left >= right:
        return 0., duration
    return max(0., left - .025), min(duration, right + .025)


def _mean_volume(config, source, filters):
    log = _audio_analysis(config, source, filters + ',volumedetect')
    match = re.search(r'mean_volume:\s*(-?\d+(?:\.\d+)?) dB', log)
    return float(match[1]) if match else None


def replace_audio(config, target, raw, start, end, output):
    return replace_windows(config, target, [(start, end, raw)], output)[0]


def _fit_window(config, target, raw, start, end, rate, layout, aligned, tmp):
    duration = end - start
    raw_duration = speech.audio_duration(raw, config)
    log = _audio_analysis(config, raw, 'silencedetect=noise=-35dB:d=0.05')
    left, right = _speech_bounds(log, raw_duration)
    voice, trimmed_duration = raw, raw_duration
    if left > 0 or right < raw_duration:
        voice = Path(tmp) / 'trimmed.wav'
        ffmpeg(config, ['-i', raw, '-af', f'atrim=start={left}:end={right}', '-c:a', 'pcm_f32le', voice])
        trimmed_duration = speech.audio_duration(voice, config)
    factor = trimmed_duration / duration
    if not .65 <= factor <= 1.55:
        raise ValueError(f'修音倍率 {factor:.3f} 超出 0.65–1.55，请调整起止秒或语速后重新报价')

    original_db = _mean_volume(config, target['path'], f'{aligned},atrim=start={start}:end={end}')
    voice_db = _mean_volume(config, voice, f'aformat=channel_layouts={layout}')
    gain = ''
    if original_db is not None and voice_db is not None and min(original_db, voice_db) > -45:
        gain = f'volume={max(-6., min(6., original_db - voice_db)):.2f}dB,'
    fitted = Path(tmp) / 'tempo.wav'
    ffmpeg(config, ['-i', voice, '-af', f'atempo={factor:.12g}', '-ar', rate, '-c:a', 'pcm_s24le', fitted])
    # atempo is frame based. Correct its small residual over the whole line before mixing.
    adjusted_rate = round(rate * speech.audio_duration(fitted, config) / duration)
    fade = min(.03, duration / 2)
    return fitted, factor, (f'asetrate={adjusted_rate},aresample={rate},aformat=channel_layouts={layout},{gain}'
                            f'afade=t=in:st=0:d={fade},afade=t=out:st={duration-fade}:d={fade},'
                            f'atrim=end_sample={round(duration*rate)},adelay={round(start*rate)}S:all=1')


def replace_windows(config, target, windows, output):
    """Fit individual voices locally, then mux the parent video and mixed audio exactly once."""
    info = probe(Path(target['path']), config['ffprobe'])
    audio = next(s for s in info['streams'] if s['codec_type'] == 'audio')
    rate = int(audio['sample_rate'])
    layout = audio.get('channel_layout') or f"{audio['channels']}c"
    offset = max(0, float(audio.get('start_time', 0)) - float(info['format'].get('start_time', 0)))
    aligned = f'asetpts=PTS-STARTPTS,adelay={round(offset*rate)}S:all=1,apad=whole_dur={windows[-1][1]}'
    count = len(windows)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        filters = [f'[0:a:0]{aligned},asplit={count+1}' + ''.join(f'[src{i}]' for i in range(count+1))]
        inputs, factors = [], []
        fade_in = ''
        for i, (start, end, raw) in enumerate(windows):
            folder = Path(tmp) / str(i)
            folder.mkdir()
            fitted, factor, voice = _fit_window(config, target, raw, start, end, rate, layout, aligned, folder)
            inputs.extend(['-i', fitted])
            factors.append(factor)
            fade = min(.03, (end-start)/2)
            filters.extend([f'[src{i}]{fade_in}afade=t=out:st={start}:d={fade}[keep{i}]',
                            f'[{i+1}:a:0]{voice}[voice{i}]'])
            fade_in = f'afade=t=in:st={end-fade}:d={fade},'
        filters.append(f'[src{count}]' + fade_in.rstrip(',') + f'[keep{count}]')
        tracks = ''.join(f'[keep{i}]' for i in range(count+1)) + ''.join(f'[voice{i}]' for i in range(count))
        filters.append(tracks + f'amix=inputs={2*count+1}:normalize=0:duration=first[mix]')
        mixed = Path(tmp) / 'mixed.mp4'
        # Match direct s16 PCM decoding of floating-point sources (e.g. H3 AAC).
        # An intermediate 24-bit ALAC conversion rounds differently outside the window.
        sample_fmt = ['-sample_fmt', 's16p'] if audio.get('sample_fmt') in ('flt', 'fltp', 'dbl', 'dblp') else []
        ffmpeg(config, ['-i', target['path'], *inputs, '-filter_complex', ';'.join(filters),
                        '-map', '0:v:0', '-map', '[mix]', '-c:v', 'copy', '-c:a', 'alac', *sample_fmt,
                        '-movflags', '+faststart', mixed])
        mixed.replace(output)
    return factors


def make_preview(original, config):
    # WebView playback uses AAC. The postproduction bridge receives the lossless master.
    preview = original.with_name(original.stem + '_preview.mp4')
    if not preview.exists():
        with tempfile.TemporaryDirectory(dir=original.parent) as tmp:
            output = Path(tmp) / 'preview.mp4'
            ffmpeg(config, ['-i', original, '-map', '0:v:0', '-map', '0:a:0', '-c:v', 'copy',
                            '-c:a', 'aac', '-b:a', '192k', '-movflags', '+faststart', output])
            output.replace(preview)
    return preview


def fingerprint(plan):
    return hashlib.sha256(json.dumps(plan, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()).hexdigest()


class AudioRepair:
    def __init__(self, qc, resolve):
        self.qc = qc
        self.resolve = resolve
        self.config = qc.config
        self.folder = qc.folder / 'quotes'

    def _reference(self, target, ref, folder):
        if ref.get('kind') == 'window':
            start, end = window(ref['ref_start'], ref['ref_end'], target['duration'])
            if not 2 <= end - start <= 15:
                raise ValueError('干净参考窗须为 2–15 秒')
            path = folder / 'reference.wav'
            ffmpeg(self.config, ['-ss', start, '-i', target['path'], '-t', end-start, '-map', '0:a:0',
                                 '-ac', 1, '-ar', 24000, '-c:a', 'pcm_s16le', path])
            return path, file_digest(path)
        slot = ref.get('slot')
        if ref.get('kind') != 'sheet' or slot not in ('a_audio', 'b_audio'):
            raise ValueError('请选择制作单参考音色或干净时间窗')
        store = SceneSheets(self.qc.root)
        sheet_id = self.qc.record(target)['scene_sheet_id']
        if not sheet_id:
            raise ValueError('请先关联制作单并保存')
        sheet = store.at_revision(sheet_id, target.get('sheet_revision'))
        sha = sheet['assets'].get(slot)
        asset = next((a for a in catalog(store.assets) if a['asset_id'] == sha and a['kind'] == 'audio'), None)
        if not asset or file_digest(Path(asset['path'])) != sha:
            raise ValueError('制作单参考音缺失或已变化')
        path = Path(asset['path'])
        if path.suffix.lower() == '.aac':
            wav = folder / 'reference.wav'
            ffmpeg(self.config, ['-i', path, '-map', '0:a:0', '-ac', 1, '-ar', 24000, '-c:a', 'pcm_s16le', wav])
            return wav, file_digest(wav)
        return path, sha

    def _plan(self, target, folder, start, end, text, ref_source, emotion='', model=None, speed=None):
        if model not in (None, 'indextts2', 'indextts2.5'):
            raise ValueError('请选择有效的 IndexTTS 修音模型')
        if speed is not None and (type(speed) not in (int, float) or not 0.5 <= speed <= 2.0):
            raise ValueError('原生语速须为 0.5–2.0 之间的有限数值')
        if not target['has_audio']:
            raise ValueError('原片没有可替换的音轨')
        window(start, end, target['duration'])
        if not isinstance(text, str) or not isinstance(emotion, str) or not isinstance(ref_source, dict):
            raise ValueError('请核对台词、情绪和参考音')
        text = text.strip()
        count = sum(ch.isalpha() or ch.isdecimal() for ch in text)
        if not count or len(text) > 2000:
            raise ValueError('请填写含文字且不超过 2000 字的替换台词')
        folder.mkdir(parents=True)
        path, sha = self._reference(target, ref_source, folder)
        plan = {'target_id': target['id'], 'sha256': target['sha256'], 'start': start, 'end': end, 'text': text,
                'billable_characters': count, 'source_path': str(path), 'source_sha256': sha,
                'ref_source': ref_source, 'emotion_description': emotion.strip()}
        if model is not None:
            plan['model'] = model
        if speed is not None:
            plan['speed'] = float(speed)
        return plan

    def quote(self, target_id, start, end, text, ref_source, emotion='', model=None, speed=None):
        folder = self.folder / uuid.uuid4().hex
        plan = self._plan(self.resolve(target_id), folder, start, end, text, ref_source, emotion, model, speed)
        client = speech.SpeechClient(self.config)
        cost = speech.estimate(plan, client.request('GET', 'pricing'))
        plan['credits'] = cost
        key = folder.name + '-' + fingerprint(plan)
        save_json(folder / 'quote.json', {'plan': plan, 'quote_id': key})
        return {'quote_id': key, 'credits': cost}

    def pending(self, target):
        result = []
        for path in self.folder.glob('*/quote.json'):
            rec = read_json(path)
            plan = rec['plan']
            if (plan['target_id'], plan['sha256']) == (target['id'], target['sha256']) and rec.get('request_id') and not rec.get('output_id'):
                result.append({k: plan[k] for k in ('credits', 'text', 'start', 'end')} | {'quote_id': rec['quote_id']})
        return result

    def apply(self, quote_id, approved_ceiling):
        if not isinstance(quote_id, str) or not re.fullmatch('[0-9a-f]{32}-[0-9a-f]{64}', quote_id):
            raise ValueError('报价编号无效，请重新报价')
        key, digest = quote_id.split('-')
        folder = self.folder / key
        with workflow_lock(folder):
            record_path = folder / 'quote.json'
            record = read_json(record_path)
            plan = record['plan']
            if record['quote_id'] != quote_id or fingerprint(plan) != digest:
                raise ValueError('报价指纹已变化，请重新报价')
            if type(approved_ceiling) not in (int, float) or not math.isfinite(approved_ceiling) or approved_ceiling != plan['credits']:
                raise ValueError('须确认本次精确积分报价')
            target = self.resolve(plan['target_id'])
            if target['sha256'] != plan['sha256']:
                raise ValueError('原片已变化，请重新报价')
            if record.get('output_id'):
                return self.resolve(record['output_id'])
            raw = folder / 'original.wav'
            if not raw.exists():
                self._generate(plan, record, record_path, raw)
            out = self.qc.version_path(target, 'repair', key)
            if not out.exists():
                replace_audio(self.config, target, raw, plan['start'], plan['end'], out)
            item = self.qc.derivative(target, out, 'repair', key, '局部修音', source_tool='indextts',
                                      start=plan['start'], end=plan['end'], text=plan['text'], request_id=record['request_id'],
                                      preview_path=str(make_preview(out, self.config)))
            record['output_id'] = item['id']
            save_json(record_path, record)
            return item

    def batch_quote(self, target_id, items):
        if not isinstance(items, list) or not 1 <= len(items) <= 20:
            raise ValueError('每批修音请选择 1–20 句')
        target = self.resolve(target_id)
        for item in items:
            window(item['start'], item['end'], target['duration'])
        items = sorted(items, key=lambda i: i['start'])
        if any(a['end'] > b['start'] for a,b in zip(items, items[1:])):
            raise ValueError('修音时间窗不能重叠')
        key = uuid.uuid4().hex
        folder = self.qc.folder / 'batch-quotes' / key
        lines = [self._plan(target, folder / str(i), item['start'], item['end'], item['text'], item['ref_source'],
                            item.get('emotion', ''), item.get('model', 'indextts2'), item.get('speed', 1.2))
                 for i,item in enumerate(items)]
        pricing = speech.SpeechClient(self.config).request('GET', 'pricing')
        for line in lines:
            line['credits'] = speech.estimate(line, pricing)
        total = float(sum(Decimal(str(line['credits'])) for line in lines))
        plan = dict(target_id=target_id, sha256=target['sha256'], items=lines, total_credits=total)
        quote_id = key + '-' + fingerprint(plan)
        save_json(folder / 'quote.json', {'batch_quote_id': quote_id, 'plan': plan})
        return {'batch_quote_id': quote_id, 'total_credits': total,
                'items': [{k: line[k] for k in ('start','end','text','credits','ref_source','model','speed')} for line in lines]}

    def pending_batches(self, target):
        pending = []
        for path in (self.qc.folder / 'batch-quotes').glob('*/quote.json'):
            record = read_json(path)
            plan = record['plan']
            if (record.get('approved') and not record.get('output_id') and
                    (plan['target_id'], plan['sha256']) == (target['id'], target['sha256'])):
                pending.append({'batch_quote_id': record['batch_quote_id'], 'total_credits': plan['total_credits'],
                                'total': len(plan['items']), 'done': record.get('done', 0)})
        return pending

    def batch_apply(self, batch_quote_id, approved_ceiling):
        if not isinstance(batch_quote_id, str) or not re.fullmatch('[0-9a-f]{32}-[0-9a-f]{64}', batch_quote_id):
            raise ValueError('批量报价编号无效')
        key, digest = batch_quote_id.split('-')
        folder = self.qc.folder / 'batch-quotes' / key
        with workflow_lock(folder):
            path = folder / 'quote.json'
            record = read_json(path)
            plan = record['plan']
            if record['batch_quote_id'] != batch_quote_id or fingerprint(plan) != digest:
                raise ValueError('批量报价指纹已变化，请重新报价')
            if type(approved_ceiling) not in (int, float) or approved_ceiling != plan['total_credits']:
                raise ValueError('须确认本批精确总积分')
            target = self.resolve(plan['target_id'])
            if target['sha256'] != plan['sha256']:
                raise ValueError('原片已变化，请重新报价')
            if record.get('output_id'):
                return self.resolve(record['output_id'])
            pending = []
            for i,line in enumerate(plan['items']):
                raw = folder / str(i) / 'original.wav'
                progress = raw.with_name('task.json')
                task = read_json(progress) if progress.exists() else {}
                if not raw.exists() and task.get('request_id') and not task.get('task_id'):
                    raise ValueError(f"第 {i+1} 句的提交回执未返回，请按原请求 {task['request_id']} 核对平台任务；已暂停提交")
                pending.append((line, raw, progress, task))
            new_lines = [line for line,raw,_,task in pending if not raw.exists() and not task.get('request_id')]
            pricing = speech.SpeechClient(self.config).request('GET', 'pricing') if new_lines else None
            for line in new_lines:
                if speech.estimate(line, pricing) > line['credits'] or file_digest(Path(line['source_path'])) != line['source_sha256']:
                    raise ValueError('价格或参考音已变化，请重新报价')
            record['approved'] = True
            save_json(path, record)
            windows = []
            for i,(line, raw, progress, task) in enumerate(pending):
                if not raw.exists():
                    self._generate(line, task, progress, raw, pricing)
                windows.append((line['start'], line['end'], raw))
                record['done'] = i + 1
                save_json(path, record)
            out = self.qc.version_path(target, 'repair', key)
            if not out.exists():
                replace_windows(self.config, target, windows, out)
            item = self.qc.derivative(target, out, 'repair', key, '批量局部修音', source_tool='indextts',
                                      batch_quote_id=batch_quote_id, preview_path=str(make_preview(out, self.config)),
                                      windows=[{k: line[k] for k in ('start','end','text')} for line in plan['items']])
            record['output_id'] = item['id']
            save_json(path, record)
            return item

    def _generate(self, plan, record, path, raw, pricing=None):
        client = speech.SpeechClient(self.config)
        if not record.get('task_id'):
            if not record.get('request_id'):
                if speech.estimate(plan, pricing or client.request('GET', 'pricing')) > plan['credits']:
                    raise ValueError('最新积分已超出报价，请重新报价')
                asset = speech.upload_reference(client, plan, self.config)
                body = {'text': plan['text'], 'voice': {'source': 'asset', 'asset_id': asset},
                        'language': 'ZH', 'speed': plan.get('speed', 1.), 'auto_emotion': False, 'save_voice': False}
                if 'model' in plan:
                    body['model'] = plan['model']
                if plan['emotion_description']:
                    body['emotion_description'] = plan['emotion_description']
                record.update(request_id=str(uuid.uuid4()), body=body)
                save_json(path, record)
            response = client.request('POST', 'speech/jobs', record['body'], record['request_id'])
            if not response.get('task_id'):
                raise ValueError('提交状态待核对，请继续原报价')
            record['task_id'] = response['task_id']
            save_json(path, record)
        until = time.monotonic() + 120
        while True:
            task = client.request('GET', 'speech/jobs/' + quote(record['task_id'], safe='')).get('task', {})
            if task.get('task_id') != record['task_id']:
                raise ValueError('返回的配音编号不符，请继续原报价')
            if task.get('status') == 'succeeded':
                speech.download_audio(task['output_url'], raw, self.config)
                return
            if task.get('status') not in ('queued', 'generating'):
                raise ValueError('配音任务未成功，请核对平台记录')
            if time.monotonic() >= until:
                raise ValueError('配音仍在生成，请稍后继续原报价')
            time.sleep(2)
