"""Validated, optional copy and submission settings for a single export."""
import re
import unicodedata
from datetime import datetime, timedelta
from pathlib import Path


def clean_text(value):
    return isinstance(value, str) and not any(unicodedata.category(c) == 'Cc' for c in value)


def hashtags(tags):
    if not isinstance(tags, list) or any(not clean_text(t) or not re.fullmatch(r'#?[^\s#]+', t) for t in tags):
        raise ValueError('话题须为单个话题词的列表')
    return list(dict.fromkeys('#' + t.removeprefix('#') for t in tags))


def copy_fields(plan):
    return [value for value in (plan.get('title'), plan.get('caption'), *plan.get('hashtags', [])) if value]


def validate_plan(plan, *, now=None):
    if not isinstance(plan, dict) or plan.keys() - {'title', 'caption', 'hashtags', 'publish_mode', 'schedule_at'}:
        raise ValueError('发布计划格式无效')
    title, caption = plan.get('title', ''), plan.get('caption', '')
    mode, stamp = plan.get('publish_mode', 'public'), plan.get('schedule_at', '')
    if not clean_text(title) or not clean_text(caption):
        raise ValueError('标题与文案须为不含控制字符的文字')
    if mode not in ('public', 'draft', 'scheduled'):
        raise ValueError('发布方式无效')
    if mode == 'scheduled':
        if not isinstance(stamp, str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}', stamp):
            raise ValueError('定时时间须为 YYYY-MM-DD HH:MM')
        try:
            scheduled = datetime.strptime(stamp, '%Y-%m-%d %H:%M')
        except ValueError:
            raise ValueError('定时时间无效') from None
        now = now or datetime.now()
        if not now + timedelta(hours=2) <= scheduled <= now + timedelta(days=14):
            raise ValueError('定时发布须在当前时间至少 2 小时后且不超过 14 天')
    elif stamp != '':
        raise ValueError('仅定时发布可填写定时时间')
    return dict(title=title, caption=caption, hashtags=hashtags(plan.get('hashtags', [])),
                publish_mode=mode, schedule_at=stamp)


def suggested_plan(filename, sheet, tags):
    name = sheet.get('name') or Path(filename).stem
    if not sheet.get('name'):
        name = re.sub(r'^第\d+组_(?:优云智算H3|即梦|万相3\.0)_|_(?:最终(?:视频)?|成片)$', '', name)
    title = re.sub(r'^\s*\d+[\s_.、-]+', '', name).strip()
    copy = ((sheet.get('source_copy') or {}).get('final') or '').strip()
    sentence = re.match(r'.*?(?:[。！？!?]+|[.](?=\s|$)|$)', copy.splitlines()[0] if copy else '')
    return validate_plan(dict(title=title, caption=sentence[0].strip(), hashtags=tags))
