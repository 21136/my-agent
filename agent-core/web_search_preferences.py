"""Global search selection. Only the provider ID is persisted, never credentials."""
import json
import os
import tempfile
import threading
from pathlib import Path

from paths import AgentPaths

PROVIDERS = ('deepseek', '0x567', 'brave')
_LOCK = threading.RLock()


class SearchPreferenceError(ValueError):
    pass


def _file(paths: AgentPaths) -> Path:
    return paths.data / 'web_search_preferences.json'


def load_provider(paths: AgentPaths) -> str:
    with _LOCK:
        try:
            data = json.loads(_file(paths).read_text(encoding='utf-8'))
        except FileNotFoundError:
            provider = os.getenv('WEB_SEARCH_PROVIDER', 'deepseek').strip().lower()
        except (OSError, ValueError) as exc:
            raise SearchPreferenceError('无法读取网页搜索设置，请重新选择服务。') from exc
        else:
            provider = data.get('provider') if isinstance(data, dict) and data.get('format') == 1 else None
        if provider not in PROVIDERS:
            raise SearchPreferenceError('网页搜索服务配置无效，请重新选择。')
        return provider


def _save(paths: AgentPaths, provider: str) -> None:
    target = _file(paths)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.NamedTemporaryFile(dir=target.parent, mode='w', encoding='utf-8', delete=False)
    try:
        with tmp:
            json.dump({'format': 1, 'provider': provider}, tmp)
        os.replace(tmp.name, target)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def dispatch_search_preferences(paths: AgentPaths, message: dict) -> dict:
    saving = message.get('type') == 'web_search_preferences.set'
    response = {'type': 'web_search_preferences.done' if saving else 'web_search_preferences.state',
                'available_providers': list(PROVIDERS), 'status': 'ok'}
    with _LOCK:
        if saving:
            provider = message.get('provider')
            if set(message) != {'type', 'provider'} or provider not in PROVIDERS:
                response.update(status='rejected', message='无效的网页搜索服务。')
            else:
                try:
                    _save(paths, provider)
                except OSError:
                    response.update(status='rejected', message='网页搜索设置保存失败。')
        try:
            response.update(provider=load_provider(paths), state_known=True)
        except SearchPreferenceError as exc:
            response.update(status='rejected', state_known=False, provider=PROVIDERS[0], message=str(exc))
    return response
