"""Project-linked media library and explicit, resumable postproduction jobs."""
from __future__ import annotations

from .agent_model import AGENT_EFFORT, AGENT_MODEL
from .dialogue_segments import has_tasks

import hashlib
import base64
import copy
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
import uuid

from .settings import ROOT
from .post_support import PostSupport, diagnostics

_post_launch_lock = threading.RLock()
BRIDGE_KINDS = ('assembly', 'external', 'repair', 'upscale')


def bridge_channel(item, by_id):
    from .compshare import channel_for
    while not item.get('model') and item.get('parent_id') in by_id:
        item = by_id[item['parent_id']]
    if item.get('model'):
        return {'wan': '万相3.0', 'compshare': '优云智算H3', 'dreamina': '即梦'}[channel_for(item['model'])]
    return '外部原片'


def bridge_path(root, item, channel, checksum):
    from .video_archive import clean_name
    title = clean_name(item.get('project_name') or '未命名')
    title = re.sub(r'后期|试听|校准|最终|(?:^|_)v2', '-', title, flags=re.I)
    if re.match(r'^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])\.', title, re.I):
        title = '_' + title
    short_id = hashlib.sha256(item['project_id'].encode()).hexdigest()[:10]
    folder = root / '工作台原片' / f'{title}_{short_id}'
    number = item.get('group_number') or 0
    return folder / f"第{number:02d}组_{channel}_{title}_{item['kind']}_{checksum[:12]}.mp4"


def read_json(path):
    path = Path(path)
    for attempt in range(4):
        try:
            return json.loads(path.read_text(encoding='utf-8-sig'))
        except PermissionError:
            # On Windows a reader can briefly lose access during an atomic replace.
            if os.name != 'nt' or attempt == 3:
                raise
            time.sleep(.02 * (attempt + 1))


def save_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
        for attempt in range(8):
            try:
                tmp.replace(path)
                break
            except PermissionError:
                if attempt == 7:
                    raise
                time.sleep(.1 * (attempt + 1))
    finally:
        tmp.unlink(missing_ok=True)


from .batch_workbench import BatchWorkbenchMixin, trash_records, group_key


def media_identity(kind, project_id, group_id, record, fallback):
    # Round indices move when a current round is archived; identities must not.
    identity = record.get('submit_id') or record.get('task_id') or record.get('output')
    if not identity:
        return fallback
    digest = hashlib.sha256(str(identity).encode()).hexdigest()[:32]
    return f"{kind}:{project_id}:{digest}:{group_id or ''}"


from .studio_workbench import StudioWorkbenchMixin


class WorkbenchMixin(StudioWorkbenchMixin, BatchWorkbenchMixin, PostSupport):
    def _migrate_media_trash(self):
        # Run on application startup, never from the read-only library/task view.
        from .project_run import workflow_lock
        from .batch_workbench import _batch_lock
        with _batch_lock, workflow_lock(self._service.projects.root):
            records = trash_records(self._service)
            if not any(key.startswith(('media:generation:', 'media:assembly:')) for key in records):
                return
            changed = False
            for item in self.workbench_library()['items']:
                old = 'media:' + item.get('legacy_id', item['id'])
                new = 'media:' + item['id']
                if old != new and old in records:
                    records.setdefault(new, records.pop(old))
                    changed = True
            if changed:
                save_json(self._service.projects.root / 'workbench-trash.json', records)

    def _video_jobs(self):
        from .video_queue import queue_for
        with self.lock:
            if not hasattr(self, '_video_queue'):
                self._video_queue = queue_for(self._service)
            return self._video_queue

    def workbench_video_sources(self):
        trash = trash_records(self._service)
        return [{'id': p['id'], 'name': p['name'], 'created_at': p.get('created_at'), 'groups': [
            {'id': g['id'], 'number': i, 'needs_review': bool(g.get('needs_review')),
             'voice': g.get('generation_bindings', {}).get('voice_name'),
             'person_a': g.get('person_a'), 'person_b': g.get('person_b'),
             'cleanup': self._studio_group_check(p, g),
             'selected': g.get('selected', False)} for i, g in enumerate(p.get('groups', []), 1) if group_key(p['id'], g['id']) not in trash]}
            for p in self._service.projects.list()]

    def workbench_video_preset(self):
        from .h3_baseline import BASELINE
        params = {k: v for k, v in BASELINE['parameters'].items() if k != 'mode'}
        return {**params, 'baseline_id': BASELINE['id'], 'auto_split_dialogue': True,
                'common_prompt': BASELINE['global_prompt']}

    def workbench_video_models(self):
        from .compshare import GenerationWorkflow
        models = GenerationWorkflow(self._service).canvas.models()['items']
        result = []
        for model in models:
            mode = next((m for m in model.get('modes', []) if m['name'] == 'm2v'), None)
            if not model['model'].startswith('seedance_') or not mode:
                continue
            flags = {f['flag']: f for f in mode['flags']}
            if not {'image', 'audio'}.issubset({t['mediaType'] for t in mode['references']['types']}):
                continue
            result.append({'model': model['model'], 'label': model.get('displayName', model['model']),
                           'min': flags['--duration']['min'], 'max': flags['--duration']['max'],
                           'ratios': flags['--ratio']['values'], 'resolutions': flags['--resolution']['values']})
        return result

    def workbench_wan_prepare(self, config, request_id):
        from .wan_video import MODEL
        if config.get('model') != MODEL:
            raise ValueError('请选择万相 3.0 文生视频模型')
        return self._video_jobs().create(None, [], config, creation_id=request_id)

    def workbench_video_create(self, project_id, group_ids, config, voice_source='baseline', creation_id=None):
        return self._video_jobs().create(project_id, group_ids, config, voice_source, creation_id)

    def workbench_video_jobs(self):
        from .media_server import MediaServer
        if not hasattr(self, '_media_server'):
            self._media_server = MediaServer()
        if not hasattr(self, '_video_media_urls'):
            self._video_media_urls = {}
        def media_url(path):
            # Polling must not change the source URL and restart video/audio playback.
            key = str(Path(path).resolve())
            if key not in self._video_media_urls:
                self._video_media_urls[key] = self._media_server.register(path)
            return self._video_media_urls[key]
        rows = self._video_jobs().rows()
        for row in rows:
            for ref in row['references']:
                if Path(ref['path']).is_file():
                    ref['url'] = media_url(ref['path'])
            if row['output'] and Path(row['output']).is_file():
                row['url'] = media_url(row['output'])
            if row.get('complete_output'):
                row['complete_url'] = media_url(row['complete_output'])
        return rows

    def workbench_video_approve(self, job_id, card_id, ceiling):
        return self._video_jobs().approve(job_id, card_id, ceiling)

    def workbench_video_review(self, job_id):
        return self._video_jobs().review(job_id)

    def workbench_video_refresh(self, job_id):
        return self._video_jobs().refresh(job_id)

    def workbench_add_group(self, project_id, frame_a, frame_b):
        from .project_run import workflow_lock
        with self.lock:
            self._idle()
            if self.current != project_id:
                raise ValueError('项目已切换')
            p = self._service.projects.get(project_id)
            with workflow_lock(Path(p['directory'])):
                p = self._service.projects.get(project_id)
                group = {'id': uuid.uuid4().hex, 'frame_a': frame_a, 'frame_b': frame_b,
                         'prompt': '', 'selected': False, 'needs_review': True}
                self._service.projects.update_groups(project_id, [*p['groups'], group])
                self.version += 1
                return group['id']

    def workbench_confirm_hero(self, project_id, group_id, side):
        return self.workbench_update_group(project_id, group_id, {'confirmed_character_side': side})

    def workbench_replace_frame(self, project_id, group_id, side, expected_frame, frame_id):
        from .project_run import workflow_lock
        with self.lock:
            self._idle()
            if self.current != project_id or side not in ('a', 'b'):
                raise ValueError('项目或人物侧已变化')
            p = self._service.projects.get(project_id)
            with workflow_lock(Path(p['directory'])):
                p = self._service.projects.get(project_id)
                groups = copy.deepcopy(p['groups'])
                group = next((g for g in groups if g['id'] == group_id), None)
                if not group or group['frame_' + side] != expected_frame:
                    raise ValueError('图片已变化，请重新打开后选择')
                if has_tasks(p, group_id):
                    raise ValueError('本组已有生成草稿或任务，请先新建轮次再换图')
                group['frame_' + side] = frame_id
                self._service.projects.update_groups(project_id, groups)
                self.version += 1
        return True

    def workbench_poster(self, item_id):
        item = self._library_item(item_id)
        path = Path(item.get('path') or '')
        if not item.get('available'):
            return None
        stat = path.stat()
        key = (str(path), stat.st_size, stat.st_mtime_ns)
        cache = getattr(self, '_poster_cache', {})
        if key not in cache:
            result = subprocess.run([self._service.config['ffmpeg'], '-v', 'error', '-ss', '0.5', '-i', str(path),
                                     '-frames:v', '1', '-vf', 'scale=480:-2', '-f', 'image2pipe', '-vcodec', 'mjpeg', '-'],
                                    capture_output=True, timeout=25,
                                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            if result.returncode or not result.stdout:
                return None
            if len(cache) >= 128:
                cache.pop(next(iter(cache)))
            cache[key] = 'data:image/jpeg;base64,' + base64.b64encode(result.stdout).decode('ascii')
            self._poster_cache = cache
        return cache[key]

    def _post_root(self):
        return Path(self._service.config.get('postprocess_root') or ROOT.parent / '视频后期处理').resolve()

    def _post_run_root(self):
        return self._post_root() / 'workbench-runs'

    def _post_manifests(self):
        result = []
        for path in (self._post_root() / 'batches').glob('*/manifest.json'):
            try:
                result.append((path, read_json(path)))
            except (OSError, ValueError):
                continue
        return result

    def workbench_library(self):
        items, source_links, projects, all_groups = [], {}, [], []
        for listed in self._service.projects.list():
            p = self._service.projects.get(listed['id'])
            groups = {g['id']: i for i, g in enumerate(p.get('groups', []), 1)}
            project_items = []
            for idx, cfg in list(enumerate(p.get('generation_history', []))) + [(-1, p.get('generation', {}))]:
                from .dialogue_segments import assembly_plans
                plans = assembly_plans(cfg)
                def assembly_key(plan):
                    suffix = ':' + plan['source_group_id'] if plan in cfg.get('dialogue_plans', {}).values() else ''
                    return media_identity("assembly", p["id"], plan.get("source_group_id"), plan.get("assembly", {}), f"assembly:{p['id']}:{idx}{suffix}")
                assembled_groups = {part['group_id']: assembly_key(plan) for plan in plans
                    if plan.get('assembly', {}).get('output') and Path(plan['assembly']['output']).is_file()
                    for part in plan.get('parts', [])}
                for gid, task in cfg.get('tasks', {}).items():
                    key = media_identity("generation", p["id"], gid, task, f"generation:{p['id']}:{idx}:{gid}")
                    params = task.get('request_snapshot', {}).get('parameters', cfg)
                    item = {'id': key, 'legacy_id': f"generation:{p['id']}:{idx}:{gid}", 'kind': 'generation', 'project_id': p['id'], 'project_name': p['name'],
                            'group_id': task.get('source_group_id') or gid, 'task_group_id': gid,
                            'group_number': groups.get(task.get('source_group_id') or gid, 0), 'round': idx,
                            'segment': task.get('segment'),
                            'status': task.get('status', 'draft'), 'model': params.get('model'),
                            'duration': params.get('duration'), 'resolution': params.get('resolution'),
                            'ratio': params.get('ratio'), 'context_ir': params.get('use_context_ir'),
                            'submit_id': task.get('submit_id'), 'task_id': task.get('task_id'), 'path': task.get('output'),
                            'archive_path': task.get('archive_output'), 'sha256': task.get('sha256') or task.get('archive_sha256'),
                            'error': task.get('error') or task.get('download_error') or task.get('query_error') or task.get('submit_error'),
                            'created_at': cfg.get('submitted_at', 0),
                            'prompt': task.get('request_snapshot', {}).get('bound_prompt') or task.get('prompt', ''),
                            'references': task.get('request_snapshot', {}).get('role_bindings', task.get('references', [])),
                            'assembly_id': assembled_groups.get(gid),
                            'poster_frame': next((g.get('frame_a') for g in p.get('groups', []) if g['id'] == (task.get('source_group_id') or gid)), None)}
                    item['available'] = bool(item['path'] and Path(item['path']).is_file())
                    project_items.append(item)
                    for file in (item['path'], item['archive_path']):
                        if file:
                            source_links[str(Path(file).resolve()).casefold()] = item
                for plan in plans:
                    assembly = plan.get('assembly', {})
                    if not assembly.get('output'):
                        continue
                    item = {'id': assembly_key(plan), 'legacy_id': f"assembly:{p['id']}:{idx}" + (':' + plan['source_group_id'] if plan in cfg.get('dialogue_plans', {}).values() else ''), 'kind': 'assembly',
                            'project_id': p['id'], 'project_name': p['name'], 'round': idx,
                            'group_id': plan.get('source_group_id'),
                            'group_ids': ([plan['source_group_id']] if plan in cfg.get('dialogue_plans', {}).values()
                                          else [part['group_id'] for part in plan.get('parts', [])]),
                            'task_group_ids': [part['group_id'] for part in plan.get('parts', [])],
                            'group_number': groups.get(plan.get('source_group_id'), 0), 'label': '完整拼接', 'status': 'downloaded',
                            'path': assembly['output'], 'archive_path': assembly.get('archive_output'),
                            'available': Path(assembly['output']).is_file(), 'duration': assembly.get('duration'),
                            'model': cfg.get('model'), 'resolution': cfg.get('resolution'), 'ratio': cfg.get('ratio'),
                            'context_ir': cfg.get('use_context_ir'), 'created_at': cfg.get('submitted_at', 0),
                            'sha256': assembly.get('sha256'),
                            'prompt': '', 'references': [], 'review_note': '拼接完成，待核对对白与衔接',
                            'parts': [{'index': part['index'], 'group_id': part['group_id'],
                                       'prompt': cfg.get('tasks', {}).get(part['group_id'], {}).get('request_snapshot', {}).get('bound_prompt', ''),
                                       'references': cfg.get('tasks', {}).get(part['group_id'], {}).get('request_snapshot', {}).get('role_bindings', [])}
                                      for part in plan.get('parts', [])]}
                    project_items.append(item)
            for g in p.get('groups', []):
                generated = sum(i['kind'] == 'generation' and i['group_id'] == g['id'] and
                                i['status'] in ('completed', 'downloaded') for i in project_items)
                all_groups.append({'id': f"{p['id']}:{g['id']}", 'project_id': p['id'], 'project_name': p['name'],
                    'group_id': g['id'], 'group_number': groups[g['id']],
                    'person_a': g.get('person_a', ''), 'person_b': g.get('person_b', ''),
                    'frame_a': g.get('frame_a'), 'frame_b': g.get('frame_b'),
                    'repaired_a': g.get('repaired_a'), 'repaired_b': g.get('repaired_b'),
                    'needs_review': g.get('needs_review', False), 'generated': generated,
                    'clean_reviewed': all(g.get('reference_reviews', {}).get(side, {}).get('clean') for side in ('a', 'b'))})
            items.extend(project_items)
            projects.append({'id': p['id'], 'name': p['name'], 'phase': p.get('phase'),
                             'groups': len(groups), 'generated': sum(i['status'] == 'downloaded' for i in project_items),
                             'running': sum(i['status'] in ('running', 'submitted', 'submission_unknown', 'audio_running') for i in project_items),
                             'poster_frame': next((g.get('frame_a') for g in p.get('groups', [])), None)})
        # Include independent jobs in the same library and postproduction linkage.
        from .video_queue import VideoQueue
        queue = getattr(self, '_video_queue', None) or VideoQueue(self._service)
        for item in queue.library_items():
            items.append(item)
            for file in (item.get('path'), item.get('archive_path')):
                if file:
                    source_links[str(Path(file).resolve()).casefold()] = item
            if item['kind'] == 'generation':
                for group in all_groups:
                    if group['project_id'] == item['project_id'] and group['group_id'] == item['group_id'] and item['status'] in ('downloaded', 'completed'):
                        group['generated'] += 1
                for project in projects:
                    if project['id'] == item['project_id']:
                        project['generated'] += int(item['status'] == 'downloaded')
                        project['running'] += int(item['status'] in ('running', 'submitted', 'submission_unknown', 'submitting', 'tracking'))
        from .scene_qc import SceneQC, library_versions
        items.extend(library_versions(self._service.projects.root))
        review_path = self._service.projects.root / 'workbench-reviews.json'
        reviews = read_json(review_path) if review_path.exists() else {}
        assembly_sources = {i['sha256']: i for i in items if i['kind'] == 'assembly' and i.get('sha256')}
        source_ids = {item['id']: item for item in items}
        qc = SceneQC(self._service.projects.root, self._service.config)
        has_ledgers = any(qc.folder.glob('*.json'))
        for item in items:
            record = qc.library_record(item, has_ledgers)
            item['qc_status'] = record.get('status', 'pending')
            item['qc_scene_sheet_id'] = record.get('scene_sheet_id') or item.get('scene_sheet_id')
            item['ai_triage'] = (record.get('ai_triage') or {}).get('triage_level')
            if item['kind'] in BRIDGE_KINDS and item.get('sha256'):
                assembly_sources.setdefault(item['sha256'], item)
        from .publication_history import PublicationHistory
        from . import wan_video
        qc_sheets = None
        manifests = [manifest for _, manifest in self._post_manifests()]
        lineages = {job['outputSha256']: job.get('sourceSha256') or job.get('source_sha256') for manifest in manifests
                    for job in manifest.get('jobs', []) if job.get('outputSha256')}
        from .publication_center import library_stages
        publications = PublicationHistory(self._service.projects.root, lineages=lineages)
        stages = library_stages(self._service.projects.root, publications)
        for manifest in manifests:
            for job in manifest.get('jobs', []):
                linkage = job.get('workbench', {})
                source_sha = job.get('sourceSha256') or job.get('source_sha256')
                parent = (source_ids.get(linkage.get('item_id')) or source_links.get(str(Path(job['source']).resolve()).casefold())
                          or assembly_sources.get(source_sha, {}))
                key = f"post:{manifest['id']}:{job['id']}"
                quality = job.get('quality', {})
                review = reviews.get(key, {})
                accepted = review.get('accepted') and review.get('sha256') == job.get('outputSha256')
                output = Path(job.get('output') or '')
                model = parent.get('model') or linkage.get('model') or job.get('model')
                sheet_id = parent.get('scene_sheet_id') or linkage.get('scene_sheet_id') or job.get('scene_sheet_id')
                qc_sheet = parent.get('qc_scene_sheet_id')
                if not model and any('万相3.0' in name for name in (output.name, Path(job['source']).name)):
                    model = wan_video.MODEL
                if not parent and source_sha and has_ledgers:
                    if qc_sheets is None:
                        qc_sheets = {}
                        for path in qc.folder.glob('*.json'):
                            try:
                                record = read_json(path)
                            except (OSError, ValueError):
                                continue
                            if isinstance(record, dict) and record.get('sha256') and record.get('scene_sheet_id'):
                                qc_sheets.setdefault(record['sha256'].lower(), set()).add(record['scene_sheet_id'])
                    matches = qc_sheets.get(source_sha.lower(), set())
                    if len(matches) == 1:
                        qc_sheet = next(iter(matches))
                if accepted:
                    stat = output.stat() if output.is_file() else None
                    accepted = bool(stat and review.get('file_size') == stat.st_size and review.get('mtime_ns') == stat.st_mtime_ns)
                items.append({'id': key, 'kind': 'post', 'project_id': parent.get('project_id') or linkage.get('project_id'),
                              'label': (parent['label'] + ' · 后期') if parent.get('kind') in BRIDGE_KINDS else None,
                              'project_name': parent.get('project_name') or Path(manifest['batch']).name,
                              'group_id': parent.get('group_id') or linkage.get('group_id'), 'group_number': parent.get('group_number') or
                              int((re.search(r'第(\d+)组', Path(job['source']).name) or [None, '0'])[1]),
                              'group_ids': parent.get('group_ids') or linkage.get('group_ids'),
                              'source_id': parent.get('id'), 'source_path': job['source'],
                              'scene_sheet_id': sheet_id, 'sheet_revision': parent.get('sheet_revision'), 'model': model,
                              'provider': parent.get('provider') or linkage.get('provider') or job.get('provider'),
                              'source_kind': parent.get('kind'), 'qc_status': parent.get('qc_status'),
                              'qc_scene_sheet_id': qc_sheet,
                              'width': job.get('media', {}).get('width') or parent.get('width'),
                              'height': job.get('media', {}).get('height') or parent.get('height'),
                              'resolution': parent.get('resolution'),
                              'source_sha256': source_sha, 'output_sha256': job.get('outputSha256'),
                              'stages': stages.get(job.get('outputSha256'), []) if stages is not None else None,
                              'publication': publications.find(job.get('outputSha256'), source_sha, include_drafts=True),
                              'batch_id': manifest['id'], 'job_id': job['id'], 'status': job.get('status'), **diagnostics(job),
                              'path': job.get('output'), 'available': bool(job.get('output') and Path(job['output']).is_file()),
                              'duration': job.get('media', {}).get('duration'),
                              'created_at': job.get('updatedAt') or job.get('createdAt', 0),
                              'profile': manifest.get('profile', {}).get('profileVersion'),
                              'captions': bool(job.get('captions')), 'accepted': bool(accepted),
                              'review_note': quality.get('speechCaptionReviewNote') or review.get('note', ''),
                              'review_required': not accepted, 'quality': quality, 'error': job.get('error'),
                              'poster_frame': parent.get('poster_frame')})
        runs = []
        for path in self._post_run_root().glob('*/state.json'):
            try:
                run = read_json(path)
                if run.get('status') == 'running' and time.time() - run.get('heartbeat', 0) > 90:
                    run = {**run, 'status': 'interrupted', 'message': '后期进程已中断，重新选择原条目继续即可'}
                runs.append(run)
            except (OSError, ValueError):
                pass
        trash = trash_records(self._service)
        for g in all_groups:
            g['trashed'] = group_key(g['project_id'], g['group_id']) in trash
        for item in items:
            item['trashed'] = 'media:' + item['id'] in trash
        items.sort(key=lambda i: i.get('created_at') or 0, reverse=True)
        # Follow immutable parent IDs, including through recycled intermediate versions.
        roots, superseded = {}, set()
        for item in items:
            parent = item
            while parent.get('parent_id') in source_ids:
                parent = source_ids[parent['parent_id']]
                if item.get('available') and not item['trashed']:
                    superseded.add(parent['id'])
            roots[item['id']] = parent['id']
        latest = set()
        for item in items:
            root = roots[item['id']]
            item['has_children'] = item['id'] in superseded
            item['is_latest_version'] = not item['has_children'] and root not in latest
            if item['is_latest_version'] and item.get('available') and not item['trashed']:
                latest.add(root)
        from .scene_sheet import SceneSheets
        scene_projects = []
        if (qc.root / 'scene-sheets').is_dir():
            scene_projects = [{'id': 'scene-' + s['id'], 'name': s['name'], 'batch_name': s.get('batch_name', ''),
                               'archived': bool(s.get('archived'))}
                              for s in SceneSheets(qc.root).sheets()]
        return {'items': items, 'projects': projects, 'scene_projects': scene_projects, 'groups': all_groups, 'runs': sorted(runs, key=lambda r: r.get('started_at', 0), reverse=True),
                'post_available': (self._post_root() / 'postprocess.py').is_file()}

    def workbench_tasks(self):
        """Read all saved submission rounds, without querying/retrying provider jobs."""
        from .compshare import channel_for
        items, seen = [], set()
        for item in self.workbench_library()['items']:
            if item['kind'] != 'generation':
                continue
            provider = channel_for(item.get('model'))
            identity = (provider, item.get('submit_id') or item.get('task_id') or item['id'])
            if identity in seen:
                continue
            seen.add(identity)
            status, phase = item['status'], item.get('queue_phase')
            tracking = item.get('tracking', {})
            if status in ('failed', 'canceled', 'cancelled', 'completed_no_resource'):
                category, label = 'failed', '已取消' if status in ('canceled', 'cancelled') else '失败'
            elif phase == 'retry_wait':
                category, label = 'running', '正在自动重试下载' if tracking.get('stage') == 'download' else '连接中断 · 自动重试'
            elif phase in ('downloading', 'assembling'):
                category, label = 'running', '正在下载' if phase == 'downloading' else '正在合并原片'
            elif phase == 'tracking' and tracking.get('stale'):
                category, label = 'running', '正在同步 · 上次状态已过期'
            elif phase == 'attention':
                category, label = 'attention', ('自动重试多次未成功' if tracking.get('retry_exhausted') else
                                              '已生成 · 下载待处理' if status == 'completed' else
                                              '状态同步中断 · 需处理' if tracking.get('stale') else '需处理')
            elif status == 'downloaded' and item['available']:
                category, label = 'completed', ('完整原片已就绪' if item.get('complete_ready') else '分段已下载 · 等待其余分段') if item.get('job_id') else '已完成'
            elif status == 'completed':
                category, label = 'attention', '已生成 · 下载待处理' if item.get('error') else '已生成 · 等待下载'
            elif phase == 'attention' or status in ('submission_unknown', 'requires_manual_review', 'downloaded', 'node_create_unknown'):
                category, label = 'attention', '本地视频缺失' if status == 'downloaded' else '待核查'
            elif status in ('draft', 'preparing', 'needs_review', 'awaiting_approval'):
                category, label = 'draft', '待检查图片' if status == 'needs_review' else '准备中' if status == 'preparing' else '待提交'
                if item.get('scene_sheet_id'):
                    label = {'needs_review': '待核对素材', 'awaiting_approval': '待确认费用'}.get(phase, label)
            else:
                category, label = 'running', '提交中' if status == 'submitting' else '生成中'
            items.append({**item, 'provider': provider, 'provider_label': {'compshare': '优云智算 H3', 'wan': '万相 3.0'}.get(provider, '即梦'),
                          'category': category, 'status_label': label,
                          'submitted': bool(item.get('submit_id') or item.get('task_id'))})
        return {'items': items}

    def workbench_legacy_resume(self, item_id):
        """Explicitly query/download an existing legacy round, never submit it."""
        from types import SimpleNamespace
        from .compshare import GenerationWorkflow, channel_for
        from .generation import CanvasError
        from .project_run import workflow_lock
        item = self._library_item(item_id)
        if item['kind'] != 'generation' or item.get('job_id'):
            raise ValueError('请选择旧版已提交任务')
        pid = item['project_id']
        with workflow_lock(Path(self._service.projects.get(pid)['directory'])):
            project = self._service.projects.get(pid)
            rounds = list(enumerate(project.get('generation_history', []))) + [(-1, project.get('generation', {}))]
            match = next(((index, cfg) for index, cfg in rounds for gid, task in cfg.get('tasks', {}).items()
                          if task.get('submit_id') and
                          media_identity('generation', pid, gid, task, f'generation:{pid}:{index}:{gid}') == item_id), None)
            if match is None:
                raise ValueError('原提交记录已变化，请刷新任务列表')
            index, cfg = match
            tasks = list(cfg.get('tasks', {}).values())
            if any(t.get('status', '').startswith('audio_') for t in tasks):
                raise ValueError('此旧轮次仍有配音阶段任务，继续可能产生新的视频提交；请先核对原任务')
            if channel_for(cfg.get('model')) == 'compshare' and any(t.get('submit_id') and t.get('status') not in ('downloaded', 'failed', 'canceled', 'cancelled') and not t.get('task_id') for t in tasks):
                raise ValueError('原 H3 提交尚无平台任务 ID，请先核对平台记录；不会重新生成')
            # The workflow sees only the selected round. Saves retain the active
            # round, other history, and original submission snapshots untouched.
            view = copy.deepcopy(project)
            view['generation'] = copy.deepcopy(cfg)
            def get(identifier):
                if identifier != pid:
                    raise ValueError('任务项目不匹配')
                return copy.deepcopy(view)
            def save(updated):
                nonlocal view
                latest = self._service.projects.get(pid)
                if index == -1:
                    latest['generation'] = copy.deepcopy(updated['generation'])
                else:
                    latest['generation_history'][index] = copy.deepcopy(updated['generation'])
                self._service.projects.save(latest)
                view = copy.deepcopy(updated)
            flow = GenerationWorkflow(SimpleNamespace(config=self._service.config,
                                                      projects=SimpleNamespace(get=get, save=save)))
            query_error = None
            try:
                flow.refresh(pid)
            except CanvasError as exc:
                query_error = exc
            result = flow.download(pid)
            if query_error:
                raise query_error
            states = [t.get('status') for t in result['generation'].get('tasks', {}).values() if t.get('submit_id')]
            running = any(state not in ('downloaded', 'failed', 'canceled', 'cancelled', 'completed_no_resource') for state in states)
            return {'message': '原任务仍在生成，稍后可继续查询此旧轮次' if running else '此旧轮次查询结束，可用视频已保存，失败项请查看任务记录'}

    def workbench_group_image(self, project_id, group_id, side):
        """Global browser reads explicit project assets without switching the active project."""
        from .projects import original_frame, project_asset
        from PIL import Image
        import io
        p = self._service.projects.get(project_id)
        g = next((g for g in p['groups'] if g['id'] == group_id), None)
        if not g or side not in ('a', 'b'):
            raise ValueError('图片组不存在')
        path = (project_asset(p, g['repaired_' + side]) if g.get('repaired_' + side) else
                original_frame(p, g['frame_' + side], self._service.config['ffmpeg'], self._service.config['ffprobe']))
        with Image.open(path) as source:
            im = source.convert('RGB'); im.thumbnail((700, 500))
            buf = io.BytesIO(); im.save(buf, format='JPEG', quality=88)
        return {'url': 'data:image/jpeg;base64,' + base64.b64encode(buf.getvalue()).decode('ascii')}

    def workbench_history_reference(self, item_id, sha256):
        item = self._library_item(item_id)
        refs = item.get('references', []) + [r for part in item.get('parts', []) for r in part.get('references', [])]
        ref = next((r for r in refs if r.get('sha256') == sha256), None)
        if not ref or not ref.get('path'):
            raise ValueError('历史记录没有这份参考素材')
        path = Path(ref['path'])
        from .generation import _sha
        if not path.is_file() or _sha(path) != sha256:
            raise ValueError('历史参考文件已移动或变化，不能当作原提交素材展示')
        from .media_server import MediaServer
        if not hasattr(self, '_media_server'):
            self._media_server = MediaServer()
        return {'url': self._media_server.register(path)}

    def workbench_select_global_groups(self, project_id, group_ids):
        from .project_run import workflow_lock
        with self.lock:
            self._idle()
            p = self._service.projects.get(project_id)
            with workflow_lock(Path(p['directory'])):
                p = self._service.projects.get(project_id)
                known = {g['id'] for g in p['groups']}
                if not group_ids or len(set(group_ids)) != len(group_ids) or not set(group_ids).issubset(known):
                    raise ValueError('所选图片组已变化，请刷新')
                for g in p['groups']:
                    g['selected'] = g['id'] in group_ids
                self._service.projects.save(p)
                self.version += 1
        return True

    def _library_item(self, item_id):
        item = next((i for i in self.workbench_library()['items'] if i['id'] == item_id), None)
        if not item:
            raise ValueError('素材记录已变化，请刷新')
        return item

    def workbench_media(self, item_id, expected_digest=None):
        item = self._library_item(item_id)
        if not item.get('available'):
            raise ValueError('视频尚未下载，或本地文件已移动')
        from .media_server import MediaServer
        if not hasattr(self, '_media_server'):
            self._media_server = MediaServer()
        path = item.get('preview_path') or item['path']
        if expected_digest:
            from .projects import file_digest
            if item.get('output_sha256') != expected_digest or file_digest(Path(item['path'])) != expected_digest:
                raise ValueError('本地文件与发布记录不一致，请核对成片')
            path = item['path']
        return {'url': self._media_server.register(path), 'path': item['path']}

    def workbench_reveal(self, item_id, prefer_preview=False):
        item = self._library_item(item_id)
        path = Path(item.get('path') or '').resolve()
        if not path.is_file():
            raise ValueError('文件不存在')
        if prefer_preview and item['kind'] == 'repair':
            from .audio_repair import make_preview
            path = make_preview(path, self._service.config)
        if os.name == 'nt':
            subprocess.Popen(['explorer.exe', '/select,', str(path)])
        elif sys.platform == 'darwin':
            subprocess.Popen(['open', '-R', str(path)])
        else:
            subprocess.Popen(['xdg-open', str(path.parent)])
        return True

    def workbench_review(self, item_id, accepted):
        from .video_archive import digest
        with self.lock:
            item = self._library_item(item_id)
            if item['kind'] != 'post' or item.get('status') != 'complete' or not item.get('available') or type(accepted) is not bool:
                raise ValueError('只能验收已导出的后期成片')
            manifest = read_json(self._post_root() / 'batches' / item['batch_id'] / 'manifest.json')
            job = next(j for j in manifest['jobs'] if j['id'] == item['job_id'])
            checksum = digest(item['path'])
            if checksum != job.get('outputSha256'):
                raise ValueError('成片已被修改，请先核对，不覆盖历史验收')
            path = self._service.projects.root / 'workbench-reviews.json'
            data = read_json(path) if path.exists() else {}
            stat = Path(item['path']).stat()
            data[item_id] = {'accepted': accepted, 'sha256': checksum, 'at': time.time(),
                             'file_size': stat.st_size, 'mtime_ns': stat.st_mtime_ns}
            save_json(path, data)
            return True

    def workbench_captions(self, item_id):
        item = self._library_item(item_id)
        if item['kind'] != 'post':
            raise ValueError('请选择后期视频')
        manifest = read_json(self._post_root() / 'batches' / item['batch_id'] / 'manifest.json')
        job = next(j for j in manifest['jobs'] if j['id'] == item['job_id'])
        cap = job.get('captions')
        if not cap:
            return {'text': '', 'revision': None}
        content = Path(cap['path']).read_bytes()
        return {'text': content.decode('utf-8-sig'), 'revision': hashlib.sha256(content).hexdigest()}

    def workbench_post_settings(self):
        path = self._post_root() / '流程配置.json'
        if not path.is_file():
            return {'available': False, 'message': '未找到本机后期处理程序'}
        cfg = read_json(path)
        return {'available': True, 'asr_network': self._post_network(), 'profile': cfg['profileVersion'], 'audio': cfg['audio'],
                'captions': cfg['captions'], 'output_root': cfg['outputRoot'], 'bgm': Path(cfg['bgmPath']).name}

    def workbench_start_post(self, item_ids, recognize=True, caption_edit=None):
        return self._launch_post(item_ids, recognize, caption_edit)

    def _launch_post(self, item_ids, recognize, caption_edit, retry=None):
        with self.lock, _post_launch_lock:
            if not isinstance(item_ids, list) or not item_ids or len(item_ids) > 100:
                raise ValueError('请选择1–100条视频')
            library = self.workbench_library()
            if any(r['status'] == 'running' for r in library['runs']):
                raise ValueError('已有后期批次正在处理，请等待完成')
            known = {i['id']: i for i in library['items']}
            if len(set(item_ids)) != len(item_ids) or any(i not in known for i in item_ids):
                raise ValueError('所选视频已变化，请刷新')
            root = self._post_root()
            cfg = read_json(root / '流程配置.json')
            if recognize and cfg.get('captions', {}).get('provider', 'Aliyun') != 'Aliyun':
                raise ValueError('请使用当前阿里云真实时间轴配置')
            if cfg['audio'].get('engine') != 'local-spatial':
                raise ValueError('当前后期默认配置须为本地空间效果')
            requests, sources = [], set()
            allowed = Path(cfg['inputRoot']).resolve()
            for key in item_ids:
                item = known[key]
                if item.get('trashed'):
                    raise ValueError('所选视频已移入回收站，请先恢复')
                if item.get('has_audio') is False:
                    raise ValueError('所选原片没有音轨，无法进入对白后期')
                source = item.get('source_path') if item['kind'] == 'post' else item.get('archive_path')
                wan_raw = item['kind'] == 'generation' and item.get('model') == 'wan3.0-video'
                if (item['kind'] in BRIDGE_KINDS or wan_raw) and (item.get('available') or (wan_raw and source)):
                    from .video_archive import digest
                    import shutil
                    original = Path(item['path'] if item.get('available') else source)
                    checksum = digest(original)
                    if checksum != item.get('sha256') and (not wan_raw or item.get('sha256')):
                        raise ValueError('原片内容已变化，请先重新核对')
                    archive = bridge_path(allowed, item, bridge_channel(item, known), checksum)
                    if not archive.resolve().is_relative_to((allowed / '工作台原片').resolve()) or not archive.resolve().is_relative_to(allowed):
                        raise ValueError('原片归档目录无效')
                    archive.parent.mkdir(parents=True, exist_ok=True)
                    from .project_run import workflow_lock
                    with workflow_lock(self._service.projects.root):
                        if not archive.exists():
                            temp = archive.with_suffix('.' + uuid.uuid4().hex + '.tmp')
                            try:
                                shutil.copy2(original, temp)
                                if digest(temp) != checksum:
                                    raise ValueError('归档期间原片已变化')
                                temp.replace(archive)
                            finally:
                                temp.unlink(missing_ok=True)
                        if digest(archive) != checksum:
                            raise ValueError('拼接原片归档校验失败')
                    source = str(archive)
                if not source or not Path(source).is_file() or not Path(source).resolve().is_relative_to(allowed):
                    raise ValueError('所选视频尚未归档或原片已移动，请先完成下载归档')
                if source in sources:
                    continue
                sources.add(source)
                from .video_archive import digest
                source_sha = digest(source)
                if item['kind'] == 'post' and item.get('source_sha256') and source_sha != item['source_sha256']:
                    raise ValueError('原片已变化，不能继续原后期任务')
                linked = [r for r in known.values() if r['kind'] == 'post' and
                          (r.get('source_id') == key or r.get('source_path') == source or r['id'] == key)
                          and r.get('source_sha256') == source_sha]
                if retry:
                    if (not item.get('asr_blocked') or retry['task_id'] != item.get('asr_task_id')
                            or source_sha != retry['source_sha256'] or any(
                                r.get('captions') or r.get('asr_status') == 'complete' or
                                (r.get('asr_blocked') and r.get('asr_task_id') != retry['task_id']) for r in linked)):
                        raise ValueError('识别状态已变化或已有字幕，请刷新后核对原任务')
                    retry.update(batch_id=item['batch_id'], job_id=item['job_id'])
                elif recognize and not caption_edit and any(r.get('asr_blocked') for r in linked) and not any(
                        r.get('captions') or r.get('asr_status') == 'complete' for r in linked):
                    raise ValueError('识别结果不明，请核对旧任务后使用单条重新识别，未上传音频')
                requests.append({'source': source, 'source_sha256': source_sha, 'item_id': key, 'project_name': item.get('project_name'),
                                 'project_id': item.get('project_id'),
                                 'group_id': item.get('group_id'), 'group_ids': item.get('group_ids')})
                if item['kind'] == 'post' and item['status'] == 'failed' and not retry and not caption_edit:
                    requests[-1]['resume'] = {'batch_id': item['batch_id'], 'job_id': item['job_id']}
            if caption_edit:
                if len(item_ids) != 1 or not isinstance(caption_edit.get('text'), str) or len(caption_edit['text']) > 200000:
                    raise ValueError('每次只编辑一条视频的字幕')
                original = self.workbench_captions(item_ids[0])
                if original['revision'] != caption_edit.get('revision'):
                    raise ValueError('字幕已变化，请重新打开后编辑')
                if recognize:
                    raise ValueError('字幕修订不应重新识别')
                check = self.workbench_check_srt(item_ids[0], caption_edit['text'])
                if check['issues']:
                    raise ValueError(check['issues'][0])
            run_id = uuid.uuid4().hex
            folder = self._post_run_root() / run_id
            state = {'id': run_id, 'status': 'running', 'started_at': time.time(), 'heartbeat': time.time(),
                     'count': len(requests), 'message': '正在准备后期', 'item_ids': item_ids}
            save_json(folder / 'state.json', state)
            save_json(folder / 'config.json', cfg)
            save_json(folder / 'request.json', {'items': requests, 'recognize': bool(recognize),
                      'caption_edit': caption_edit, 'runtime': str(root), 'state': state,
                      'network': self._post_network(), 'retry': retry})
            try:
                log = (folder / 'runner.log').open('wb')
                try:
                    subprocess.Popen([cfg['tools']['python'], '-X', 'utf8', str(Path(__file__).with_name('post_runner.py')),
                                      str(folder / 'request.json')], cwd=root, stdout=log, stderr=log,
                                     creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                finally:
                    log.close()
            except Exception as exc:
                save_json(folder / 'state.json', {**state, 'status': 'failed', 'message': str(exc)})
                raise
            return state

    def workbench_enter_generation(self, project_id, group_ids):
        """Explicit 'go generate' prepares a fresh round only after terminal jobs."""
        from .project_run import workflow_lock
        from .compshare import channel_for
        from .h3_baseline import apply_baseline, uses_haoge
        with self.lock:
            self._idle()
            if self.current != project_id:
                raise ValueError('项目已切换')
            p = self._service.projects.get(project_id)
            with workflow_lock(Path(p['directory'])):
                p = self._service.projects.get(project_id)
                known = {g['id']: g for g in p['groups']}
                if not group_ids or len(set(group_ids)) != len(group_ids) or not set(group_ids).issubset(known):
                    raise ValueError('请先选择有效的图片组')
                if any(not known[gid].get('selected') for gid in group_ids):
                    raise ValueError('图片组选择已变化，请刷新后重试')
                cfg = p.get('generation', {})
                tasks = list(cfg.get('tasks', {}).values())
                archived = False
                if tasks and all(t.get('status') in ('downloaded', 'failed', 'canceled') for t in tasks):
                    provider = cfg.get('provider') or channel_for(cfg.get('model'))
                    p = self._generation.new_round(project_id)
                    p = self._generation.select_channel(project_id, provider)
                    archived = True
                elif not tasks and cfg.get('model') in ('MiniMax-H3', 'minimax-h3-lite') and uses_haoge(p) and (not cfg.get('baseline_id') or cfg.get('baseline_id') == 'h3-first-v1' and not cfg.get('dialogue_policy')):
                    apply_baseline(p)
                    self._service.projects.save(p)
                self.version += 1
                return {'ready': True, 'archived_previous_round': archived,
                        'has_tasks': bool(p.get('generation', {}).get('tasks'))}

    def workbench_apply_h3_baseline(self, project_id):
        with self.lock:
            self._idle()
            if self.current != project_id:
                raise ValueError('项目已切换')
            result = self._agent.workflow.execute(project_id, 'apply_h3_baseline')
            self.version += 1
            return result

    def workbench_clean_groups(self, project_id, group_ids):
        """One explicit cleanup action, using the existing visual agent and local repair."""
        with self.lock:
            self._idle()
            if self.current != project_id:
                raise ValueError('项目已切换')
            p = self._service.projects.get(project_id)
            if not group_ids or len(set(group_ids)) != len(group_ids) or not set(group_ids).issubset({g['id'] for g in p['groups']}):
                raise ValueError('请选择有效的图片组')
            if any(has_tasks(p, gid) for gid in group_ids):
                raise ValueError('本组已有生成草稿或任务，请先新建轮次再清理，旧视频保留')
            if not self._agent.connection_state().get('connected'):
                raise ValueError('Agent 已断开，请在右侧重新连接；也可使用手动框选修复')
            return self._agent.send(project_id,
                '请只处理本次指定图片组的A、B两图：逐图查看，去除水印和叠加字幕，使用本地repair_region修复，再逐图复看并record_reference_review记录。'
                '没有水印字幕的图直接跳过并记录。场景内招牌不清除。不要生成视频，不修改台词或音色。',
                AGENT_MODEL, AGENT_EFFORT, group_ids)

    def workbench_generation_preview(self, project_id, group_ids, config):
        with self.lock:
            self._idle()
            if self.current != project_id:
                raise ValueError('项目已切换')
            flow = self._agent.workflow
            flow.execute(project_id, 'configure_generation', config)
            self.version += 1
            return flow.execute(project_id, 'generation_preflight', {'group_ids': group_ids})

    def workbench_reference(self, project_id, group_id, token, sha256):
        if self.current != project_id:
            raise ValueError('项目已切换')
        sheet = self._agent.workflow.execute(project_id, 'execution_sheet', {'group_id': group_id})
        ref = next((r for r in sheet.get('role_bindings', []) if r['token'] == token and r['sha256'] == sha256), None)
        if ref is None:
            raise ValueError('参考素材已变化，请重新检查实际输入')
        from .media_server import MediaServer
        if not hasattr(self, '_media_server'):
            self._media_server = MediaServer()
        return {'url': self._media_server.register(ref['path'])}

    def workbench_reference_review(self, project_id, group_id, side, sha256, clean):
        with self.lock:
            self._idle()
            if self.current != project_id:
                raise ValueError('项目已切换')
            result = self._agent.workflow.execute(project_id, 'record_reference_review',
                {'group_id': group_id, 'side': side, 'sha256': sha256, 'clean': clean})
            self.version += 1
            return result

    def workbench_prepare(self, project_id, group_ids, config):
        with self.lock:
            self._idle()
            if self.current != project_id:
                raise ValueError('项目已切换')
            if not group_ids:
                raise ValueError('请先选择图片组')
        def prepare():
            flow = self._agent.workflow
            flow.execute(project_id, 'configure_generation', config)
            preflight = flow.execute(project_id, 'generation_preflight', {'group_ids': group_ids})
            if preflight['errors']:
                raise ValueError('；'.join(e['message'] for e in preflight['errors']))
            flow.execute(project_id, 'prepare_batch', {'group_ids': group_ids})
            flow.execute(project_id, 'quote_batch')
            flow.execute(project_id, 'request_submission')
            return '草稿与费用确认卡已准备好，请核对后提交'
        return self._start(prepare)

    def workbench_update_group(self, project_id, group_id, fields):
        with self.lock:
            self._idle()
            if self.current != project_id:
                raise ValueError('项目已切换')
            summary = self._agent.workflow.summary(project_id)
            result = self._agent.workflow.execute(project_id, 'update_groups', {
                'expected_revision': summary['revision'], 'updates': [{'group_id': group_id, **fields}]})
            self.version += 1
            return result


class PostWorkbench(WorkbenchMixin):
    """The same explicit-scope postproduction operations for the embedded Agent."""
    def __init__(self, service):
        self._service = service
        self.lock = threading.RLock()
