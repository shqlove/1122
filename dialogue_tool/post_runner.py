"""Standalone postproduction worker; continues when the workbench window closes."""
import copy
import json
from pathlib import Path
import sys
import threading
import time


def main():
    request_file = Path(sys.argv[1]).resolve()
    request = json.loads(request_file.read_text(encoding='utf-8'))
    runtime = Path(request['runtime'])
    sys.path[:0] = [str(Path(__file__).with_name('post_runtime')), str(runtime / '.deps'), str(runtime)]
    import postprocess as p
    p.HERE = runtime
    from media_pipeline import save_json, sha256, parse_srt
    state, state_file = request['state'], request_file.with_name('state.json')
    guard = threading.RLock()
    done = threading.Event()
    def update(**values):
        with guard:
            state.update(values, heartbeat=time.time())
            save_json(state_file, state)
    def heartbeat():
        while not done.wait(10):
            update()
    threading.Thread(target=heartbeat, daemon=True).start()
    try:
        with p.locked(runtime / 'workbench-worker.lock'):
            cfg = p.configured(request_file.with_name('config.json'))
            prior = []
            for old in (runtime / 'batches').glob('*/manifest.json'):
                saved = p.load(old)
                prior.extend(dict(j, saved_audio=saved.get('profile', {}).get('audio')) for j in saved.get('jobs', []))
            retry = request.get('retry')
            edit = request.get('caption_edit')
            if retry and (len(request['items']) != 1 or edit or not request['recognize']):
                raise ValueError('重试只限确认的单条原片')
            if edit:
                cfg = copy.deepcopy(cfg)
                cfg['profileVersion'] += '-captions-' + state['id'][:8]
            scopes = {}
            entries = []
            errors = []
            for entry in request['items']:
                try:
                    if entry.get('source_sha256') and sha256(entry['source']) != entry['source_sha256']:
                        raise ValueError('所选原片在启动后被修改，请重新核对')
                    if retry:
                        batch, job_id = retry['batch_id'], retry['job_id']
                        if (entry['item_id'] != f'post:{batch}:{job_id}' or not batch.isalnum()
                                or entry['source_sha256'] != retry['source_sha256']):
                            raise ValueError('原片或重试范围已变化')
                        path = runtime / 'batches' / batch / 'manifest.json'
                        if any(j.get('sourceSha256') == retry['source_sha256'] and
                               (j.get('captions') or j.get('aliyun', {}).get('status') == 'complete'
                                or (j.get('aliyun', {}).get('status') in ('submitting', 'uncertain') and
                                    j['aliyun'].get('task_id') != retry['task_id'])) for j in prior):
                            raise ValueError('同源识别记录已更新，请重新核对，未上传音频')
                        current = p.get_job(p.checked_manifest(path), job_id)
                        if current['source'] != entry['source'] or current.get('aliyun', {}).get('task_id') != retry['task_id']:
                            raise ValueError('旧任务已变化，未重新提交')
                        scopes[path] = {job_id}
                        entries.append((path, job_id, entry['project_name']))
                        continue
                    resume = entry.get('resume')
                    if resume and not edit:
                        batch, job_id = resume['batch_id'], resume['job_id']
                        if not batch.isalnum() or entry.get('item_id') != f'post:{batch}:{job_id}':
                            raise ValueError('后期版本编号无效')
                        path = runtime / 'batches' / batch / 'manifest.json'
                        current = p.get_job(p.checked_manifest(path), job_id)
                        if current['source'] != entry['source'] or current['sourceSha256'] != entry['source_sha256']:
                            raise ValueError('后期版本对应原片已变化')
                        if current.get('captions') or current.get('aliyun', {}).get('status') == 'complete':
                            scopes.setdefault(path, set()).add(job_id)
                            entries.append((path, job_id, entry['project_name']))
                            continue
                    path = p.plan(entry['source'], cfg)
                    with p.locked(path.parent / 'batch.lock'):
                        manifest = p.checked_manifest(path)
                        job = next(j for j in manifest['jobs'] if j['source'] == entry['source'] and
                                   (not entry.get('source_sha256') or j['sourceSha256'] == entry['source_sha256']))
                        title = entry.get('project_name') or Path(entry['source']).stem
                        exact = [j for j in prior if j.get('sourceSha256') == job['sourceSha256'] and
                                 (j['source'] == job['source'] or (entry.get('item_id') and
                                  j.get('workbench', {}).get('item_id') == entry['item_id']))]
                        exact.sort(key=lambda j: j.get('updatedAt', j.get('createdAt', 0)), reverse=True)
                        if not edit and not job.get('captions'):
                            previous = next((j for j in exact if j.get('captions')), None)
                            if previous:
                                cap = previous['captions']
                                if sha256(cap['path']) != cap['sha256']:
                                    raise ValueError('已有字幕被修改，请核对原记录')
                                # Rebuild automatic timing groups from cached words when
                                # the grouping rule changes; never reuse obsolete cuts.
                                regroup = (cap.get('provider') == 'Aliyun' and not cap.get('userEdited') and
                                           cap.get('segmentation') != cfg['captions'].get('segmentation') and
                                           previous.get('aliyun', {}).get('status') == 'complete')
                                if not regroup:
                                    job['captions'] = copy.deepcopy(cap)
                                job['chatcut'] = copy.deepcopy(previous.get('chatcut', {}))
                                if job.get('aliyun') and job['aliyun'] != previous.get('aliyun'):
                                    job.setdefault('aliyun_attempts', []).append(job['aliyun'])
                                job['aliyun'] = copy.deepcopy(previous.get('aliyun', {}))
                            elif exact:
                                job['chatcut'] = copy.deepcopy(exact[0].get('chatcut', {}))
                                complete = next((j['aliyun'] for j in exact if
                                                 j.get('aliyun', {}).get('status') == 'complete'), None)
                                if complete and job.get('aliyun', {}).get('status') != 'complete':
                                    if job.get('aliyun'):
                                        job.setdefault('aliyun_attempts', []).append(job['aliyun'])
                                    job['aliyun'] = copy.deepcopy(complete)
                                elif request['recognize'] and not complete and any(
                                        j.get('aliyun', {}).get('status') in ('submitting', 'uncertain') for j in exact):
                                    raise ValueError('同源识别结果不明，未自动重新上传')
                        if not job.get('workbench') or not entry.get('item_id','').startswith('post:'):
                            job['workbench'] = {k: entry.get(k) for k in ('project_id', 'group_id', 'group_ids', 'item_id')}
                        if edit and exact:
                            old_audio = next((j.get('spatial') for j in exact if j.get('spatial') and
                                             j.get('saved_audio') == cfg['audio'] and
                                             j.get('spatial', {}).get('sourceSha256') == job['sourceSha256']), None)
                            if old_audio and Path(old_audio['path']).is_file() and sha256(old_audio['path']) == old_audio['sha256']:
                                job['spatial'] = copy.deepcopy(old_audio)
                        if edit:
                            subtitle = request_file.with_name('edited.srt')
                            subtitle.write_text(edit['text'], encoding='utf-8', newline='')
                            cues = parse_srt(subtitle, job['media']['duration'])
                            job['captions'] = {'path': str(subtitle), 'sha256': sha256(subtitle), 'provider': (job.get('captions') or {}).get('provider', cfg['captions']['provider']),
                                               'projectId': job.get('chatcut', {}).get('projectId'), 'cueCount': len(cues),
                                               'userEdited': True}
                        p.save_json(path, manifest)
                        scopes.setdefault(path, set()).add(job['id'])
                        entries.append((path, job['id'], title))
                except Exception as exc:
                    errors.append({'title': entry.get('project_name') or Path(entry['source']).stem,
                                   'error': str(exc), 'item_id': entry.get('item_id')})
            update(manifests=[str(v) for v in scopes])
            counts = {'failed': len(errors)} if errors else {}
            total = len(request['items'])

            def progress(stage, index, title):
                done_count, failed = counts.get('complete', 0), counts.get('failed', 0)
                update(errors=errors, progress={'done': done_count, 'failed': failed, 'total': total, 'current': title},
                       message=f"{stage}第 {index}/{total} 条：{title}（已完成 {done_count}，失败 {failed}）")

            for index, (path, job_id, title) in enumerate(entries, len(errors) + 1):
                progress('正在处理', index, title)
                try:
                    opts = {k: request[k] for k in ('network', 'retry') if request.get(k)}
                    report = p.run_batch(path, recognize=request['recognize'], job_ids=[job_id], **opts)
                    for name, count in report['counts'].items():
                        counts[name] = counts.get(name, 0) + count
                    for row in report.get('jobs', []):
                        if row.get('error'):
                            errors.append({'title': title, 'error': row['error'],
                                           'item_id': f'post:{path.parent.name}:{job_id}'})
                except Exception as exc:
                    counts['failed'] = counts.get('failed', 0) + 1
                    errors.append({'title': title, 'error': str(exc), 'item_id': f'post:{path.parent.name}:{job_id}'})
                progress('已处理', index, title)
            # run_batch scopes each call to one job. Preserve the full selection and batch report.
            for path, selected in scopes.items():
                with p.locked(path.parent / 'batch.lock'):
                    manifest = p.checked_manifest(path)
                    manifest['selectedJobIds'] = sorted(selected)
                    p.save_json(path, manifest)
                    p.save_json(path.parent / '批次结果.json', p.summary(manifest))
            result = 'complete' if set(counts) == {'complete'} else 'failed' if counts.get('failed') else 'waiting'
            update(status=result, counts=counts, errors=errors, message=f"已导出 {counts.get('complete', 0)}/{total} 条，失败 {counts.get('failed', 0)} 条",
                   finished_at=time.time())
    except Exception as exc:
        update(status='failed', message=str(exc), finished_at=time.time())
    finally:
        done.set()


if __name__ == '__main__':
    main()
