"""ChatCut CLI adapter. No generation tools, installers or credential reads."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path


class ChatCut:
    def __init__(self, tools):
        self.tools = tools

    def call(self, tool_name, **args):
        permitted = {'list_projects', 'create_project', 'read_project', 'browse_assets',
                     'push_asset', 'manage_timelines', 'edit_item', 'preview_timeline',
                     'inspect_asset', 'trigger_transcript', 'track_progress',
                     'edit_captions', 'read_captions', 'export', 'target_project'}
        if tool_name not in permitted:
            raise ValueError('独立后期入口不允许调用该工具')
        result = subprocess.run([self.tools['node'], self.tools['chatcutCli'], 'tools', 'call', tool_name,
                                 '--args-file', '-', '--json', '--timeout', '55'],
                                input=json.dumps(args, ensure_ascii=False).encode('utf-8'),
                                capture_output=True, timeout=65,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        if result.returncode:
            raise RuntimeError('ChatCut 调用未完成；请先检查现有项目状态，勿重复创建：' +
                               result.stderr.decode('utf-8', 'replace')[-1000:])
        envelope = json.loads(result.stdout.decode('utf-8-sig'))
        if not envelope.get('ok') or envelope.get('result', {}).get('isError'):
            raise RuntimeError('ChatCut 返回错误：' + json.dumps(envelope, ensure_ascii=False)[:1400])
        body = envelope['result']
        structured = body.get('structuredContent')
        if structured:
            return structured
        for item in body.get('content', []):
            if item.get('type') == 'text':
                try:
                    data = json.loads(item['text'])
                except ValueError:
                    continue
                if data.get('error') or data.get('success') is False:
                    raise RuntimeError('ChatCut：' + json.dumps(data, ensure_ascii=False)[:1400])
                return data
        raise RuntimeError('ChatCut 未返回可解析的状态')

    def captions(self, job, profile, work, persist, *, recognize=False):
        """Each uncertain write stops for state reconciliation; recognition is explicit."""
        cc = job.setdefault('chatcut', {})
        if cc.get('uncertain'):
            raise RuntimeError('上次 ChatCut 写入结果不确定：' + cc['uncertain'] + '；需先核查再继续')
        def write(tool_name, *, commit=None, **args):
            cc['uncertain'] = tool_name
            persist()
            result = self.call(tool_name, **args)
            if commit:
                commit(result)
            cc.pop('uncertain', None)
            persist()
            return result
        if not cc.get('projectId'):
            def accept_project(result):
                pid = result.get('projectId') or result.get('project', {}).get('projectId')
                if not pid:
                    raise RuntimeError('ChatCut 未返回项目ID，需先按独立后期项目名核查')
                cc['projectId'] = pid
            write('create_project', commit=accept_project, name='独立后期·' + job['id'],
                           description='仅用于本条原片 ChatCut 中文字幕；最终合成本地独立执行。',
                           compositionWidth=job['media']['width'], compositionHeight=job['media']['height'],
                           openWindow=False)
        pid = cc['projectId']
        # Closed projects can reject timeline mutations with a structured-clone error.
        # Open the same known project before editing; never create a replacement.
        self.call('target_project', projectId=pid, openWindow=True)
        if not cc.get('assetId'):
            def accept_asset(result):
                values = result.get('results', [])
                if len(values) != 1 or not values[0].get('success'):
                    raise RuntimeError('ChatCut 原片导入未完成')
                cc['assetId'] = values[0]['assetId']
            write('push_asset', commit=accept_asset, projectId=pid, filePath=job['source'], name='原片·' + job['id'])
        if not cc.get('placed'):
            # Timeline frame rate is only for ASR subtitle placement; the final renderer
            # retains the original rational frame rate and every source video frame.
            fps = job['media']['fpsValue']
            nearest = min((24, 25, 30, 50, 60), key=lambda f: abs(f - fps))
            write('manage_timelines', projectId=pid, action='update', fps=nearest,
                  compositionWidth=job['media']['width'], compositionHeight=job['media']['height'])
            write('edit_item', commit=lambda _: cc.update(placed=True), projectId=pid, adds=[{'type': 'video', 'assetId': cc['assetId'],
                  'trackId': 'V1', 'startFrame': 0,
                  'durationFrames': round(job['media']['duration'] * nearest)}])
        status = self.call('inspect_asset', projectId=pid, assetId=cc['assetId'])
        transcript = status['asset'].get('transcript', {})
        if not transcript.get('available'):
            if transcript.get('state') not in ('queued', 'transcribing', 'running', 'processing'):
                if not recognize:
                    return None
                # A timeout leaves uncertain in the manifest and does not re-upload.
                write('trigger_transcript', projectId=pid, asset=cc['assetId'])
            self.call('track_progress', projectId=pid, target='transcription', action='wait', assetIds=cc['assetId'])
            status = self.call('inspect_asset', projectId=pid, assetId=cc['assetId'])
            if not status['asset'].get('transcript', {}).get('available'):
                return None
        current = self.call('read_captions', projectId=pid)
        if not (current.get('captions') or {}).get('visible'):
            write('edit_captions', projectId=pid, action='enable')
        output = Path(work) / 'chatcut.srt'
        if not cc.get('subtitleExport'):
            write('export', commit=lambda result: cc.update(subtitleExport=result), projectId=pid,
                  format='subtitles', subtitleFormat='srt', outputPath=str(output))
        saved = cc['subtitleExport']
        candidates = [saved.get('outputPath'), saved.get('path'), str(output)]
        for path in candidates:
            if path and Path(path).is_file():
                return Path(path)
        raise RuntimeError('ChatCut 字幕导出路径未确认，请检查现有导出记录')
