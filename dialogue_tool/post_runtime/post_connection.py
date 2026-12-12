"""Open the ASR WebSocket. Never send a task or audio from this module."""
import json
import ssl
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit, unquote
from urllib.request import getproxies, proxy_bypass


class ConnectionFailed(ValueError):
    pass


def routes(endpoint, mode):
    if mode not in ('system', 'direct'):
        raise ConnectionFailed('无效的语音识别网络设置')
    direct = ('直连', {'http_no_proxy': ['*']})
    host = urlsplit(endpoint).hostname
    if mode == 'system' and not proxy_bypass(host):
        raw = getproxies().get('https')
        if raw:
            try:
                proxy = urlsplit(raw if '://' in raw else 'http://' + raw)
                if proxy.scheme != 'http' or not proxy.hostname:
                    raise ValueError
                options = dict(http_proxy_host=proxy.hostname, http_proxy_port=proxy.port or 80,
                               http_no_proxy=['localhost'])
                if proxy.username:
                    options['http_proxy_auth'] = (unquote(proxy.username), unquote(proxy.password or ''))
            except ValueError:
                raise ConnectionFailed('系统 HTTPS 代理配置无效或不支持 HTTP CONNECT') from None
            yield '系统代理', options
    yield direct


def connect(key, endpoint, mode='system', report=None):
    import websocket
    failures = []
    for route, options in routes(endpoint, mode):
        if report:
            report(route=route, stage='连接识别服务')
        try:
            return websocket.create_connection(
                endpoint, header={'Authorization': 'Bearer ' + key}, timeout=10, redirect_limit=0,
                sslopt={'cert_reqs': ssl.CERT_REQUIRED, 'check_hostname': True}, **options), route
        except Exception as exc:
            # Do not expose URLs, response bodies, headers, credentials or proxy strings.
            status = getattr(exc, 'status_code', None)
            reason = f'HTTP {status}' if isinstance(status, int) else type(exc).__name__
            failures.append(f'{route} {reason}')
            if status or isinstance(exc, ssl.SSLError):
                break
    raise ConnectionFailed('识别连接失败，未提交音频。' + '，'.join(failures))


def probe(runtime, mode):
    sys.path.insert(0, str(Path(runtime) / '.deps'))
    sys.path.insert(1, str(runtime))
    if __package__:
        from .aliyun_bridge import credentials
    else:
        from aliyun_bridge import credentials
    key, endpoint = credentials()
    start = time.monotonic()
    ws, route = connect(key, endpoint, mode)
    try:
        return {'ok': True, 'route': route, 'elapsed': round(time.monotonic() - start, 2)}
    finally:
        ws.close(timeout=1)


if __name__ == '__main__':
    try:
        result = probe(sys.argv[1], sys.argv[2])
    except ConnectionFailed as exc:
        result = {'ok': False, 'error': str(exc)}
    except Exception as exc:
        result = {'ok': False, 'error': f'请检查识别配置、凭据和依赖（{type(exc).__name__}）'}
    print(json.dumps(result, ensure_ascii=False))
