"""OpenViking 个人版多语言支持（简体中文 / English）。

语言选择规则：
1. 进程内显式设置或环境变量 OV_PERSONAL_LANG
2. ~/.openviking/personal-state.json 中用户保存的偏好
3. 默认返回 zh（保证无界面调用与历史脚本行为稳定）；桌面端启动时调用
   init_desktop_language()，首次未保存偏好时优先继承安装向导语言或 Windows 系统语言。
"""

from __future__ import annotations

import json
import locale
import os
from pathlib import Path
from typing import Optional

LANG_ZH = "zh"
LANG_EN = "en"
SUPPORTED_LANGS = (LANG_ZH, LANG_EN)
DEFAULT_LANG = LANG_ZH
LANGUAGE_STATE_KEY = "language"

_runtime_lang: Optional[str] = None


def normalize_lang(value: Optional[str]) -> str:
    """把语言标识归一化为 'zh' 或 'en'；无法识别时返回空字符串。"""
    if not value:
        return ""
    lowered = str(value).strip().lower().replace("_", "-")
    if lowered.startswith("zh") or lowered == "chinesesimp":
        return LANG_ZH
    if lowered.startswith("en"):
        return LANG_EN
    return ""


def _user_home() -> Path:
    return Path(os.environ.get("USERPROFILE") or Path.home())


def _state_path() -> Path:
    return _user_home() / ".openviking" / "personal-state.json"


def load_personal_state() -> dict:
    """读取 ~/.openviking/personal-state.json，失败返回空字典。"""
    path = _state_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def update_personal_state(**updates: object) -> None:
    """合并更新 personal-state.json，不覆盖已有其他键（如向量维度升级进度）。"""
    path = _state_path()
    state = load_personal_state()
    state.update(updates)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def detect_system_language() -> str:
    """检测操作系统界面语言：中文系统返回 'zh'，其他系统返回 'en'。"""
    if os.name == "nt":
        try:
            import ctypes
            lang_id = int(ctypes.windll.kernel32.GetUserDefaultUILanguage())
            # 0x04 为 LANG_CHINESE（含简繁）
            return LANG_ZH if (lang_id & 0x3FF) == 0x04 else LANG_EN
        except Exception:
            pass
    for candidate in (
        os.environ.get("LC_ALL"),
        os.environ.get("LC_MESSAGES"),
        os.environ.get("LANG"),
        (locale.getlocale() or ("",))[0],
    ):
        normalized = normalize_lang(candidate)
        if normalized:
            return normalized
    return LANG_EN


def read_installer_language() -> str:
    """读取 Inno Setup 写入注册表的安装向导语言（HKCU\\Software\\OpenVikingPersonal\\Language）。"""
    if os.name != "nt":
        return ""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\OpenVikingPersonal") as key:
            value, _ = winreg.QueryValueEx(key, "Language")
            return normalize_lang(str(value))
    except Exception:
        return ""


def load_saved_language() -> str:
    """读取用户保存的界面语言；未保存返回空字符串。"""
    return normalize_lang(load_personal_state().get(LANGUAGE_STATE_KEY))


def get_language() -> str:
    """返回当前生效语言（'zh' 或 'en'）。"""
    env_lang = normalize_lang(os.environ.get("OV_PERSONAL_LANG"))
    if env_lang:
        return env_lang
    if _runtime_lang in SUPPORTED_LANGS:
        return _runtime_lang
    saved = load_saved_language()
    if saved:
        return saved
    return DEFAULT_LANG


def set_language(lang: str, *, persist: bool = True) -> str:
    """切换当前语言；persist=True 时同步保存到 personal-state.json。"""
    global _runtime_lang
    normalized = normalize_lang(lang) or DEFAULT_LANG
    _runtime_lang = normalized
    if persist:
        try:
            update_personal_state(**{LANGUAGE_STATE_KEY: normalized})
        except Exception:
            pass
    return normalized


def reset_runtime_language() -> None:
    """清空进程内缓存语言（供测试隔离使用）。"""
    global _runtime_lang
    _runtime_lang = None


def init_desktop_language() -> str:
    """桌面端启动时初始化语言：已保存偏好 > 环境变量 > 安装向导语言 > 系统界面语言。"""
    env_lang = normalize_lang(os.environ.get("OV_PERSONAL_LANG"))
    if env_lang:
        return set_language(env_lang, persist=False)
    saved = load_saved_language()
    if saved:
        return set_language(saved, persist=False)
    chosen = read_installer_language() or detect_system_language()
    return set_language(chosen, persist=False)


def is_en(lang: Optional[str] = None) -> bool:
    effective = normalize_lang(lang) if lang else get_language()
    return effective == LANG_EN


def tr(zh: str, en: str, lang: Optional[str] = None) -> str:
    """按当前或指定语言返回中文或英文文案。"""
    return en if is_en(lang) else zh


def app_name(lang: Optional[str] = None) -> str:
    return tr("OpenViking 个人版", "OpenViking Personal", lang)
