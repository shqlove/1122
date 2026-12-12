"""Aliyun timed ASR; original audio only, with durable results and no blind retries.

Protocol: https://help.aliyun.com/en/model-studio/fun-asr-realtime-websocket-api
Timestamps: https://help.aliyun.com/en/model-studio/fun-asr-server-events
"""
import json
import math
import os
from pathlib import Path
import re
import sys
import threading
import time
import uuid
if __package__:
    from .post_connection import connect, ConnectionFailed
    from .media_pipeline import CaptionLayout, command, save_json, sha256
else:
    from post_connection import connect, ConnectionFailed
    from media_pipeline import CaptionLayout, command, save_json, sha256

MODEL = 'fun-asr-realtime'


class ASRError(ValueError):
    """Safe provider/protocol diagnostics, with no auth headers or raw response."""


def credentials():
    path = Path.home() / '.dialogue-workbench' / 'aliyun-asr.json'
    cfg = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    key_file = path.with_suffix('.key')
    key = os.environ.get('DASHSCOPE_API_KEY') or (key_file.read_text(encoding='utf-8-sig').strip() if key_file.exists() else '') or cfg.get('api_key', '')
    region, workspace = cfg.get('region', 'beijing'), cfg.get('workspace_id', '')
    if region not in ('beijing', 'singapore') or (workspace and not re.fullmatch(r'[A-Za-z0-9-]+', workspace)):
        raise ValueError('阿里云地域或业务空间配置无效')
    host = (workspace + ('.cn-beijing.maas.aliyuncs.com' if region == 'beijing' else '.ap-southeast-1.maas.aliyuncs.com')
            if workspace else 'dashscope.aliyuncs.com' if region == 'beijing' else 'dashscope-intl.aliyuncs.com')
    if not key:
        raise ValueError('请先在工作台配置阿里云百炼语音识别密钥；不要把密钥发到聊天')
    return key, 'wss://' + host + '/api-ws/v1/inference'


def legacy_timed_cues(sentences, duration, max_chars=32):
    """Split on actual word boundaries, never divide time by character count."""
    cues = []
    def append(start, end, text):
        if (not isinstance(start, (int, float)) or not isinstance(end, (int, float)) or
                not all(math.isfinite(v) for v in (start, end)) or start < 0 or end <= start or
                end > duration * 1000 + 50 or (cues and start < cues[-1]['end_ms'])):
            raise ValueError('阿里云字幕时间戳无效、重叠或超出原片，不能自动发布')
        if not text.strip() or len(text) > max_chars or re.search(r'<[^>]*>|[{}\\]', text):
            raise ValueError('识别文字为空、含样式标记或过长，需要核对断句')
        cues.append({'start_ms': round(start), 'end_ms': round(min(end, duration * 1000)), 'text': text.strip()})
    for sentence in sorted(sentences, key=lambda s: s['begin_time']):
        text = sentence['text'].strip()
        if not text:
            continue
        if len(text) <= max_chars:
            append(sentence['begin_time'], sentence['end_time'], text)
            continue
        words = sentence.get('words') or []
        pieces = [(w['begin_time'], w['end_time'], w['text'] + (w.get('punctuation') or '')) for w in words]
        lexical = lambda value: re.sub(r'[^\w]', '', value)
        if not pieces or lexical(''.join(w[2] for w in pieces)) != lexical(text):
            raise ValueError('长句缺少完整逐词时间戳，不能按字数估算字幕时间')
        chunk, start, end = '', None, None
        previous_end = sentence['begin_time']
        for a, b, word in pieces:
            if (not isinstance(a, (int, float)) or not isinstance(b, (int, float)) or
                    not math.isfinite(a) or not math.isfinite(b) or a < previous_end or b <= a or
                    b > sentence['end_time']):
                raise ValueError('阿里云逐词时间戳无效或超出句子范围')
            previous_end = b
            if chunk and len(chunk + word) > max_chars:
                append(start, end, chunk); chunk, start = '', None
            if start is None:
                start = a
            chunk += word; end = b
            if chunk and chunk[-1] in '。！？!?；;':
                append(start, end, chunk); chunk, start = '', None
        if chunk:
            append(start, end, chunk)
    if not cues:
        raise ValueError('未识别到可用对白，不生成虚构字幕')
    return cues


SEGMENTATION = 'complete-sentences-v1'


def fitted_chunks(pieces, layout):
    """Split an overflowing sentence only at timed word boundaries."""
    start = 0
    while start < len(pieces):
        text = ''
        best_cut = None
        for index in range(start, len(pieces)):
            word = pieces[index][2]
            if not layout.fits(text + word):
                if best_cut is None:
                    raise ValueError('单个识别词已超出字幕画幅，缺少词内时间戳，请核对断句')
                end = best_cut[2]
                break
            text += word
            end = index + 1
            if end == len(pieces):
                break
            pause = pieces[end][0] - pieces[index][1]
            punctuation = word.rstrip().endswith(tuple('，,、；;：:'))
            # Prefer a clause break, then the longest pause, then the last fitting word.
            best_cut = max(best_cut or (False, 0, start), (punctuation, pause, end))
        yield pieces[start][0], pieces[end - 1][1], ''.join(p[2] for p in pieces[start:end])
        start = end


def timed_cues(sentences, duration, layout=None):
    """Keep complete sentences together whenever they fit the target frame."""
    cues = []
    boundaries = '。！？!?'
    def validate(start, end, text):
        if (not isinstance(start, (int, float)) or not isinstance(end, (int, float)) or
                not math.isfinite(start) or not math.isfinite(end) or start < 0 or end <= start or
                end > duration * 1000 + 50 or (cues and start < cues[-1]['end_ms'])):
            raise ValueError('阿里云字幕时间戳无效、重叠或超出原片，不能自动发布')
        if not text.strip() or re.search(r'<[^>]*>|[{}\\]', text):
            raise ValueError('识别文字为空或含样式标记，需要核对')
    def append(start, end, text):
        validate(start, end, text)
        cues.append({'start_ms': round(start), 'end_ms': round(min(end, duration * 1000)), 'text': text.strip()})

    def append_sentence(group):
        content = ''.join(p[2] for p in group)
        if layout is None or layout.fits(content):
            append(group[0][0], group[-1][1], content)
        else:
            for cue in fitted_chunks(group, layout):
                append(*cue)

    for sentence in sorted(sentences, key=lambda s: s['begin_time']):
        text = sentence['text'].strip()
        if not text:
            continue
        # A fitting single sentence needs no word timestamps.
        multiple = any(c in boundaries for c in text.rstrip(boundaries + '”’\"\''))
        if not multiple and (layout is None or layout.fits(text)):
            append(sentence['begin_time'], sentence['end_time'], text)
            continue
        if not multiple:
            validate(sentence['begin_time'], sentence['end_time'], text)
        words = sentence.get('words') or []
        pieces = [(w.get('begin_time'), w.get('end_time'), w['text'] + (w.get('punctuation') or '')) for w in words]
        normalize = lambda value: re.sub(r'\s+', '', value)
        if not pieces or normalize(''.join(w[2] for w in pieces)) != normalize(text):
            raise ValueError('语句缺少完整逐词时间戳，不能估算断句时间')
        if not multiple and ''.join(w[2] for w in pieces) != text:
            # Provider tokens may omit spaces. Keep the sentence's original spelling.
            offsets = [0] + [m.end() for m in re.finditer(r'\S', text)]
            pos = 0
            aligned = []
            for a, b, word in pieces:
                end = pos + len(normalize(word))
                aligned.append((a, b, text[offsets[pos]:offsets[end]]))
                pos = end
            pieces = aligned

        group = []
        previous_end = sentence['begin_time']
        for a, b, word in pieces:
            if (not isinstance(a, (int, float)) or not isinstance(b, (int, float)) or
                    not math.isfinite(a) or not math.isfinite(b) or a < previous_end or b <= a or
                    b > sentence['end_time']):
                raise ValueError('阿里云逐词时间戳无效或超出句子范围')
            previous_end = b
            if any(c in boundaries for c in word.rstrip(boundaries + '”’\"\'')):
                raise ValueError('词内含多个语句但缺少独立时间戳，请核对断句')
            group.append((a, b, word))
            if word.rstrip('”’\"\'').endswith(tuple(boundaries)):
                append_sentence(group)
                group = []
        if group:
            append_sentence(group)
    if not cues:
        raise ValueError('未识别到可用对白，不生成虚构字幕')
    return cues


def srt_text(cues):
    def stamp(ms):
        return f'{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}'
    return '\n\n'.join(f"{i}\n{stamp(c['start_ms'])} --> {stamp(c['end_ms'])}\n{c['text']}" for i, c in enumerate(cues, 1)) + '\n'


def stream_transcription(pcm, task_id, key, endpoint, duration, checkpoint):
    sys.path.insert(0, str(Path(__file__).parent / '.deps'))
    import websocket
    # Library trace logging is deliberately never enabled (it includes auth headers).
    report = getattr(checkpoint, 'progress', lambda **kw: None)
    ws, route = connect(key, endpoint, getattr(checkpoint, 'network', 'system'), report)
    stop, send_error = threading.Event(), []
    sender = None
    sentences = {}
    try:
        # Persist before the first write. From here on, any disconnect is ambiguous.
        report(status='submitting', stage='正在提交识别', route=route)
        ws.send(json.dumps({'header': {'action': 'run-task', 'task_id': task_id, 'streaming': 'duplex'},
            'payload': {'task_group': 'audio', 'task': 'asr', 'function': 'recognition', 'model': MODEL,
                        'parameters': {'format': 'pcm', 'sample_rate': 16000}, 'input': {}}}))
        report(stage='等待识别服务接收')
        deadline = time.monotonic() + duration + 120
        sent = [0]
        upload_done = False
        def send():
            try:
                with Path(pcm).open('rb') as f:
                    while not stop.is_set():
                        data = f.read(3200)
                        if not data:
                            break
                        ws.send_binary(data)
                        sent[0] += len(data)
                        if stop.wait(.1):
                            return
                if not stop.is_set():
                    ws.send(json.dumps({'header': {'action': 'finish-task', 'task_id': task_id, 'streaming': 'duplex'}, 'payload': {'input': {}}}))
            except Exception:
                send_error.append(True)
        ws.settimeout(5)
        while time.monotonic() < deadline:
            if sender and not sender.is_alive() and not send_error and not upload_done:
                report(stage='等待完整转写', sent_bytes=sent[0])
                upload_done = True
            if send_error:
                raise ASRError('音频传输中断，未自动重新提交识别')
            try:
                raw = ws.recv()
            except websocket.WebSocketTimeoutException:
                continue
            if not raw:
                raise ASRError('识别连接提前关闭，未取得完整结果')
            msg = json.loads(raw); header = msg.get('header', {})
            if header.get('task_id') != task_id:
                raise ASRError('阿里云返回的任务编号不匹配')
            event = header.get('event')
            if event == 'task-started':
                if sender:
                    raise ASRError('重复收到任务开始事件')
                report(stage='上传原声音轨', accepted=True)
                sender = threading.Thread(target=send, daemon=True); sender.start()
            elif event == 'result-generated':
                sentence = msg.get('payload', {}).get('output', {}).get('sentence', {})
                if sentence.get('sentence_end') is True and not sentence.get('heartbeat'):
                    if sentence.get('end_time') is None:
                        raise ASRError('识别结果缺少结束时间戳')
                    sentences[sentence.get('sentence_id', sentence['begin_time'])] = sentence
                    checkpoint(list(sentences.values()))
                    report(sent_bytes=sent[0], sentence_count=len(sentences))
            elif event == 'task-finished':
                if sender is None:
                    raise ASRError('识别任务尚未开始便结束，请核对')
                report(stage='收到完整转写', sent_bytes=sent[0])
                return list(sentences.values())
            elif event == 'task-failed':
                code = re.sub(r'[^A-Za-z0-9_.-]', '', str(header.get('error_code', 'unknown')))[:80]
                raise ASRError('阿里云识别失败：' + code + '；原任务ID已保存，未自动重试')
        raise ASRError('阿里云识别超时，未自动重试，服务端可能已计费')
    finally:
        stop.set()
        if sender:
            sender.join(timeout=2)
            report(sent_bytes=sent[0])
        ws.close()


class AliyunCaptions:
    def __init__(self, tools):
        self.tools = tools

    def captions(self, job, cfg, work, persist, *, recognize=False):
        record = job.get('aliyun', {})
        result_file = Path(record.get('result_path') or Path(work) / 'aliyun-transcript.json')
        if record.get('status') == 'complete':
            if sha256(result_file) != record.get('result_sha256'):
                raise ValueError('识别结果缓存已变化，请核对')
            result = json.loads(result_file.read_text(encoding='utf-8'))
            if result['source_sha256'] != job['sourceSha256']:
                raise ValueError('识别结果与原片不匹配')
            sentences = result['sentences']
        else:
            if not recognize:
                return None
            if record.get('task_id') and record.get('status') not in ('connecting', 'connection_failed'):
                raise ValueError('此前阿里云识别未完整结束，请核对原任务后明确重试；未自动重复计费')
            if record.get('task_id'):
                job.setdefault('aliyun_attempts', []).append(dict(record))
                job.pop('aliyun', None)
            key, endpoint = credentials()
            pcm = Path(work) / 'aliyun-input.pcm'
            command([self.tools['ffmpeg'], '-v', 'error', '-nostdin', '-y', '-i', job['source'],
                     '-map', '0:a:0', '-vn', '-ac', '1', '-ar', '16000', '-f', 's16le', pcm])
            task_id = uuid.uuid4().hex
            job['aliyun'] = {'task_id': task_id, 'model': MODEL, 'status': 'connecting', 'stage': '连接识别服务',
                             'source_sha256': job['sourceSha256'], 'started_at': time.time()}
            persist()
            def checkpoint(sentences):
                save_json(Path(work) / 'aliyun-partial.json', {'task_id': task_id, 'sentences': sentences})
            def progress(**changes):
                job['aliyun'].update(changes)
                persist()
            checkpoint.progress = progress
            checkpoint.network = cfg.get('asr_network', 'system')
            try:
                sentences = stream_transcription(pcm, task_id, key, endpoint, job['media']['duration'], checkpoint)
            except Exception as exc:
                safe = isinstance(exc, ConnectionFailed) and job['aliyun']['status'] == 'connecting'
                reason = str(exc) if isinstance(exc, (ASRError, ConnectionFailed)) else (
                    f'阿里云识别未取得完整结果（{type(exc).__name__}），请核对原任务，未自动重新上传')
                job['aliyun'].update(status='connection_failed' if safe else 'uncertain',
                                    error=reason, failed_at=time.time())
                persist()
                raise ASRError(reason) from None
            save_json(result_file, {'task_id': task_id, 'model': MODEL, 'source_sha256': job['sourceSha256'],
                                    'timestamp_type': 'provider_sentence_and_word_ms', 'sentences': sentences})
            job['aliyun'].update(status='complete', stage='转写已保存', result_sha256=sha256(result_file), result_path=str(result_file)); persist()
        style = cfg['captions']['style']
        duration = job['media']['duration']
        sentence_mode = cfg['captions'].get('segmentation') == SEGMENTATION
        if sentence_mode:
            cues = timed_cues(sentences, duration, CaptionLayout(job['media'], style))
        else:
            cues = legacy_timed_cues(sentences, duration, min(32, style['maxCharactersPerLine'] * style['maxLines']))
        output = Path(work) / 'aliyun.srt'
        content = srt_text(cues)
        if sentence_mode and output.exists():
            existing = output.read_text(encoding='utf-8')
            if existing != content and existing == srt_text(timed_cues(sentences, duration)):
                output = Path(work) / 'aliyun-layout.srt'
        if output.exists() and output.read_text(encoding='utf-8') != content:
            raise ValueError('已有阿里云字幕被修改，未覆盖，请另建字幕版本')
        output.write_text(content, encoding='utf-8')
        return output
