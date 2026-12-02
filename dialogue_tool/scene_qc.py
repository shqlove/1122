"""Local QC records and immutable media versions, independent of generation history."""
import difflib
import hashlib
import math
import bisect
import os
import shutil
import stat
import tempfile
import time
import uuid
from pathlib import Path
from functools import lru_cache

from . import aliyun_asr
from .media import extract_frame, probe
from .providers import run
from .project_run import workflow_lock
from .projects import file_digest
from .scene_sheet import SceneSheets, plan_segments
from .video_archive import clean_name
from .workbench import read_json, save_json

DIMENSIONS = ('voice_conclusion', 'lines_conclusion', 'lips_conclusion', 'splice_conclusion')
KINDS = ('external', 'repair', 'upscale')
TEXT_FIELDS = ('expected_speaker', 'expected_text', 'actual_speaker', 'heard_voice', 'reason')


def media_info(path, config, *, require_mp4=False, require_audio=True):
    info = probe(path, config['ffprobe'])
    if require_mp4 and 'mp4' not in info['format']['format_name'].split(','):
        raise ValueError('请选择 MP4 封装的视频')
    streams = info['streams']
    video = next((s for s in streams if s['codec_type'] == 'video' and not s.get('disposition', {}).get('attached_pic')), {})
    width, height = video.get('width', 0), video.get('height', 0)
    if min(width, height) <= 0:
        raise ValueError('文件须包含有效视频流')
    has_audio = any(s['codec_type'] == 'audio' and int(s.get('sample_rate', 0)) > 0 for s in streams)
    if require_audio and not has_audio:
        raise ValueError('文件缺少有效音轨')
    duration = float(info['format']['duration'])
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError('媒体时长无效')
    return {'width': width, 'height': height, 'duration': duration, 'has_audio': has_audio, 'resolution': f'{width}×{height}'}


def window(start, end, duration):
    if any(type(v) not in (int, float) for v in (start, end)) or not 0 <= start < end <= duration:
        raise ValueError(f'起止秒数须在 0 至 {duration:g} 秒以内')
    return start, end


def line_row(start, end, speaker='', text=''):
    return {'id': uuid.uuid4().hex, 'timecode': f'{start:04.1f}-{end:04.1f}', 'start': start, 'end': end,
            'expected_speaker': speaker, 'expected_text': text, 'actual_speaker': '', 'heard_voice': '',
            'lip_sync': 'ok', 'status': 'attention', 'reason': ''}


def checked_lines(rows, duration):
    if not isinstance(rows, list):
        raise ValueError('逐句记录格式无效')
    ids, lines = set(), []
    for row in rows:
        start, end = window(row['start'], row['end'], duration)
        key = row['id']
        if not isinstance(key, str) or not key or key in ids:
            raise ValueError('每句须有独立编号')
        if row['lip_sync'] not in ('ok', 'wrong_speaker', 'offset') or row['status'] not in (
                'pass', 'repair_audio', 'regenerate_segment', 'attention'):
            raise ValueError('口型或逐句结论无效')
        if any(not isinstance(row.get(k), str) for k in TEXT_FIELDS):
            raise ValueError('逐句记录文字无效')
        ids.add(key)
        lines.append({**line_row(start, end), **{k: row[k] for k in (*TEXT_FIELDS, 'id', 'lip_sync', 'status')}})
    return lines


def text_diff(lines, transcript):
    expected = ''.join(r['expected_text'] for r in sorted(lines, key=lambda r: r['start']))
    return [{'op': op, 'expected': expected[a:b], 'actual': transcript[c:d]}
            for op, a, b, c, d in difflib.SequenceMatcher(None, expected, transcript, autojunk=False).get_opcodes()]


def library_versions(root):
    items = []
    for path in (root / 'scene-qc' / 'media').glob('*.json'):
        item = read_json(path)
        items.append({**item, 'available': Path(item['path']).is_file()})
    return items


@lru_cache(maxsize=2048)
def _library_digest(path, size, mtime_ns):
    """Cache only the library display lookup. Paid operations verify the bytes again."""
    return file_digest(path)


class SceneQC:
    def __init__(self, root, config):
        self.root = Path(root)
        self.folder = self.root / 'scene-qc'
        self.config = config

    def target(self, item):
        if item['kind'] not in (*KINDS, 'assembly', 'generation') or not item.get('available') or item.get('trashed'):
            raise ValueError('请选择可用的原片或衍生版本')
        path = Path(item['path']).resolve(strict=True)
        sha = file_digest(path)
        if item.get('sha256') and item['sha256'] != sha:
            raise ValueError('已登记的视频内容发生变化，请核对原文件')
        return {**item, **media_info(path, self.config, require_audio=False), 'path': str(path), 'sha256': sha}

    def _record_path(self, target):
        key = hashlib.sha256((target['id'] + target['sha256']).encode()).hexdigest()
        return self.folder / (key + '.json')

    def library_record(self, item, has_ledgers):
        sha = item.get('sha256')
        if not sha and has_ledgers and item.get('available'):
            path = Path(item['path'])
            try:
                stat = path.stat()
                sha = _library_digest(path, stat.st_size, stat.st_mtime_ns)
            except OSError:
                return {}
        if sha:
            ledger = self._record_path({'id': item['id'], 'sha256': sha})
            if ledger.is_file():
                return read_json(ledger)
        return {}

    def record(self, target):
        path = self._record_path(target)
        if path.exists():
            record = read_json(path)
        else:
            record = {'target_id': target['id'], 'sha256': target['sha256'], 'revision': 0,
                      'scene_sheet_id': target.get('scene_sheet_id'), 'status': 'pending', 'lines': [],
                      **dict.fromkeys(DIMENSIONS, 'pending')}
            if target.get('parent_id') and target.get('parent_sha256'):
                parent = {'id': target['parent_id'], 'sha256': target['parent_sha256']}
                # An intermediate repair may itself have an inherited, unsaved ledger.
                if not self._record_path(parent).exists() and parent['id'].startswith(('repair:', 'upscale:')):
                    parent = next((item for item in library_versions(self.root)
                                   if item['id'] == parent['id'] and item['sha256'] == parent['sha256']), parent)
                inherited = self.record(parent)
                record['scene_sheet_id'] = inherited.get('scene_sheet_id') or record['scene_sheet_id']
                record['lines'] = inherited['lines']
                if 'duration' in target:
                    duration = target['duration']
                    record['lines'] = [row for row in record['lines'] if row['start'] < duration]
                    for row in record['lines']:
                        if row['end'] > duration:
                            row['end'] = duration
                            row['timecode'] = f"{row['start']:04.1f}-{duration:04.1f}"
                if target.get('kind') == 'repair':
                    windows = target.get('windows') or ([target] if target.get('start') is not None else [])
                    for row in record['lines']:
                        if any(row['start'] < w['end'] and w['start'] < row['end'] for w in windows):
                            row['status'] = 'attention'
                            row['reason'] = '；'.join(filter(None, [row['reason'], '已修音，待复听确认']))
        if record.get('asr'):
            record['diff'] = text_diff(record['lines'], record['asr']['text'])
        return record

    def save(self, target, data):
        self.folder.mkdir(exist_ok=True)
        with workflow_lock(self.folder):
            old = self.record(target)
            if any(old[k] != data.get(k) for k in ('revision', 'sha256', 'target_id')):
                raise ValueError('质检记录或视频已变化，请重新载入')
            if data['status'] not in ('pending', 'approved', 'needs_work') or any(
                    data[k] not in ('pending', 'pass', 'needs_work') for k in DIMENSIONS):
                raise ValueError('质检结论无效')
            lines = checked_lines(data['lines'], target['duration'])
            previous = {r['id']: r for r in old['lines']}
            for line in lines:
                prior = previous.get(line['id'], {})
                if prior.get('source') == 'ai_triage' and all(prior.get(k) == line[k] for k in ('status', 'reason')):
                    line['source'] = 'ai_triage'
            sheet_id = target.get('scene_sheet_id') or data.get('scene_sheet_id')
            if sheet_id:
                SceneSheets(self.root).at_revision(sheet_id)
            old.update({k: data[k] for k in (*DIMENSIONS, 'status')}, lines=lines, scene_sheet_id=sheet_id,
                       revision=old['revision'] + 1)
            old.pop('diff', None)
            save_json(self._record_path(target), old)
            return self.record(target)

    def skeleton(self, target, sheet_id):
        sheet = SceneSheets(self.root).at_revision(target.get('scene_sheet_id') or sheet_id, target.get('sheet_revision'))
        parts = plan_segments(sheet)
        segment = (target.get('segment') or {}).get('index')
        if segment:
            parts = [parts[segment - 1]]
        lines, offset = [], 0
        for part in parts:
            for shot in part['shots']:
                start = offset + shot['start']
                end = min(target['duration'], offset + shot['end'])
                if start >= end:
                    raise ValueError('制作单时间超出所选原片，请核对分段')
                lines.append(line_row(start, end, sheet[shot['speaker'].lower() + '_name'], shot['text']))
            offset += part['duration']
        return lines

    def asr_ranges(self, target):
        return [(start, min(start + 180, target['duration']))
                for start in range(0, math.ceil(target['duration']), 180)]

    def saved_asr(self, target):
        path = self.folder / 'asr' / target['sha256'] / 'transcript.json'
        result = read_json(path) if path.is_file() else self.record(target).get('asr')
        if result and result.get('sha256') == target['sha256'] and isinstance(result.get('text'), str):
            return {**result, 'cached': True}

    def missing_asr_ranges(self, target):
        if not target['has_audio'] or self.saved_asr(target):
            return []
        caches = [self.root / 'asr-results', *self.root.glob('*/asr-results')]
        return [(a,b) for a,b in self.asr_ranges(target) if not aliyun_asr.cached_result(
            aliyun_asr.cache_identity(self.config, target['sha256'], a, b), caches)]

    def transcribe(self, target, allowed_ranges=None):
        self.folder.mkdir(exist_ok=True)
        # Keep network work outside the ledger write lock. Merge into the latest revision.
        lock_dir = self.folder / 'asr' / target['sha256']
        lock_dir.mkdir(parents=True, exist_ok=True)
        cache = self.root / 'asr-results'
        historical = tuple(self.root.glob('*/asr-results'))
        with workflow_lock(lock_dir):
            result = self.saved_asr(target)
            if not result:
                parts = []
                for start, end in self.asr_ranges(target):
                    bounds = (start, end) if target['duration'] > 180 else ()
                    guard = {} if allowed_ranges is None else {
                        'cached_only': [start, end] not in allowed_ranges, 'expected_sha': target['sha256']}
                    part = aliyun_asr.transcribe(self.config, target['path'], cache, *bounds,
                                                 alternate_caches=historical, **guard)
                    if part['sha256'] != target['sha256']:
                        raise ValueError('视频在分段识别期间发生变化')
                    parts.append(part)
                result = parts[0] if len(parts) == 1 else {'text': ''.join(p['text'] for p in parts), 'sha256': target['sha256'], 'parts': parts,
                          'timestamp_type': 'clip_bounds_only', 'cached': all(p['cached'] for p in parts)}
            if result.get('sha256') != target['sha256'] or file_digest(Path(target['path'])) != target['sha256']:
                raise ValueError('视频在识别期间发生变化')
            save_json(lock_dir / 'transcript.json', result)
        with workflow_lock(self.folder):
            record = self.record(target)
            record.update(asr=result, revision=record['revision'] + 1)
            record.pop('diff', None)
            save_json(self._record_path(target), record)
            return self.record(target)

    def frames(self, target, timestamps):
        if not isinstance(timestamps, list) or not 1 <= len(timestamps) <= 24:
            raise ValueError('每次可抽取 1–24 帧')
        folder = self.folder / 'frames' / target['sha256']
        folder.mkdir(parents=True, exist_ok=True)
        info = probe(Path(target['path']), self.config['ffprobe'])
        result = []
        with workflow_lock(folder):
            # Packet PTS (in presentation order) also covers the final held frame and variable FPS.
            index_file = folder / 'frame-times.json'
            if index_file.exists():
                frame_times = read_json(index_file)
            else:
                packets = run([self.config['ffprobe'], '-v', 'error', '-select_streams', 'v:0', '-show_entries',
                               'packet=pts_time', '-of', 'csv=p=0', target['path']], 120)
                if packets.returncode:
                    raise ValueError('无法读取视频帧时间')
                base = float(info['format'].get('start_time', 0))
                values = (row.split(',')[0].strip() for row in packets.stdout.splitlines())
                frame_times = sorted(float(v) - base for v in values if v and v != 'N/A')
                if not frame_times:
                    raise ValueError('视频没有可定位的帧')
                save_json(index_file, frame_times)
            for t in timestamps:
                if type(t) not in (float, int) or not 0 <= t < target['duration']:
                    raise ValueError('抽帧时间超出视频')
                frame = frame_times[max(0, bisect.bisect_right(frame_times, t + .000001) - 1)]
                seek = max(0., frame - .000001)
                path = folder / (frame.hex().replace('+', '') + '.jpg')
                if not path.exists():
                    extract_frame(Path(target['path']), seek, path, self.config['ffmpeg'], self.config['ffprobe'], source_info=info)
                result.append((t, path))
        return result

    def _register(self, key, item):
        folder = self.folder / 'media'
        folder.mkdir(parents=True, exist_ok=True)
        with workflow_lock(folder):
            path = folder / (key + '.json')
            if path.exists():
                return read_json(path)
            item.update(id=item['kind'] + ':' + key, created_at=time.time(), status='downloaded', available=True)
            save_json(path, item)
            return item

    def external(self, source):
        path = Path(source).resolve(strict=True)
        if path.suffix.lower() != '.mp4':
            raise ValueError('请选择 MP4 原片')
        info = media_info(path, self.config, require_mp4=True, require_audio=False)
        sha = file_digest(path)
        key = hashlib.sha256((str(path) + sha).encode()).hexdigest()
        return self._register(key, {**info, 'kind': 'external', 'sha256': sha, 'project_id': 'external-' + key[:16],
                                    'project_name': path.stem, 'label': '外部原片', 'group_number': 0,
                                    'path': str(path), 'source_path': str(path), 'parent_id': None, 'parent_sha256': None})

    def version_path(self, target, kind, key):
        folder = self.root / 'scene-derivatives' / target['sha256']
        folder.mkdir(parents=True, exist_ok=True)
        return folder / f'{kind}_{key}.mp4'

    def derivative(self, target, path, kind, key, label, **details):
        if file_digest(Path(target['path'])) != target['sha256']:
            raise ValueError('父视频已变化，停止登记')
        meta = {k: target.get(k) for k in ('project_id', 'project_name', 'group_id', 'group_ids', 'group_number',
                                            'segment', 'scene_sheet_id', 'sheet_revision', 'model')}
        meta['scene_sheet_id'] = self.record(target).get('scene_sheet_id')
        prefix = target.get('label') or ('完整拼接' if target['kind'] == 'assembly' else '分段原片')
        return self._register(key, {**meta, **media_info(path, self.config), **details, 'path': str(path),
                                    'sha256': file_digest(path), 'kind': kind, 'parent_id': target['id'],
                                    'parent_sha256': target['sha256'], 'label': prefix + ' · ' + label})

    def upscale(self, target, source, *, batch_digest=None):
        source = Path(source).resolve(strict=True)
        if source.suffix.lower() != '.mp4':
            raise ValueError('请选择 Wink 导出的 MP4')
        key = (hashlib.sha256(f"{target['id']}:{target['sha256']}:{batch_digest}".encode()).hexdigest()
               if batch_digest else uuid.uuid4().hex)
        output = self.version_path(target, 'upscale', key)
        temp = output.with_name(uuid.uuid4().hex + '.mp4')
        try:
            shutil.copyfile(source, temp)
            if batch_digest and file_digest(temp) != batch_digest:
                raise ValueError('Wink 文件在回填期间发生变化')
            info = media_info(temp, self.config, require_mp4=True)
            if batch_digest and any(info[k] <= target[k] for k in ('width', 'height')):
                raise ValueError('超清版宽高均须大于父版本')
            if any(info[k] < target[k] or info[k] % 2 for k in ('width', 'height')):
                raise ValueError('高清版宽高须为偶数，且两边均不能小于原片')
            if abs(info['duration'] - target['duration']) > .5:
                raise ValueError('高清版与原片的时长偏差超过 0.5 秒')
            temp.replace(output)
            try:
                return self.derivative(target, output, 'upscale', key, info['resolution'] + ' 超清',
                                       source_tool='wink_batch' if batch_digest else 'wink_manual',
                                       source_resolution=target['resolution'], source_path=str(source))
            except Exception:
                output.unlink(missing_ok=True)
                raise
        finally:
            temp.unlink(missing_ok=True)

    def _export_mappings(self):
        mappings = {}
        for path in (self.folder / 'upscale-exports').glob('*/upscale-export-manifest.json'):
            for row in read_json(path)['items']:
                mappings[row['token']] = row
        return mappings

    def export_for_upscale(self, targets, destination):
        from .audio_repair import make_preview
        archive = self.folder / 'upscale-exports'
        archive.mkdir(parents=True, exist_ok=True)
        manifest_name = 'upscale-export-manifest.json'
        with workflow_lock(archive), tempfile.TemporaryDirectory(dir=destination) as staging:
            known = self._export_mappings()
            manifest_path = destination / manifest_name
            if manifest_path.exists():
                previous = read_json(manifest_path)
                if not isinstance(previous, dict) or not isinstance(previous.get('items'), list) or not all(
                        isinstance(row, dict) and row.get('token') in known
                        and known[row['token']]['target_id'] == row.get('target_id') for row in previous['items']):
                    raise ValueError('目录已有其他匹配清单，请选择新的导出目录')
            rows, copies = [], []
            for target in targets:
                identity = (target['id'], target['sha256'])
                # Reuse the same token across exports, even after a short-hash collision.
                seed = ':'.join(identity)
                token = hashlib.sha256(seed.encode()).hexdigest()[:8]
                while token in known and (known[token]['target_id'], known[token]['parent_sha256']) != identity:
                    seed += '+'
                    token = hashlib.sha256(seed.encode()).hexdigest()[:8]
                name = token + '__' + clean_name(target.get('project_name') or '原片') + '.mp4'
                master = Path(target['path'])
                source = make_preview(master, self.config) if target['kind'] == 'repair' else master
                staged = Path(staging) / name
                shutil.copyfile(source, staged)
                media_info(staged, self.config, require_mp4=True)
                sha = file_digest(staged)
                if (file_digest(master) if source != master else sha) != target['sha256']:
                    raise ValueError(f'{name} 的父版本在导出期间发生变化')
                dest = destination / name
                if dest.exists():
                    if file_digest(dest) != sha:
                        raise ValueError(f'导出目录已有不同内容的 {name}，请更换目录')
                else:
                    copies.append((staged, dest))
                row = dict(token=token, target_id=identity[0], parent_sha256=identity[1], export_filename=name,
                           **{k: target[k] for k in ('width', 'height', 'duration')})
                rows.append(row)
                known[token] = row
            manifest = {'items': rows}
            archived = archive / uuid.uuid4().hex / manifest_name
            created = []
            try:
                for staged, dest in copies:
                    if os.name == 'nt':
                        # Windows rename is atomic and refuses to replace an existing file.
                        staged.rename(dest)
                        created.append(dest)
                    else:
                        with dest.open('xb') as out:
                            created.append(dest)
                            with staged.open('rb') as incoming:
                                shutil.copyfileobj(incoming, out)
                save_json(archived, manifest)
                archived.chmod(0o444)
                packaged = Path(staging) / manifest_name
                shutil.copy2(archived, packaged)
                previous_mode = manifest_path.stat().st_mode if manifest_path.exists() else None
                if previous_mode is not None and os.name == 'nt':
                    manifest_path.chmod(previous_mode | stat.S_IWRITE)
                try:
                    packaged.replace(manifest_path)
                except OSError:
                    if previous_mode is not None:
                        manifest_path.chmod(previous_mode)
                    raise
            except Exception:
                for path in created:
                    path.unlink(missing_ok=True)
                if archived.exists():
                    archived.chmod(0o600)
                    archived.unlink()
                raise
        return manifest

    def import_upscaled_dir(self, directory, items):
        mappings = self._export_mappings()
        by_id = {i['id']: i for i in items}
        existing = {(i.get('parent_id'), i.get('parent_sha256'), i.get('sha256')): i
                    for i in items if i['kind'] == 'upscale' and i.get('available')}
        rows = []
        for path in sorted(directory.iterdir()):
            if not path.is_file() or path.suffix.lower() != '.mp4':
                continue
            row = {'filename': path.name}
            rows.append(row)
            mapping = mappings.get(path.stem[:8].lower())
            if not mapping:
                row.update(status='unmatched', message='未匹配到导出记录')
                continue
            try:
                parent = by_id.get(mapping['target_id'])
                if not parent:
                    raise ValueError('找不到父版本')
                target = self.target(parent)
                if target['sha256'] != mapping['parent_sha256']:
                    raise ValueError('父版本与导出时的 SHA-256 不一致')
                sha = file_digest(path)
                identity = (target['id'], target['sha256'], sha)
                if identity in existing:
                    row.update(status='skipped', message='已回填，跳过')
                    continue
                item = self.upscale(target, path, batch_digest=sha)
                existing[identity] = item
                row.update(status='success', item_id=item['id'], message=item['resolution'])
            except Exception as exc:
                row.update(status='failed', message=str(exc))
        return {'rows': rows, **{s: sum(r['status'] == s for r in rows)
                                 for s in ('success', 'failed', 'skipped', 'unmatched')}}
