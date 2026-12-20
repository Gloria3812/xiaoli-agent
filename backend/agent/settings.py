"""
设置模块 —— 用户偏好（默认天气城市、邮箱、SMTP 授权码等）

这些是"能随对话/前端改动"的东西，写进 data/settings.json 持久化。
比如"把天气城市改成合肥"，就真的改掉、而不是嘴上答应。

独立成模块（对齐老师范式）：settings 只做一件事——存/取用户偏好，
不再和通知、调度、监控混在一起。
"""

import json
import os

from .config import DATA_DIR, SETTINGS_FILE
from .storage import save_json, storage_lock


class Settings:
    """用户可改的偏好，key-value 存到 settings.json"""

    def __init__(self, filepath: str = SETTINGS_FILE):
        self.filepath = filepath
        self.data: dict = {}
        self._load()

    def _load(self):
        os.makedirs(DATA_DIR, exist_ok=True)
        if os.path.exists(self.filepath):
            with open(self.filepath, "r", encoding="utf-8") as f:
                self.data = json.load(f)
            if not isinstance(self.data, dict):
                raise ValueError("设置文件格式异常，已保留原件")

    def _save(self):
        os.makedirs(DATA_DIR, exist_ok=True)
        save_json(self.filepath, self.data)

    def get(self, key: str, default=None):
        return self.data.get(key, default)

    def set(self, key: str, value):
        self.update({key: value})

    def update(self, changes):
        with storage_lock:
            candidate = {**self.data, **changes}
            save_json(self.filepath, candidate)
            self.data = candidate


# 全局实例（整个程序共用一个设置）
settings = Settings()
