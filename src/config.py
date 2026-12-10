import os
from pathlib import Path


def env(name, default=""):
    return (os.getenv(name) or default).strip()


def data_dir():
    return Path(env("LEFA_DATA_DIR", ".lefa"))


def topics_dir():
    return data_dir() / "topics"


def video_budget():
    """Seconds of video Gemini may analyse per thread (uncached windows only)."""
    return int(env("LEFA_VIDEO_BUDGET_SECONDS", "1800"))


def progress_db():
    return data_dir() / "progress.sqlite3"
