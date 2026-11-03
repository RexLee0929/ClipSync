"""日志：写到 <数据目录>\\logs，按大小轮转，不记录任何明文内容。

数据目录可由用户在设置里改（见 paths.set_data_root），因此提供 reconfigure()
在运行时切换日志落点，不必重启程序。
"""

from __future__ import annotations

import logging
import os
import sys
from logging.handlers import RotatingFileHandler

from clipsync_win import paths

MAX_BYTES = 2 * 1024 * 1024
BACKUP_COUNT = 3

_LEVEL = logging.INFO


def log_dir() -> str:
    return paths.log_dir()


def log_file() -> str:
    return os.path.join(log_dir(), "clipsync.log")


def setup(level: int = logging.INFO) -> logging.Logger:
    global _LEVEL
    _LEVEL = level
    logger = logging.getLogger("clipsync")
    logger.setLevel(level)
    for h in list(logger.handlers):
        logger.removeHandler(h)
        try:
            h.close()
        except Exception:
            pass

    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")

    try:
        fh = RotatingFileHandler(log_file(), maxBytes=MAX_BYTES, backupCount=BACKUP_COUNT,
                                 encoding="utf-8")
        fh.setFormatter(fmt)
        logger.addHandler(fh)
    except Exception:
        pass

    if sys.stdout is not None and not _is_frozen():
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        logger.addHandler(sh)

    logger.propagate = False
    return logger


def reconfigure() -> logging.Logger:
    """数据目录改变后重新挂载日志文件（保留原日志级别）。"""
    return setup(_LEVEL)


def _is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def open_path(path: str) -> str:
    try:
        if sys.platform.startswith("win"):
            os.startfile(path)  # noqa: S606
        else:
            import subprocess

            subprocess.Popen(["xdg-open", path])
    except Exception:
        pass
    return path


def open_log_dir():
    return open_path(log_dir())
