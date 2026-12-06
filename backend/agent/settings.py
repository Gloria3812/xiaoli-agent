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

    def _save(self):
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(self.filepath, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)

    def get(self, key: str, default=None):
        return self.data.get(key, default)

    def set(self, key: str, value):
        self.data[key] = value
        self._save()


# 全局实例（整个程序共用一个设置）
settings = Settings()
