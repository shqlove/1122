"""Local media processing. Never changes input media or normalizes approved gains."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import time
import uuid
from fractions import Fraction
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont


def sha256(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def save_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        with temporary.open('w', encoding='utf-8', newline='\n') as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        for attempt in range(8):
            try:
                os.replace(temporary, path)
                break
            except PermissionError:
                if attempt == 7:
                    raise
                time.sleep(.1 * (attempt + 1))
    finally:
        temporary.unlink(missing_ok=True)


def command(args, *, cwd=None, binary=False, timeout=600):
    result = subprocess.run(list(map(str, args)), cwd=cwd, capture_output=True,
                            timeout=timeout, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if result.returncode:
        raise RuntimeError(result.stderr.decode('utf-8', 'replace')[-2400:] or '媒体命令执行失败')
    return result.stdout if binary else result.stdout.decode('utf-8-sig')


def inspect(path, tools, *, video_required=True):
    info = json.loads(command([tools['ffprobe'], '-v', 'error', '-count_frames',
                               '-show_streams', '-show_format', '-of', 'json', path]))
    videos = [s for s in info['streams'] if s.get('codec_type') == 'video']
    audios = [s for s in info['streams'] if s.get('codec_type') == 'audio']
    if not audios:
        raise ValueError('媒体缺少音轨')
    if not videos and video_required:
        raise ValueError('原片缺少视频画面')
    v = videos[0] if videos else {}
    duration = float(v.get('duration') or info['format']['duration'])
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError('媒体时长无效')
    if any(abs(float(d.get('rotation', 0))) > .01 for d in v.get('side_data_list', [])):
        raise ValueError('原片包含旋转元数据，需要先明确实际画幅')
    return {'width': v.get('width'), 'height': v.get('height'), 'duration': duration,
            'fps': v.get('avg_frame_rate', '0/1'),
            'frames': int(v.get('nb_read_frames') or v.get('nb_frames') or 0),
            'audioCodec': audios[0].get('codec_name'),
            'sampleRate': int(audios[0]['sample_rate']), 'channels': audios[0]['channels'],
            'bitsPerSample': int(audios[0].get('bits_per_sample') or 0)}


def pcm(path, tools, *, channels=1):
    data = command([tools['ffmpeg'], '-v', 'error', '-nostdin', '-i', path,
                    '-map', '0:a:0', '-ac', channels, '-ar', 48000, '-f', 'f32le', '-'], binary=True)
    signal = np.frombuffer(data, dtype='<f4')
    if not signal.size or not np.isfinite(signal).all():
        raise ValueError('音轨为空或含无效采样')
    return signal


def extract_voice(source, output, tools):
    command([tools['ffmpeg'], '-v', 'error', '-nostdin', '-n', '-i', source,
             '-map', '0:a:0', '-vn', '-ar', 48000, '-ac', 2, '-c:a', 'pcm_s24le', output])


def spatial_voice(source, output, tools, settings):
    """Local early reflections with the original dry voice kept at unity gain."""
    delays = '|'.join(str(v) for v in settings['delaysMs'])
    decays = '|'.join(str(v) for v in settings['decays'])
    graph = f'aresample=48000,aecho=1:1:{delays}:{decays}'
    command([tools['ffmpeg'], '-v', 'error', '-nostdin', '-n', '-i', source,
             '-map', '0:a:0', '-vn', '-af', graph, '-ac', 2,
             '-c:a', 'pcm_f32le', output])
    return {'filter': graph, 'engine': 'FFmpeg aecho', 'settings': settings,
            'dryGainDb': 0, 'format': 'PCM float32 WAV 48000Hz'}


def alignment(source, native, tools):
    x, y = pcm(source, tools).astype(np.float64), pcm(native, tools).astype(np.float64)
    if np.max(np.abs(x)) < 1e-5 or np.max(np.abs(y)) < 1e-5:
        raise ValueError('原人声或剪映音轨接近静音，不能可靠对齐')
    size = 1 << (len(x) + len(y) - 2).bit_length()
    corr = np.fft.irfft(np.fft.rfft(y, size) * np.conj(np.fft.rfft(x, size)), size)
    lags = np.arange(-7200, 7201)
    lag = int(lags[np.argmax(corr[lags % size])])
    a, b = max(-lag, 0), max(lag, 0)
    count = min(len(x) - a, len(y) - b)
    x1, y1 = x[a:a + count], y[b:b + count]
    coefficient = float(np.dot(x1, y1) / np.sqrt(np.dot(x1, x1) * np.dot(y1, y1)))
    if coefficient < .6 or abs(lag) >= 7200 or count < len(x) - 2400:
        raise ValueError('剪映音轨与本条原声无法可靠匹配，未合成')
    return {'lagSamples': lag, 'lagMs': lag / 48, 'correlation': coefficient,
            'sampleRate': 48000, 'sourceSamples': len(x), 'nativeSamples': len(y)}


def parse_srt(path, duration):
    text = Path(path).read_text(encoding='utf-8-sig').replace('\r\n', '\n')
    cues, previous = [], 0.0
    def seconds(value):
        h, m, s, ms = map(int, re.split('[:,.]', value))
        if m >= 60 or s >= 60:
            raise ValueError('字幕时间格式无效')
        return h * 3600 + m * 60 + s + ms / 1000
    for block in re.split(r'\n\s*\n', text.strip()):
        lines = block.strip().splitlines()
        if len(lines) < 3 or not lines[0].isdigit():
            raise ValueError('字幕不是有效的 UTF-8 SRT')
        match = re.fullmatch(r'(\d{2,}:\d\d:\d\d[,\.]\d{3}) --> (\d{2,}:\d\d:\d\d[,\.]\d{3})', lines[1].strip())
        if not match:
            raise ValueError('字幕时间格式无效')
        start, end = map(seconds, match.groups())
        content = '\n'.join(lines[2:]).strip()
        if not content or start < previous - .002 or end <= start or end > duration + .05:
            raise ValueError('字幕为空、重叠或超出本条视频范围')
        if re.search(r'<[^>]*>|[{}\\]', content):
            raise ValueError('字幕包含样式标记，请在工作台核对纯文本')
        cues.append({'start': start, 'end': min(end, duration), 'text': content})
        previous = end
    if not cues:
        raise ValueError('字幕没有有效内容')
    return cues


class CaptionOverflow(ValueError):
    """The current frame and subtitle style cannot contain this cue."""


class CaptionLayout:
    def __init__(self, media, style):
        w, h = media['width'], media['height']
        self.font_size = max(16, round(style['fontSizeAt768'] * min(w, h) / 768))
        self.margin = round(w * style['sideMarginRatio'])
        self.width = w - 2 * self.margin
        self.font = ImageFont.truetype(style['fontFile'], self.font_size)
        self.style = style

    def lines(self, text):
        style, font, width = self.style, self.font, self.width
        text = text.replace('\n', ' ')
        def fits(line):
            return len(line) <= style['maxCharactersPerLine'] and font.getlength(line) <= width
        if style.get('preferSentenceBreaks'):
            if fits(text):
                return [text]
            # Both lines share one event/time range. Prefer an existing clause
            # boundary over splitting a word visually; never split the cue.
            breaks = [i + 1 for i, char in enumerate(text[:-1]) if char in '，,；;：:。！？!?'
                      and fits(text[:i + 1]) and fits(text[i + 1:])]
            if breaks and style['maxLines'] >= 2:
                split = min(breaks, key=lambda n: abs(font.getlength(text[:n]) - font.getlength(text[n:])))
                return [text[:split], text[split:]]
        result, line = [], ''
        for char in text:
            if line and (font.getlength(line + char) > width or len(line) >= style['maxCharactersPerLine']):
                result.append(line.strip()); line = ''
            line += char
        if line.strip():
            result.append(line.strip())
        return result

    def fits(self, text):
        return len(self.lines(text)) <= self.style['maxLines']

    def wrap(self, text):
        lines = self.lines(text)
        if len(lines) > self.style['maxLines']:
            raise CaptionOverflow('字幕过长，无法按当前画幅显示两行；请在工作台调整断句')
        return r'\N'.join(lines)


def write_ass(cues, output, media, style):
    w, h = media['width'], media['height']
    layout = CaptionLayout(media, style)
    font_size, margin = layout.font_size, layout.margin
    bottom = round(h * style['bottomMarginRatio'])
    def clock(value):
        cs = round(value * 100)
        return f'{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}'
    header = f'''[Script Info]
ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{style['fontName']},{font_size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,{style['outlineAt768'] * min(w,h)/768:.2f},2,2,{margin},{margin},{bottom},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
'''
    events = [f"Dialogue: 0,{clock(c['start'])},{clock(c['end'])},Default,,0,0,0,,{layout.wrap(c['text'])}" for c in cues]
    Path(output).write_text(header + '\n'.join(events) + '\n', encoding='utf-8')


def render(source, native, bgm, output, work, media, align, profile):
    tools, audio = profile['tools'], profile['audio']
    duration = media['duration']
    lag = align['lagSamples']
    sync = f'atrim=start_sample={lag},asetpts=PTS-STARTPTS' if lag >= 0 else f'adelay={-lag}S:all=1'
    fade = audio['bgmFade']
    limit = audio['masterLimiter']
    graph = (f"[1:a:0]aresample=48000,{sync},volume={audio['voiceGainDb']}dB,apad,atrim=duration={duration}[voice];"
             f"[2:a:0]aresample=48000,atrim=duration={duration},asetpts=PTS-STARTPTS,"
             f"volume={audio['bgmGainDb']}dB,afade=t=in:d={fade['inSeconds']},"
             f"afade=t=out:st={max(0,duration-fade['outSeconds'])}:d={fade['outSeconds']}[music];"
             f"[voice][music]amix=inputs=2:duration=first:normalize=0:dropout_transition=0,"
             f"alimiter=limit={10 ** (limit['ceilingDbFS']/20)}:attack={limit['lookaheadMs']}:"
             f"release={limit['releaseMs']}:level=0:latency=1,atrim=duration={duration}[mix]")
    command([tools['ffmpeg'], '-v', 'error', '-nostdin', '-n', '-i', source, '-i', native,
             '-i', bgm, '-filter_complex', graph, '-map', '0:v:0', '-map', '[mix]',
             '-vf', 'ass=captions.ass', '-c:v', 'libx264', '-preset', 'medium',
             '-crf', profile['export']['crf'], '-pix_fmt', 'yuv420p', '-fps_mode', 'passthrough',
             '-c:a', 'aac', '-b:a', profile['export']['audioBitrate'], '-ar', 48000,
             '-t', duration, '-movflags', '+faststart', output], cwd=work)


def rgb_frame(path, when, media, tools):
    data = command([tools['ffmpeg'], '-v', 'error', '-nostdin', '-ss', when, '-i', path,
                    '-map', '0:v:0', '-frames:v', 1, '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'], binary=True)
    return np.frombuffer(data, dtype=np.uint8).reshape(media['height'], media['width'], 3)


def quality_check(source, rendered, cues, media, profile, work):
    tools = profile['tools']
    result = inspect(rendered, tools)
    for key in ('width', 'height', 'frames'):
        if result[key] != media[key]:
            raise ValueError(f'成片{key}与原片不一致')
    if abs(float(Fraction(result['fps'])) - float(Fraction(media['fps']))) > .001:
        raise ValueError('成片帧率与原片不一致')
    if abs(result['duration'] - media['duration']) > .002:
        raise ValueError('成片视频时长与原片不一致')
    command([tools['ffmpeg'], '-v', 'error', '-xerror', '-nostdin', '-i', rendered,
             '-map', '0:v:0', '-map', '0:a:0', '-f', 'null', '-'])
    samples = pcm(rendered, tools, channels=2)
    peak = float(np.max(np.abs(samples)))
    rms = float(np.sqrt(np.mean(samples.astype(np.float64) ** 2)))
    if peak >= 1 or rms < 1e-4:
        raise ValueError('成片音轨削波或接近静音')
    # Check decoded AAC, not only the pre-encoding mix.
    loudness = subprocess.run([tools['ffmpeg'], '-hide_banner', '-nostdin', '-i', str(rendered),
                              '-vn', '-af', 'ebur128=peak=true', '-f', 'null', '-'],
                             capture_output=True, timeout=300,
                             creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if loudness.returncode:
        raise RuntimeError('成片响度检查失败')
    log = loudness.stderr.decode('utf-8', 'replace')
    integrated = float(re.findall(r'I:\s+(-?[\d.]+) LUFS', log)[-1])
    true_peak = float(re.findall(r'Peak:\s+(-?[\d.]+) dBFS', log)[-1])
    if true_peak > profile['quality']['truePeakMaxDbTP']:
        raise ValueError('成片真实峰值超过安全余量；保持既定增益，等待检查')
    selected = sorted({0, max(range(len(cues)), key=lambda i: len(cues[i]['text'])), len(cues)-1})
    frames, visibility = [], []
    for index in selected:
        cue = cues[index]
        fps = float(Fraction(media['fps']))
        when = math.floor((cue['start'] + cue['end']) / 2 * fps) / fps
        original = rgb_frame(source, when, media, tools).astype(np.int16)
        final = rgb_frame(rendered, when, media, tools).astype(np.int16)
        delta = np.mean(np.abs(final - original), axis=2)
        changed = (((final.min(axis=2) > 180) & (delta > 35)) |
                   ((final.max(axis=2) < 70) & (original.mean(axis=2) > 110) & (delta > 35)))
        changed[:int(media['height'] * .65)] = False
        count = int(changed.sum())
        if count < 20:
            raise ValueError(f'第{index+1}条字幕的实际成片可见性未通过，请检查预览')
        visibility.append({'cue': index+1, 'changedCaptionPixels': count})
        image = Image.fromarray(final.astype(np.uint8))
        image.thumbnail((640, 480))
        frames.append(image)
    sheet = Image.new('RGB', (max(f.width for f in frames), sum(f.height for f in frames)))
    y = 0
    for frame in frames:
        sheet.paste(frame, (0, y)); y += frame.height
    sheet.save(Path(work) / '字幕画面检查.png')
    warnings = []
    if not profile['quality']['loudnessWarningMinLufs'] <= integrated <= profile['quality']['loudnessWarningMaxLufs']:
        warnings.append('成片响度超出提示范围，未自动改变人声或BGM增益')
    return {'videoDecode': 'passed', 'sourceDimensionsPreserved': True,
            'sourceFramesPreserved': True, 'frames': result['frames'], 'fps': result['fps'],
            'subtitleCues': len(cues), 'captionPixelChecks': visibility,
            'peakDbFS': 20 * math.log10(peak), 'truePeakDbTP': true_peak,
            'integratedLufs': integrated, 'rmsDbFS': 20 * math.log10(rms),
            'warnings': warnings, 'subjectiveListening': 'not_performed',
            'verbatimSpeechReview': 'not_performed'}


def publish(source, destination):
    """Copy, verify, then atomically publish without replacing any existing name."""
    source, destination = Path(source), Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    expected = sha256(source)
    temporary = destination.with_name('.' + uuid.uuid4().hex + '.partial')
    try:
        shutil.copyfile(source, temporary)
        if sha256(temporary) != expected:
            raise RuntimeError('交付副本校验失败')
        for version in range(1, 10000):
            target = destination if version == 1 else destination.with_stem(destination.stem + f'_v{version}')
            try:
                os.link(temporary, target)
                return target, expected
            except FileExistsError:
                if sha256(target) == expected:
                    return target, expected
        raise RuntimeError('交付文件同名版本过多')
    finally:
        temporary.unlink(missing_ok=True)
