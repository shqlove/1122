"""Run registered Python CLI doubles with an interpreter on every platform."""
import sys
from pathlib import Path

import pytest


@pytest.fixture(scope='session', autouse=True)
def isolated_ci_voice(tmp_path_factory):
    """Explicit CI-only audio fixture; never ship or replace the user's voice."""
    import os
    if os.environ.get('WORKBENCH_TEST_SYNTHETIC_VOICE') != '1':
        yield
        return
    import hashlib
    import wave
    from dialogue_tool import h3_baseline
    root = tmp_path_factory.mktemp('synthetic-voice')
    # A valid silent WAV container suffices for hash/copy/duration tests. The
    # production filename is retained because the tested code expects it.
    with wave.open(str(root / 'voice.mp3'), 'wb') as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16000)
        audio.writeframes(b'\0\0' * 141280)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(h3_baseline, 'ROOT', root)
        patch.setitem(h3_baseline.BASELINE, 'audio_sha256', hashlib.sha256((root / 'voice.mp3').read_bytes()).hexdigest())
        yield


@pytest.fixture
def register_python_cli(monkeypatch):
    from dialogue_tool import media, providers

    scripts = set()
    original_run = providers.run

    def run(args, *positional, **kwargs):
        if Path(args[0]).resolve() in scripts:
            args = [sys.executable, '-X', 'utf8', *args]
        return original_run(args, *positional, **kwargs)

    monkeypatch.setattr(providers, 'run', run)
    monkeypatch.setattr(media, 'run', run)
    return lambda path: scripts.add(Path(path).resolve())


@pytest.fixture
def qc_media(tmp_path):
    """Real local A/V fixtures. Keep service state and bridge output in the test root."""
    import subprocess
    from pathlib import Path
    from dialogue_tool.desktop import DesktopAPI
    from dialogue_tool.service import Service
    from dialogue_tool.settings import settings
    from dialogue_tool.workbench import save_json

    tools = settings()
    if not all(tools.get(k) for k in ('ffmpeg', 'ffprobe')):
        pytest.skip('ffmpeg/ffprobe unavailable')
    cfg = {k: tools[k] for k in ('ffmpeg', 'ffprobe')}
    cfg.update(data=str(tmp_path / 'data'), postprocess_root=str(tmp_path / 'post'))
    save_json(tmp_path / 'post' / '流程配置.json', {'inputRoot': str(tmp_path / 'bridge'), 'audio': {'engine': 'local-spatial'},
                                                  'tools': {'python': sys.executable}})
    def make(name, size='96x64', seconds=6, audio=True):
        dest = tmp_path / (name + '.mp4')
        cmd = [cfg['ffmpeg'], '-v', 'error', '-nostdin', '-f', 'lavfi', '-i', f'testsrc2=s={size}:r=10']
        if audio:
            cmd += ['-f', 'lavfi', '-i', 'sine=f=220:r=48000', '-c:a', 'alac']
        subprocess.run([*cmd, '-t', str(seconds), '-c:v', 'libx264', str(dest)], check=True)
        return dest

    api = DesktopAPI(Service(cfg))
    src = make('source')
    try:
        yield api, api._qc().external(src), make
    finally:
        api.close()
