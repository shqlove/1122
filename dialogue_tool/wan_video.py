"""Wan 3.0 video generation on the Qianwen asynchronous video API."""
import json
import mimetypes
import os
import math
import re
import shutil
import tempfile
import time
import uuid
from pathlib import Path
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .aliyun_asr import NoRedirect, credentials
from .assets import AUDIO, IMAGES
from .providers import run
from .generation import _sha, download_folder
from .media import MediaError, probe
from .video_archive import archive_videos

MODEL = 'wan3.0-video'
BASE = 'https://maas.qianwenaiapi.com/api/v1'
CREATE = '/services/aigc/video-generation/video-synthesis'
RATIOS = ('adaptive', '21:9', '16:9', '4:3', '1:1', '3:4', '9:16')
# Published mainland list price, in fen per generated second.
RATES = {'480P': 30, '720P': 60, '1080P': 120}


class WanError(ValueError):
    def __init__(self, message, retryable=False, http_status=None):
        super().__init__(message)
        self.retryable = retryable
        self.http_status = http_status


def payload(config):
    prompt = config.get('common_prompt')
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 20000:
        raise ValueError('万相提示词须为 1–20000 个字符')
    params = {k: config.get(k) for k in ('resolution', 'ratio', 'duration')}
    if params['resolution'] not in RATES or params['ratio'] not in RATIOS:
        raise ValueError('万相分辨率或画幅无效')
    if type(params['duration']) is not int or not 2 <= params['duration'] <= 30:
        raise ValueError('万相时长须为 2–30 的整数秒')
    if type(config.get('prompt_extend')) is bool:
        params['prompt_extend'] = config['prompt_extend']
    return {'model': MODEL, 'input': {'prompt': prompt}, 'parameters': params}


def approval_card(config):
    return {'id': uuid.uuid4().hex, 'provider': 'wan', 'currency': 'CNY',
            'ceiling': RATES[config['resolution']] * config['duration'], 'warnings': []}


def prepare(service, config, request_id, source=None):
    body = payload(config)
    if not isinstance(request_id, str) or not re.fullmatch(r'[0-9a-f]{32}', request_id):
        raise ValueError('万相草稿请求编号无效')
    jid = 'wan-' + request_id
    folder = service.projects.root / jid
    cfg = {**body['parameters'], 'model': MODEL, 'provider': 'wan', 'global_prompt': body['input']['prompt']}
    requested = {**body['parameters'], 'model': MODEL, 'common_prompt': cfg['global_prompt']}
    try:
        existing = service.projects.get(jid)
    except ValueError:
        existing = None
    source_id = source['id'] if source else 'wan-text'
    if existing:
        if existing['video_job']['requested_config'] != requested or existing['video_job']['source_project_id'] != source_id:
            raise ValueError('该草稿编号已有其他参数')
        return jid
    card = approval_card(cfg)
    folder.mkdir(exist_ok=True)
    service.projects.save({'id': jid, 'directory': str(folder), 'name': '万相文生视频',
        'created_at': time.time(), 'phase': 'review', 'groups': [],
        'video_job': {'batch_id': jid, 'source_project_id': source_id, 'source_project_name': source['name'] if source else '万相文生视频',
                      'source_group_id': jid, 'group_number': 1, 'part': 1, 'part_count': 1,
                      'requested_config': requested, 'voice_source': None},
        'queue_state': {'phase': 'awaiting_approval'}, 'generation': {**cfg, 'pending_approval': card}})
    return jid


def _key_path():
    return Path.home() / '.dialogue-workbench' / 'wan-video-api-key.txt'


def _local_key(config):
    dedicated = _key_path()
    if dedicated.exists():
        return '万相专用文件', dedicated.read_text(encoding='utf-8-sig').strip()
    if os.environ.get('DASHSCOPE_API_KEY'):
        return '环境变量 DASHSCOPE_API_KEY', os.environ['DASHSCOPE_API_KEY'].strip()
    key = (credentials(config)[0] or '').strip()
    return ('本机阿里云配置' if key else '未配置'), key


def api_key(config):
    source, key = _local_key(config)
    if source == '万相专用文件' and (not key or any(ch.isspace() for ch in key)):
        raise WanError('请在万相专用文件 wan-video-api-key.txt 中保存一行完整的 API Key')
    if not key:
        raise WanError('请设置 DASHSCOPE_API_KEY 或运行“配置阿里云语音识别.bat”配置本机百炼 Key，然后重新确认费用')
    return key


def _valid_key(key):
    return isinstance(key, str) and bool(re.fullmatch(r'sk-[A-Za-z0-9_-]+', key))


def key_status(config):
    source, key = _local_key(config)
    return {'source': source, 'valid': _valid_key(key)}


def save_key(key):
    key = key.strip() if isinstance(key, str) else ''
    if not _valid_key(key):
        raise WanError('请填写以 sk- 开头的完整百炼 API Key')
    path = _key_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as output:
            output.write(key)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def request(key, path, body=None):
    headers = {'Authorization': 'Bearer ' + key}
    if body is not None:
        headers.update({'X-DashScope-Async': 'enable', 'Content-Type': 'application/json'})
        if any(m['url'].startswith('oss://') for m in body.get('input', {}).get('media', [])):
            headers['X-DashScope-OssResourceResolve'] = 'enable'
    req = Request(BASE + path, headers=headers, data=json.dumps(body).encode() if body is not None else None)
    try:
        with build_opener(NoRedirect()).open(req, timeout=60) as response:
            return json.load(response)
    except HTTPError as exc:
        try:
            detail = json.loads(exc.read(16384))
            message = str(detail.get('message') or detail.get('code') or '')[:400].replace(key, '***')
        except (ValueError, AttributeError, OSError, HTTPException):
            message = ''
        raise WanError(f'千问接口 HTTP {exc.code} {message}', exc.code in (408, 429) or exc.code >= 500, exc.code) from None
    except ValueError as exc:
        raise WanError('千问接口返回了无效 JSON', True) from exc
    except (OSError, HTTPException) as exc:
        raise WanError('连接千问视频接口失败', True) from exc


def upload_media(key, file_path, content_type=None):
    path = Path(file_path)
    policy = request(key, '/uploads?action=getPolicy&model=' + MODEL)
    data = policy.get('data') if isinstance(policy, dict) else None
    fields = {'OSSAccessKeyId': 'oss_access_key_id', 'policy': 'policy', 'Signature': 'signature',
              'x-oss-object-acl': 'x_oss_object_acl', 'x-oss-forbid-overwrite': 'x_oss_forbid_overwrite'}
    if not isinstance(data, dict) or not all(isinstance(data.get(k), str) and data[k]
            for k in (*fields.values(), 'upload_host', 'upload_dir')):
        raise WanError('千问临时上传策略不完整')
    host = urlsplit(data['upload_host'])
    if (host.scheme != 'https' or host.username is not None or host.password is not None
            or not any(host.hostname == d or (host.hostname or '').endswith('.' + d)
                       for d in ('aliyuncs.com', 'qianwenaiapi.com'))):
        raise WanError('临时上传地址须为千问或阿里云官方 HTTPS 域名')
    # Unique even when both roles use the same clip and the policy forbids overwrite.
    filename = uuid.uuid4().hex + path.suffix.lower()
    object_key = data['upload_dir'].rstrip('/') + '/' + filename
    fields = {name: data[k] for name, k in fields.items()}
    fields.update(key=object_key, success_action_status='200')
    boundary = uuid.uuid4().hex
    parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
             for name, value in fields.items()]
    mime = content_type or mimetypes.guess_type(filename)[0] or 'application/octet-stream'
    parts.extend([f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\nContent-Type: {mime}\r\n\r\n'.encode(),
                  path.read_bytes(), f'\r\n--{boundary}--\r\n'.encode()])
    req = Request(data['upload_host'], data=b''.join(parts),
                  headers={'Content-Type': 'multipart/form-data; boundary=' + boundary})
    try:
        with build_opener(NoRedirect()).open(req, timeout=120) as response:
            if response.status not in (200, 204):
                raise WanError(f'临时素材上传失败（HTTP {response.status}）')
    except (OSError, HTTPException) as exc:
        raise WanError('临时素材上传失败，请重新确认费用后重试') from exc
    return 'oss://' + object_key


def validate_audio_lengths(files, config, *, audio_cache=None):
    durations = []
    for ref, path in files:
        if ref['type'] != 'audio':
            continue
        # Only cache after validate_references has checked SHA-256. Converted
        # audio always goes through an independent probe before upload.
        key = (ref.get('sha256'), path.suffix.lower())
        if audio_cache is not None and key in audio_cache:
            durations.append((ref['role'], audio_cache[key]))
            continue
        info = probe(path, config['ffprobe'])
        seconds = float(info.get('format', {}).get('duration', 0))
        if not math.isfinite(seconds) or seconds <= 0 or not any(s.get('codec_type') == 'audio' for s in info['streams']):
            raise WanError(f"{ref['role']}参考音频无有效音轨或时长")
        if audio_cache is not None:
            audio_cache[key] = seconds
        durations.append((ref['role'], seconds))
    total = math.fsum(d for _, d in durations)
    if total > 15:
        detail = '、'.join(f'{role} {d:.3f} 秒' for role, d in durations)
        raise WanError(f'参考音频{detail}，合计 {total:.3f} 秒，超过 15 秒。请压缩音频时长或取消勾选配角音色')


def validate_references(refs, config, *, audio_cache=None):
    ordered = [r for kind in ('image', 'audio') for r in refs if r['type'] == kind]
    audio_count = sum(r['type'] == 'audio' for r in ordered)
    if len(ordered) != len(refs) or audio_count > 5 or len(refs) - audio_count > 10:
        raise WanError('万相最多支持 10 张参考图片与 5 段参考音频')
    for ref in ordered:
        path = Path(ref['path'])
        audio = ref['type'] == 'audio'
        limit = 15 if audio else 20
        if path.suffix.lower() not in (AUDIO if audio else IMAGES):
            raise WanError(f"{ref['role']}参考文件格式无效")
        if not path.is_file() or not 0 < path.stat().st_size <= limit * 1024**2:
            raise WanError(f"{ref['role']}参考文件缺失、为空或超过 {limit} MiB")
        if _sha(path) != ref['sha256']:
            raise WanError(f"{ref['role']}冻结文件 SHA-256 已变化")
    validate_audio_lengths([(r, Path(r['path'])) for r in ordered], config, audio_cache=audio_cache)
    return ordered


def prepare_media(key, refs, config):
    ordered = validate_references(refs, config)
    with tempfile.TemporaryDirectory() as directory:
        files = []
        for index, ref in enumerate(ordered):
            source = Path(ref['path'])
            path = Path(directory) / (str(index) + source.suffix.lower())
            shutil.copyfile(source, path)
            if _sha(path) != ref['sha256']:
                raise WanError('冻结文件在上传准备期间发生变化')
            if ref['type'] == 'audio' and path.suffix not in ('.mp3', '.wav'):
                wav = path.with_suffix('.wav')
                result = run([config['ffmpeg'], '-nostdin', '-v', 'error', '-i', path, '-map', '0:a:0',
                              '-ac', '1', '-ar', '48000', '-c:a', 'pcm_s16le', wav])
                if result.returncode or not 0 < wav.stat().st_size <= 15 * 1024**2:
                    raise WanError('参考音频转 WAV 失败或超过 15 MiB')
                path = wav
            files.append((ref, path))
        # Codec delay/padding can change the decoded duration at the 15 s boundary.
        if any(path.suffix != Path(ref['path']).suffix.lower() for ref, path in files):
            validate_audio_lengths(files, config)
        return [{'type': 'reference_' + ref['type'], 'url': upload_media(key, path)} for ref, path in files]


def response_output(result):
    output = result.get('output') if isinstance(result, dict) else None
    if not isinstance(output, dict):
        raise WanError('千问接口响应缺少有效的 output', True)
    return output


def frozen_bindings(job):
    cfg = job['generation']
    refs = cfg.get('role_bindings', [])
    meta = job['video_job']
    if meta.get('scene_sheet_id'):
        # A missing/truncated list must never silently turn a scene into a text job.
        expected = ['图片1', '图片2', '图片3', '音频1'] + (['音频2'] if cfg['include_b_audio'] else [])
        if ([r['token'] for r in refs] != expected or
                {r['role']: r['sha256'] for r in refs} != meta['reference_sha256'] or
                any(not Path(r['path']).resolve().is_relative_to(Path(job['directory']).resolve()) for r in refs)):
            raise WanError('制作单冻结素材与任务快照不一致，请重新核对')
    return refs


def submit(service, job, card_id, ceiling):
    cfg = job['generation']
    card = cfg.get('pending_approval') or {}
    if not card or cfg.get('tasks') or card.get('id') != card_id or card.get('ceiling') != ceiling:
        raise WanError('费用卡已失效，请查看原任务')
    key = api_key(service.config)
    body = payload(job['video_job']['requested_config'])
    refs = frozen_bindings(job)
    if ceiling != RATES[body['parameters']['resolution']] * body['parameters']['duration']:
        raise WanError('费用卡与生成参数不一致')
    if refs:
        body['input']['media'] = prepare_media(key, refs, service.config)
    jid = job['id']
    task = {'group_id': jid, 'submit_id': uuid.uuid4().hex, 'status': 'submitting',
            'request_snapshot': {'parameters': {'model': MODEL, **body['parameters']},
                                 'bound_prompt': body['input']['prompt'], 'role_bindings': refs,
                                 'approved_fee_fen': ceiling}}
    meta = job['video_job']
    if meta.get('scene_sheet_id'):
        task.update(source_group_id=meta['source_group_id'], segment={'index': meta['part'], 'count': meta['part_count']})
    cfg.update(tasks={jid: task}, submitted_at=time.time())
    del cfg['pending_approval']
    service.projects.save(job)
    try:
        task_id = response_output(request(key, CREATE, body)).get('task_id')
        if not isinstance(task_id, str) or not task_id.strip():
            raise WanError('千问未返回平台任务 ID')
        task.update(task_id=task_id, status='submitted')
    except Exception as exc:
        if isinstance(exc, WanError) and exc.http_status in (400, 401, 403, 404, 413, 422, 429):
            task.update(status='failed', error=str(exc))
        else:
            task.update(status='requires_manual_review', error=f'{exc}。请在千问控制台核对提交记录。')
        raise WanError(task['error']) from exc
    finally:
        service.projects.save(job)


def query(service, job):
    task = job['generation']['tasks'][job['id']]
    task_id = task.get('task_id')
    if not task_id:
        raise WanError('缺少平台任务 ID，请在千问控制台核对原提交')
    result = request(api_key(service.config), '/tasks/' + quote(task_id, safe=''))
    output = response_output(result)
    if output.get('task_id') != task_id:
        raise WanError('查询返回的万相任务编号不匹配')
    status = output.get('task_status')
    if status in ('RUNNING', 'PENDING'):
        task['status'] = 'running'
    elif status == 'SUCCEEDED' and urlsplit(output.get('video_url') or '').scheme == 'https':
        task.update(status='completed', video_url=output['video_url'])
    else:
        task.update(status={'FAILED': 'failed', 'CANCELED': 'canceled'}.get(status, 'requires_manual_review'),
                    error=output.get('message') or output.get('code') or f'万相任务状态 {status}，请核对平台记录')
    service.projects.save(job)


class HttpsVideoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).scheme != 'https':
            raise WanError('万相下载链接重定向到非 HTTPS 地址', True)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_video(url):
    if urlsplit(url).scheme != 'https':
        raise WanError('万相下载链接须为 HTTPS', True)
    return build_opener(HttpsVideoRedirect()).open(url, timeout=120)


def download(service, job):
    cfg = job['generation']
    task = cfg['tasks'][job['id']]
    if task['status'] != 'downloaded':
        folder = download_folder(job, task)
        folder.mkdir(parents=True, exist_ok=True)
        partial = folder / 'video.partial'
        target = folder / 'video.mp4'
        try:
            with open_video(task['video_url']) as response, partial.open('wb') as output:
                shutil.copyfileobj(response, output)
            info = probe(partial, service.config.get('ffprobe'))
            duration = float(info.get('format', {}).get('duration', 0))
            if (not math.isfinite(duration) or abs(duration - cfg['duration']) > max(1, cfg['duration'] * 0.1) or
                    not any(s.get('codec_type') == 'video' and (s.get('width') or 0) > 0 and (s.get('height') or 0) > 0 for s in info.get('streams', []))):
                raise WanError('万相成片时长或视频轨道异常')
            needs_audio = (job['video_job'].get('scene_sheet_id') and not cfg.get('mute_audio')) or any(
                r['type'] == 'audio' for r in task.get('request_snapshot', {}).get('role_bindings', []))
            if needs_audio and not any(s.get('codec_type') == 'audio' and (s.get('channels') or 0) > 0
                                       and int(s.get('sample_rate') or 0) > 0 for s in info.get('streams', [])):
                raise WanError('万相成片缺少有效音轨')
            checksum = _sha(partial)
            partial.replace(target)
        except (OSError, HTTPException, MediaError) as exc:
            raise WanError('万相视频下载失败，请按原任务查询并重试下载', True) from exc
        finally:
            partial.unlink(missing_ok=True)
        task.update(status='downloaded', output=str(target), sha256=checksum, media_info={'duration': duration})
        task.pop('video_url', None)
        service.projects.save(job)
    archive_videos(job, cfg, service.config.get('video_archive'))
    service.projects.save(job)

