"""PC 客户端配置与凭据保管。

目录布局（见 clipsync_win.paths）：
  * config.json  —— 明文，放**安装目录（与 exe 同目录，不可写时回落 %APPDATA%\\ClipSync）**：
                   服务器地址、账号名、行为开关（不含任何密钥）
  * vault.json   —— 密文，放**数据目录**（默认 %LOCALAPPDATA%\\ClipSync，可由用户改到任意路径）：
                   会话令牌与 DEK，Windows DPAPI 保护后落盘
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from clipsync_core import crypto  # noqa: E402
from clipsync_core.vault import Vault  # noqa: E402
from clipsync_win import paths  # noqa: E402


@dataclass
class Profile:
    name: str = "默认服务器"
    url: str = ""
    username: str = ""
    cafile: str = ""
    pins: List[str] = field(default_factory=list)
    allow_insecure_http: bool = False
    use_system_proxy: bool = False
    #: 上次连上时服务端自报的版本号（登录 / 测试连接时顺手取一次，列表里显示）
    server_version: str = ""

    def key(self) -> str:
        return f"{self.url}|{self.username}"


# 开机启动时的界面形态
START_MODES = ("silent", "tray", "window")
START_MODE_LABELS = {
    "silent": "静默启动（不显示窗口）",
    "tray": "最小化到托盘",
    "window": "显示主窗口",
}


@dataclass
class Settings:
    profiles: List[Profile] = field(default_factory=list)
    active: int = 0
    auto_upload: bool = False
    auto_sync: bool = False
    auto_history_sync: bool = field(default_factory=lambda: not getattr(sys, "_clipsync_dev", False))
    history_sync_interval_seconds: int = 5
    auto_sync_interval_seconds: int = 5
    auto_upload_text: bool = True
    auto_upload_image: bool = True
    auto_upload_file: bool = False
    auto_max_bytes: int = 2 * 1024 * 1024
    auto_debounce_ms: int = 800
    default_ttl: int = 86400
    thumbnails: bool = True
    #: 列表里把文本预览遮掉一部分（只露开头几个字），避免旁人一眼看光
    mask_text_preview: bool = True
    history_limit: int = 50
    hotkey: str = field(default_factory=lambda: "" if getattr(sys, "_clipsync_dev", False) else "Ctrl+Alt+V")
    #: 连接卡片上延迟的自动刷新间隔（秒）；0 = 只手动刷新
    latency_refresh_seconds: int = 60
    minimize_to_tray: bool = True
    # ---- 启动行为
    start_with_windows: bool = False
    start_mode: str = "silent"        # silent / tray / window
    # ---- 存储位置（空 = 默认 %LOCALAPPDATA%\ClipSync）
    storage_root: str = ""
    # 重置后禁止从旧数据目录重新迁入已清除的凭据。
    legacy_vault_migration_enabled: bool = True
    device_id: str = ""
    last_geometry: str = ""

    # ---------------------------------------------------------------- 读写
    @classmethod
    def load(cls, path: str) -> "Settings":
        s = cls()
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    d = json.load(f)
            except Exception as exc:
                raise ValueError(f"无法读取配置文件 {path}，原文件未修改：{exc}") from exc
            if not isinstance(d, dict):
                raise ValueError(f"配置文件格式无效，原文件未修改：{path}")
            raw_profiles = d.get("profiles", [])
            if not isinstance(raw_profiles, list):
                raise ValueError(f"配置中的服务器列表无效，原文件未修改：{path}")
            profiles = []
            for p in raw_profiles:
                if not isinstance(p, dict):
                    raise ValueError(f"配置中的服务器条目无效，原文件未修改：{path}")
                defaults = Profile()
                for key, value in p.items():
                    if key not in Profile.__annotations__:
                        continue
                    default = getattr(defaults, key)
                    if type(value) is not type(default) or (key == "pins" and any(not isinstance(pin, str) for pin in value)):
                        raise ValueError(f"服务器字段 {key} 类型无效，原文件未修改：{path}")
                try:
                    profiles.append(
                        Profile(**{k: v for k, v in p.items() if k in Profile.__annotations__})
                    )
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"配置中的服务器条目无效，原文件未修改：{path}") from exc
            if "profiles" in d and d["profiles"] and not profiles:
                raise ValueError(f"配置中的服务器列表无法恢复，原文件未修改：{path}")
            for k, v in d.items():
                if k == "profiles":
                    continue
                if k in cls.__annotations__:
                    setattr(s, k, v)
            s.profiles = profiles

        # 逐字段纠偏：JSON 里写错类型（"active": "x"、布尔写成字符串等）不能让
        # 后续逻辑崩掉，这里无条件转成字段应有的类型（转不了就用默认值）。
        s._coerce_fields()
        if not s.device_id:
            s.device_id = crypto.new_uuid()
        if not s.profiles:
            s.profiles = [Profile()]
        if not isinstance(s.active, int) or s.active < 0 or s.active >= len(s.profiles):
            s.active = 0
        if s.start_mode not in START_MODES:
            s.start_mode = "silent"
        s.apply_paths()
        return s

    def _coerce_fields(self):
        """按字段声明的类型纠偏（损坏/手改的 JSON 可能把类型写错）。

        这里是唯一保证「load 出来的 Settings 一定可用」的地方：真值 / 整数 /
        字符串三类各按目标类型转换，转不动的退回类默认值，绝不抛异常。
        """
        defaults = type(self)()
        for name in self.__annotations__:
            if name == "profiles":
                continue
            cur = getattr(self, name, None)
            dflt = getattr(defaults, name, None)
            if name in ("history_sync_interval_seconds", "auto_sync_interval_seconds"):
                if isinstance(cur, bool):
                    cur = dflt
                try:
                    cur = int(cur)
                except (TypeError, ValueError, OverflowError):
                    cur = dflt
                setattr(self, name, max(1, min(3600, cur)))
            elif isinstance(dflt, bool):
                # bool 要单独判：它是 int 的子类，不能走下面的 int 分支
                if not isinstance(cur, bool):
                    setattr(self, name, bool(cur) if cur in (0, 1) else dflt)
            elif isinstance(dflt, int):
                if not isinstance(cur, int) or isinstance(cur, bool):
                    try:
                        setattr(self, name, int(cur))
                    except (TypeError, ValueError):
                        setattr(self, name, dflt)
            elif isinstance(dflt, str):
                if not isinstance(cur, str):
                    setattr(self, name, str(cur) if cur is not None else dflt)
        try:
            self.latency_refresh_seconds = max(0, int(self.latency_refresh_seconds))
        except (TypeError, ValueError):
            self.latency_refresh_seconds = 60

    def apply_paths(self):
        """把设置里的数据目录应用到全局路径解析（必须在任何落盘操作之前调用）。"""
        paths.set_data_root(self.storage_root)

    @classmethod
    def ensure_default(cls, path: str) -> bool:
        """首次运行时落盘一份默认配置（规范 §三.2 的前提）。

        安装器的「检测到本地已有配置」只认 exe 同目录的 config.json；
        如果程序只在用户改设置时才写文件，从没动过设置的用户重装时就永远没有配置可检测。
        返回 True 表示本次创建了文件。
        """
        if os.path.exists(path):
            return False
        try:
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            cls().save(path)
            return True
        except Exception:
            return False

    def autostart_flags(self) -> str:
        """开机启动时附带的命令行参数。"""
        return {"silent": "--silent", "tray": "--minimized"}.get(self.start_mode, "")

    def save(self, path: str):
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        d = asdict(self)
        d["profiles"] = [asdict(p) for p in self.profiles]
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)

    def current(self) -> Profile:
        return self.profiles[self.active]


class CredentialStore:
    """保管库：{profile_key: {token, dek, user_id, ...}}"""

    def __init__(self, path: str):
        self.vault = Vault(path)
        self._data = self.vault.load()
        if not isinstance(self._data, dict):
            self._data = {}
        if not isinstance(self._data.get("profiles"), dict):
            self._data["profiles"] = {}

    def get(self, key: str) -> Optional[Dict[str, Any]]:
        return self._data["profiles"].get(key)

    def put(self, key: str, state_dict: Dict[str, Any]):
        data = dict(self._data)
        data["profiles"] = dict(self._data["profiles"])
        data["profiles"][key] = state_dict
        self.vault.save(data)
        self._data = data

    def remove(self, key: str):
        data = dict(self._data)
        data["profiles"] = dict(self._data["profiles"])
        data["profiles"].pop(key, None)
        self.vault.save(data)
        self._data = data

    def wipe(self):
        self.vault.wipe()
        self._data = {"profiles": {}}


def state_to_dict(state) -> Dict[str, Any]:
    return {
        "base_url": state.base_url,
        "username": state.username,
        "user_id": state.user_id,
        "token": state.token,
        "expires_at": state.expires_at,
        "dek": crypto.b64u(state.dek),
        "kdf_salt": crypto.b64u(state.kdf_salt),
        "kdf_iterations": state.kdf_iterations,
        "wrapped_dek": crypto.b64u(state.wrapped_dek),
        "default_ttl": state.default_ttl,
        "device_id": state.device_id,
        "saved_at": int(__import__("time").time()),
    }


def dict_to_state(d: Dict[str, Any]):
    from clipsync_core.client import SessionState

    return SessionState(
        base_url=d["base_url"],
        username=d["username"],
        user_id=d["user_id"],
        token=d["token"],
        expires_at=int(d["expires_at"]),
        dek=crypto.unb64u(d["dek"]),
        kdf_salt=crypto.unb64u(d["kdf_salt"]),
        kdf_iterations=int(d["kdf_iterations"]),
        wrapped_dek=crypto.unb64u(d["wrapped_dek"]),
        default_ttl=int(d.get("default_ttl", 86400)),
        device_id=d.get("device_id") or crypto.new_uuid(),
    )
