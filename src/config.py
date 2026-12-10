import os
from pathlib import Path


def env(name, default=""):
    return (os.getenv(name) or default).strip()


def data_dir():
    return Path(env("LEFA_DATA_DIR", ".lefa"))


def topics_dir():
    return data_dir() / "topics"


def progress_db():
    return data_dir() / "progress.sqlite3"
