"""Explicit-batch local postproduction shared by the workbench and CLI. No watchers or video generation."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager
from fractions import Fraction
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import time

if __package__:
    from .chatcut_bridge import ChatCut
    from .aliyun_bridge import AliyunCaptions, SEGMENTATION
    from .media_pipeline import (CaptionOverflow, alignment, extract_voice, inspect, parse_srt, publish, quality_check,
                                render, save_json, sha256, spatial_voice, write_ass)
else:
    from chatcut_bridge import ChatCut
    from aliyun_bridge import AliyunCaptions, SEGMENTATION
    from media_pipeline import (CaptionOverflow, alignment, extract_voice, inspect, parse_srt, publish, quality_check,
                                render, save_json, sha256, spatial_voice, write_ass)

HERE = Path(__file__).resolve().parent


def load(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(',', ':')).encode('utf-8')).hexdigest()


def clean(value, limit=72):
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', value).strip(' .')[:limit] or '批次'


@contextmanager
def locked(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+b') as stream:
        if stream.tell() == 0:
            stream.write(b'0'); stream.flush()
        stream.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError('此批次正在处理，请勿重复启动') from exc
        try:
            yield
        finally:
            if os.name == 'nt':
                stream.seek(0); msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def configured(config_path):
    cfg = load(config_path)
    if cfg.get('schemaVersion') != 2:
        raise ValueError('需要版本2的独立后期配置')
    if cfg.get('automaticWatcherInstalled'):
        raise ValueError('本入口仅支持用户指定批次')
    engine = cfg['audio'].get('engine', 'jianying-native')
    if engine == 'local-spatial':
        space = cfg['audio']['spatial']
        if (len(space['delaysMs']) != len(space['decays']) or not space['delaysMs']
                or any(not 0 < d <= 1000 for d in space['delaysMs'])
                or any(not 0 < d < 1 for d in space['decays'])):
            raise ValueError('本地空间效果参数无效')
    elif engine != 'jianying-native' or cfg['audio']['strength'] != 50:
        raise ValueError('未知音轨处理配置')
    if cfg['audio']['voiceGainDb'] != 2.5 or cfg['audio']['bgmGainDb'] != -7:
        raise ValueError('音量参数与已确认方案不一致')
    if cfg['captions']['provider'] not in ('Aliyun', 'ChatCut'):
        raise ValueError('未知字幕来源')
    bgm = Path(cfg['bgmPath'])
    if sha256(bgm) != cfg['bgmSha256']:
        raise ValueError('统一BGM校验不符，未开始处理')
    return cfg


def profile_hash(cfg):
    return fingerprint({k: cfg[k] for k in ('profileVersion', 'bgmSha256', 'audio', 'captions', 'export', 'quality')})


def source_files(selected, cfg):
    root = Path(cfg['inputRoot']).resolve()
    selected = Path(selected.strip('"')).resolve(strict=True)
    if selected == root or not selected.is_relative_to(root):
        raise ValueError('请选择“豪哥视频”里的一个具体批次或原片，不能选择根目录')
    relative = selected.relative_to(root)
    if any(any(word in part for word in ('后期', '试听', '校准', '最终')) for part in relative.parts):
        raise ValueError('所选路径为试听、校准或后期产物，不属于原片批次')
    if selected.is_dir() and selected.parent != root:
        raise ValueError('请选择“豪哥视频”下的直接批次目录；不递归扫描历史目录')
    files = [selected] if selected.is_file() else sorted(selected.glob('*.mp4'))
    files = [p for p in files if p.suffix.lower() == '.mp4' and
             re.fullmatch(r'第\d+组_(?:即梦|优云智算H3|万相3\.0|外部原片)_.+\.mp4', p.name) and
             not any(x in p.stem for x in ('_最终', '_v2', '试听', '校准'))]
    if not files:
        raise ValueError('所选批次没有符合归档命名的原片')
    return selected.parent if selected.is_file() else selected, files


def plan(selected, cfg, *, state_root=None):
    folder, files = source_files(selected, cfg)
    version = profile_hash(cfg)
    batch_id = fingerprint({'folder': str(folder), 'profile': version})[:16]
    base = Path(state_root or HERE / 'batches') / batch_id
    path = base / 'manifest.json'
    with locked(base / 'batch.lock'):
        manifest = load(path) if path.exists() else {
            'schemaVersion': 1, 'id': batch_id, 'batch': str(folder),
            'createdAt': time.time(), 'profileHash': version, 'profile': cfg, 'jobs': []}
        # Re-planning selects scope explicitly; it never silently resumes other files.
        selected_ids = []
        for source in files:
            checksum = sha256(source)
            job_id = fingerprint({'source': str(source), 'sha256': checksum, 'profile': version})[:16]
            selected_ids.append(job_id)
            if any(j['id'] == job_id for j in manifest['jobs']):
                continue
            media = inspect(source, cfg['tools'])
            if not media['width'] or media['width'] % 2 or media['height'] % 2 or not media['frames']:
                raise ValueError('原片尺寸或帧数不支持直接保留，需先检查')
            media['fpsValue'] = float(Fraction(media['fps']))
            manifest['jobs'].append({'id': job_id, 'source': str(source), 'sourceSha256': checksum,
                                     'media': media, 'status': 'pending', 'createdAt': time.time()})
        manifest['selectedJobIds'] = selected_ids
        save_json(path, manifest)
    return path


def get_job(manifest, job_id):
    matches = [j for j in manifest['jobs'] if j['id'] == job_id]
    if len(matches) != 1:
        raise ValueError('请使用清单中的完整视频ID')
    return matches[0]


def checked_manifest(path):
    manifest = load(path)
    if profile_hash(manifest['profile']) != manifest['profileHash']:
        raise ValueError('清单内参数已变化，请按新版本重新建立批次，保留原成片')
    known = set()
    for job in manifest['jobs']:
        expected = fingerprint({'source': job['source'], 'sha256': job['sourceSha256'],
                                'profile': manifest['profileHash']})[:16]
        if not re.fullmatch(r'[0-9a-f]{16}', job['id']) or expected != job['id'] or job['id'] in known:
            raise ValueError('视频清单身份无效或重复')
        # Validate scope without touching the file: a missing source must fail only
        # its own job, not prevent the remaining batch from running.
        source = Path(job['source']).resolve()
        root = Path(manifest['profile']['inputRoot']).resolve()
        if source == root or not source.is_relative_to(root):
            raise ValueError('清单原片不在指定输入目录内')
        if any(any(word in part for word in ('后期', '试听', '校准', '最终'))
               for part in source.relative_to(root).parts):
            raise ValueError('清单混入了后期或校准产物')
        known.add(job['id'])
    if not set(manifest['selectedJobIds']).issubset(known):
        raise ValueError('所选视频不在本批清单中')
    return manifest


def bind_native(path, job_id, audio_path, evidence):
    path = Path(path).resolve()
    with locked(path.parent / 'batch.lock'):
        manifest = checked_manifest(path); job = get_job(manifest, job_id); cfg = manifest['profile']
        if job.get('output'):
            raise ValueError('本条已有交付记录；变更音轨请建立新版本，保留现有成片')
        source = Path(audio_path).resolve(strict=True)
        info = inspect(source, cfg['tools'], video_required=False)
        if source.suffix.lower() != '.wav' or not info['audioCodec'].startswith('pcm_') or info['sampleRate'] != 48000:
            raise ValueError('请提供剪映直接导出的48kHz PCM WAV；不能把MP3改后缀或转成WAV冒充无损源')
        if not evidence or len(evidence.strip()) < 8:
            raise ValueError('需记录已实际核对的剪映原片、空灵感50、音量0dB和WAV导出情况')
        if sha256(job['source']) != job['sourceSha256']:
            raise ValueError('原片已变化')
        measured = alignment(job['source'], source, cfg['tools'])
        folder = path.parent / job_id; folder.mkdir(exist_ok=True)
        target = folder / ('native_' + sha256(source)[:12] + '.wav')
        if not target.exists():
            shutil.copy2(source, target)
        if sha256(target) != sha256(source):
            raise ValueError('剪映音轨复制校验失败')
        job['native'] = {'path': str(target), 'sha256': sha256(target), 'alignment': measured,
                         'engine': '剪映原版', 'effectId': '7350215092975178252', 'strength': 50,
                         'format': 'PCM WAV 48000Hz', 'audioCodec': info['audioCodec'],
                         'bitsPerSample': info['bitsPerSample'], 'verification': 'operator_observed',
                         'evidence': evidence, 'boundAt': time.time()}
        job.pop('renderSha256', None)
        job['status'] = 'pending'; job.pop('error', None)
        save_json(path, manifest)


def retry_asr(path, job_id):
    """Explicit retry only: keep the previous attempt and never start a paid call here."""
    path = Path(path).resolve()
    with locked(path.parent / 'batch.lock'):
        manifest = checked_manifest(path); job = get_job(manifest, job_id)
        _archive_attempt(path, job)
        save_json(path, manifest)


def _archive_attempt(path, job):
    job_id = job['id']
    record = job.get('aliyun', {})
    if job.get('captions') or job.get('output') or record.get('status') not in ('uncertain', 'submitting'):
        raise ValueError('只有未完整结束的阿里云识别可以明确重试')
    if sha256(job['source']) != job['sourceSha256']:
        raise ValueError('原片已变化')
    attempt = dict(record, retryAuthorizedAt=time.time())
    partial = path.parent / job_id / 'aliyun-partial.json'
    if partial.exists():
        saved = partial.with_name('aliyun-partial-' + str(time.time_ns()) + '.json')
        shutil.copy2(partial, saved)
        attempt['partial_path'] = str(saved)
    job.setdefault('aliyun_attempts', []).append(attempt)
    job.pop('aliyun', None); job.pop('error', None)
    job['status'] = 'pending'


def bind_captions(path, job_id, srt_path, project_id):
    path = Path(path).resolve()
    with locked(path.parent / 'batch.lock'):
        manifest = checked_manifest(path); job = get_job(manifest, job_id)
        if job.get('output'):
            raise ValueError('本条已有交付记录，需建立新版本')
        source = Path(srt_path).resolve(strict=True)
        cues = parse_srt(source, job['media']['duration'])
        folder = path.parent / job_id; folder.mkdir(exist_ok=True)
        target = folder / ('captions_' + sha256(source)[:12] + '.srt')
        if not target.exists():
            shutil.copy2(source, target)
        job['captions'] = {'path': str(target), 'sha256': sha256(target), 'provider': 'ChatCut' if project_id else 'User SRT',
                           'projectId': project_id, 'cueCount': len(cues), 'boundAt': time.time()}
        job.pop('renderSha256', None)
        job['status'] = 'pending'; job.pop('error', None)
        save_json(path, manifest)


def run_job(job, manifest, path, *, recognize=False, network=None):
    cfg = dict(manifest['profile'], asr_network=network or 'system'); tools = cfg['tools']
    work = path.parent / job['id']; work.mkdir(exist_ok=True)
    def persist():
        job['updatedAt'] = time.time()
        save_json(path, manifest)
    if sha256(job['source']) != job['sourceSha256']:
        raise ValueError('原片已变化，保留原清单，未继续处理')
    if sha256(cfg['bgmPath']) != cfg['bgmSha256']:
        raise ValueError('统一BGM已变化')
    if job.get('output'):
        if not Path(job['output']).is_file() or sha256(job['output']) != job['outputSha256']:
            raise ValueError('已交付成片被移动或修改；保留现有记录，不自动覆盖')
        job['status'] = 'complete'; persist(); return
    local = cfg['audio'].get('engine') == 'local-spatial'
    audio_key = 'spatial' if local else 'native'
    input_audio = work / ('原声48k.wav' if local else '剪映输入_原声48k.wav')
    job.update(status='extracting'); persist()
    if not input_audio.exists():
        extract_voice(job['source'], input_audio, tools)
    job['nativeInput'] = str(input_audio)
    if local and not job.get('spatial'):
        job.update(status='spatial_audio'); persist()
        effect_path = work / '本地空间效果.wav'
        if effect_path.exists():
            # A previous interrupted write is retained; use a fresh staging name.
            effect_path = work / f'本地空间效果_{time.time_ns()}.wav'
        evidence = spatial_voice(input_audio, effect_path, tools, cfg['audio']['spatial'])
        measured = alignment(input_audio, effect_path, tools)
        job['spatial'] = {**evidence, 'path': str(effect_path), 'sha256': sha256(effect_path),
                          'sourceSha256': job['sourceSha256'], 'alignment': measured}
        persist()
    if not job.get('captions') and (recognize or job.get('aliyun', {}).get('status') == 'complete'):
        job['status'] = 'transcribing'; persist()
        provider = cfg['captions']['provider']
        # Historical manifests remain readable; new defaults use timed Aliyun ASR.
        srt = (AliyunCaptions(tools) if provider == 'Aliyun' else ChatCut(tools)).captions(job, cfg, work, persist, recognize=recognize)
        if srt:
            cues = parse_srt(srt, job['media']['duration'])
            job['captions'] = {'path': str(srt), 'sha256': sha256(srt), 'provider': provider,
                               'projectId': job.get('chatcut', {}).get('projectId') if provider == 'ChatCut' else None,
                               'taskId': job.get('aliyun', {}).get('task_id') if provider == 'Aliyun' else None,
                               'cueCount': len(cues)}
            if provider == 'Aliyun':
                job['captions']['segmentation'] = cfg['captions'].get('segmentation', 'legacy-length-v1')
    missing = [k for k in (audio_key, 'captions') if not job.get(k)]
    if missing:
        job['status'] = 'waiting_' + '_and_'.join(missing)
        job['nextStep'] = ('等待真实字幕后继续本地混音；使用 --recognize 调用本批配置的识别服务。' if local else
                           '剪映原版空灵感50、音量0dB，直接导出48kHz WAV；ChatCut字幕就绪后继续。')
        persist(); return
    for key in (audio_key, 'captions'):
        if sha256(job[key]['path']) != job[key]['sha256']:
            raise ValueError(f'{key}交接文件已变化，未合成')
    job.update(status='caption_check'); persist()
    cues = parse_srt(job['captions']['path'], job['media']['duration'])
    ass_path = work / 'captions.ass'
    style = cfg['captions']['style']
    try:
        write_ass(cues, ass_path, job['media'], style)
    except CaptionOverflow:
        cap = job['captions']
        if (cfg['captions'].get('segmentation') != SEGMENTATION or cap.get('provider') != 'Aliyun'
                or cap.get('userEdited') or job.get('aliyun', {}).get('status') != 'complete'):
            raise
        # A previous run may have saved its automatic SRT before layout failed.
        # Rebuild from verified local words on explicit resume, preserving the old file.
        srt = AliyunCaptions(tools).captions(job, cfg, work, persist, recognize=False)
        cues = parse_srt(srt, job['media']['duration'])
        write_ass(cues, ass_path, job['media'], style)
        cap.update(path=str(srt), sha256=sha256(srt), cueCount=len(cues), segmentation=SEGMENTATION)
        job.pop('renderSha256', None)
        persist()
    music = inspect(cfg['bgmPath'], tools, video_required=False)
    if music['duration'] + .01 < job['media']['duration']:
        raise ValueError('统一BGM短于原片；未自动循环或更换音乐')
    rendered = work / 'render.mp4'
    if job.get('renderSha256') and rendered.exists() and sha256(rendered) == job['renderSha256']:
        pass
    else:
        if rendered.exists():
            # Only this job's generated staging file can be replaced on resume.
            rendered.unlink()
        job['status'] = 'rendering'; persist()
        render(job['source'], job[audio_key]['path'], cfg['bgmPath'], rendered, work,
               job['media'], job[audio_key]['alignment'], cfg)
        job['renderSha256'] = sha256(rendered); persist()
    job['status'] = 'checking'; persist()
    report = quality_check(job['source'], rendered, cues, job['media'], cfg, work)
    save_json(work / '交付检查.json', report)
    output_folder = Path(cfg['outputRoot']) / (clean(Path(manifest['batch']).name) + '_' + manifest['id'][:6])
    destination = output_folder / (clean(Path(job['source']).stem, 130) + '_最终.mp4')
    job['output'], job['outputSha256'] = map(str, publish(rendered, destination))
    job['quality'] = report; job['status'] = 'complete'; job.pop('error', None); job.pop('nextStep', None)
    persist()


def run_batch(path, *, recognize=False, job_ids=None, retry=None, network=None):
    path = Path(path).resolve(strict=True)
    with locked(path.parent / 'batch.lock'):
        manifest = checked_manifest(path)
        if retry:
            if not recognize or job_ids != [retry['job_id']] or manifest['id'] != retry['batch_id']:
                raise ValueError('重试授权只适用于原后期条目')
            target = get_job(manifest, retry['job_id'])
            if (not retry['task_id'] or target.get('aliyun', {}).get('task_id') != retry['task_id']
                    or target['sourceSha256'] != retry['source_sha256']):
                raise ValueError('识别任务或原片已变化，请刷新后重新核对')
            if manifest['profile']['captions'].get('provider', 'Aliyun') != 'Aliyun':
                raise ValueError('无法对旧字幕引擎执行阿里云重试')
            _archive_attempt(path, target)
        if job_ids is not None:
            known = {j['id'] for j in manifest['jobs']}
            if not job_ids or not set(job_ids).issubset(known):
                raise ValueError('指定后期范围包含不存在的条目')
            manifest['selectedJobIds'] = sorted(set(job_ids))
            save_json(path, manifest)
        scope = set(manifest['selectedJobIds'])
        for job in manifest['jobs']:
            if job['id'] not in scope:
                continue
            try:
                run_job(job, manifest, path, recognize=recognize, network=network)
            except Exception as exc:
                if job.get('status') != 'failed':
                    job['failed_stage'] = job.get('status')
                job['status'] = 'failed'
                job['error'] = job.get('aliyun', {}).get('error') if job.get('failed_stage') == 'transcribing' else None
                job['error'] = job['error'] or str(exc)
                job.setdefault('failure_history', []).append(dict(stage=job.get('failed_stage'),
                                                                error=job['error'], at=time.time()))
                save_json(path, manifest)
        report = summary(manifest)
        save_json(path.parent / '批次结果.json', report)
        return report


def summary(manifest):
    scope = set(manifest['selectedJobIds'])
    jobs = [j for j in manifest['jobs'] if j['id'] in scope]
    return {'batchId': manifest['id'], 'counts': dict(Counter(j['status'] for j in jobs)),
            'jobs': [{k: j[k] for k in ('id', 'source', 'status', 'nativeInput', 'nextStep', 'error', 'output') if k in j}
                     for j in jobs]}


def interactive(config):
    print('独立视频后期：只处理本次指定的原片批次。')
    selected = input('请拖入桌面“豪哥视频”中的一个批次文件夹或单条原片，回车：\n').strip()
    path = plan(selected, configured(config))
    print('清单已保存：', path)
    print('1 开始/继续处理（字幕识别会上传所选原片音轨）\n2 仅查看清单')
    if input('请选择：').strip() == '1':
        print(json.dumps(run_batch(path, recognize=True), ensure_ascii=False, indent=2))
    else:
        print(json.dumps(summary(load(path)), ensure_ascii=False, indent=2))
    print('进度已保存在清单中，可由 Codex 继续。')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', default=str(HERE / '流程配置.json'))
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('interactive')
    p = sub.add_parser('plan'); p.add_argument('source')
    for name in ('status', 'run'):
        p = sub.add_parser(name); p.add_argument('manifest')
        if name == 'run': p.add_argument('--recognize', action='store_true', help='允许配置的字幕服务识别所选原片音轨；当前默认阿里云')
    p = sub.add_parser('bind-native'); p.add_argument('manifest'); p.add_argument('job'); p.add_argument('audio')
    p.add_argument('--evidence', required=True)
    p = sub.add_parser('bind-captions'); p.add_argument('manifest'); p.add_argument('job'); p.add_argument('srt')
    p.add_argument('--project-id', default='', help='仅绑定旧ChatCut字幕时填写所属项目ID')
    p = sub.add_parser('retry-asr', help='明确授权重试未完整结束的阿里云识别；保留旧任务记录，不立即上传')
    p.add_argument('manifest'); p.add_argument('job')
    args = parser.parse_args()
    if args.command == 'interactive': interactive(args.config); return
    if args.command == 'plan': print(plan(args.source, configured(args.config))); return
    if args.command == 'bind-native': bind_native(args.manifest, args.job, args.audio, args.evidence)
    if args.command == 'bind-captions': bind_captions(args.manifest, args.job, args.srt, args.project_id)
    if args.command == 'retry-asr': retry_asr(args.manifest, args.job)
    result = run_batch(args.manifest, recognize=args.recognize) if args.command == 'run' else summary(checked_manifest(args.manifest))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result['counts'].get('failed'): sys.exit(1)
    if args.command == 'run' and any(state != 'complete' for state in result['counts']):
        sys.exit(2)


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
