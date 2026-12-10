import json
import os
from pathlib import Path

PROMPTS = json.loads(Path(__file__).with_name("prompts.json").read_text(encoding="utf-8"))


def env_value(name):
    value = os.getenv(name)
    if value is None and name.startswith("LEFA_"):
        return os.getenv("PIUM_" + name.removeprefix("LEFA_"))
    return value


def data_dir():
    configured = env_value("LEFA_DATA_DIR")
    if configured is not None:
        return Path(configured)

    current = Path(".lefa")
    legacy = Path(".pium")
    if not current.exists() and legacy.is_dir():
        return legacy
    return current
