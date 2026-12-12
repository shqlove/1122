"""Read-only post diagnostics and explicit, scoped user actions."""
import json
import subprocess
import tempfile
from pathlib import Path


STAGES = {'pending': '等待处理', 'extracting': '提取原声', 'spatial_audio': '生成空间音效',
          'transcribing': '识别原声', 'caption_check': '字幕排版', 'rendering': '混音与合成',
          'checking': '检查成片', 'complete': '已导出', 'waiting_captions': '等待字幕'}


def diagnostics(job):
    ar = job.get('aliyun') or {}
    failed = job.get('status') == 'failed'
    stage = job.get('failed_stage') if failed else job.get('status')
    if failed and not stage and ar:
        stage = 'caption_check' if ar.get('status') == 'complete' else 'transcribing'
    blocked = (ar.get('status') in ('uncertain', 'submitting') and bool(ar.get('task_id'))
               and not job.get('captions') and not job.get('output'))
    return {'asr_status': ar.get('status'), 'asr_task_id': ar.get('task_id'),
            'asr_time': ar.get('started_at'), 'asr_route': ar.get('route'),
            'asr_sent_bytes': ar.get('sent_bytes'), 'asr_blocked': blocked,
            'stage_label': (ar.get('stage') if stage == 'transcribing' else None) or STAGES.get(stage),
            'first_error': next((r.get('error') for r in job.get('failure_history', [])), None),
            'asr_error': ar.get('error') if blocked or ar.get('status') == 'connection_failed' else None}


class PostSupport:
    def _post_network(self):
        from .workbench import read_json
        path = self._service.projects.root / 'post-network.json'
        return read_json(path)['mode'] if path.is_file() else 'system'

    def workbench_post_network(self, mode):
        from .workbench import save_json
        if mode not in ('system', 'direct'):
            raise ValueError('未知连接方式')
        save_json(self._service.projects.root / 'post-network.json', {'mode': mode})
        return mode

    def workbench_test_asr(self):
        from .workbench import read_json
        root = self._post_root()
        tools = read_json(root / '流程配置.json')['tools']
        helper = Path(__file__).with_name('post_runtime') / 'post_connection.py'
        try:
            result = subprocess.run([tools['python'], '-X', 'utf8', str(helper), str(root), self._post_network()],
                                    cwd=root, capture_output=True, encoding='utf-8', timeout=30, check=True,
                                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            return json.loads(result.stdout)
        except (OSError, subprocess.SubprocessError, ValueError):
            raise ValueError('连接测试未完成，请检查后期 Python 环境或网络') from None

    def workbench_retry_asr(self, item_id, task_id, source_sha256):
        if not task_id or not source_sha256:
            raise ValueError('缺少原识别编号或原片指纹')
        return self._launch_post([item_id], True, None, {'task_id': task_id, 'source_sha256': source_sha256})

    def workbench_check_srt(self, item_id, text, review=False):
        from .post_runtime.media_pipeline import parse_srt, CaptionLayout
        from .workbench import read_json
        item = self._library_item(item_id)
        if item['kind'] != 'post' or not isinstance(text, str) or len(text) > 200000:
            raise ValueError('请选择一条后期记录并填写有效字幕')
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'check.srt'
            path.write_text(text, encoding='utf8', newline='')
            cues = parse_srt(path, item['duration'])
        style = read_json(self._post_root() / '流程配置.json')['captions']['style']
        layout = CaptionLayout(item, style)
        issues = [f"第 {n} 条 · {cue['start']:.2f} 秒 · 超过画幅限制，请核对断句"
                  for n, cue in enumerate(cues, 1) if not layout.fits(cue['text'])]
        result = {'count': len(cues), 'issues': issues}
        if review is True:
            from .scene_astra import _turn, _object, TEXT
            from .scene_sheet import SceneSheets
            reference = []
            # Never substitute today's script for a missing historical revision.
            if item.get('scene_sheet_id') and item.get('sheet_revision') is not None:
                try:
                    sheet = SceneSheets(self._service.projects.root).at_revision(
                        item['scene_sheet_id'], item['sheet_revision'])
                    reference = [s['text'] for s in sheet['shots']]
                except (OSError, ValueError):
                    pass
            prompt = ('仅校对字幕文字，指出疑似错别字、漏词和不自然断句，标注序号、秒数、原文与建议。'
                      '无对应原始制作单时只查错字和语病，不推测漏词。不得推测真实发音、修改时间码或操作文件。'
                      + json.dumps({'历史对白': reference, '字幕': cues}, ensure_ascii=False))
            result['reference'] = bool(reference)
            result['advice'] = _turn(self._service.config, prompt, _object(advice=TEXT))['advice']
        return result
