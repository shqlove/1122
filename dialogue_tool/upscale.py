"""Offline provider discovery. Cloud submission is intentionally not exposed."""
import os
from dataclasses import dataclass
from typing import Protocol


class UpscaleProvider(Protocol):
    def status(self, config: dict) -> dict: ...


@dataclass(frozen=True)
class CloudPlaceholder:
    name: str
    credentials: tuple[str, ...]
    description: str

    def status(self, config):
        configured = all(bool(os.environ.get(k) or config.get(k.lower())) for k in self.credentials)
        return {'id': self.name, 'configured': configured, 'available': False,
                'note': self.description + ('：已配置凭据，接口预留。' if configured else '：未配置凭据。') + '请使用 Wink 手动回填。'}


PROVIDERS: dict[str, UpscaleProvider] = {
    'aliyun_viapi': CloudPlaceholder('aliyun_viapi', ('ALIBABA_CLOUD_ACCESS_KEY_ID', 'ALIBABA_CLOUD_ACCESS_KEY_SECRET'), '阿里云视频超分'),
    'fal_vsr': CloudPlaceholder('fal_vsr', ('FAL_KEY',), 'fal FlashVSR / SeedVR2'),
}
