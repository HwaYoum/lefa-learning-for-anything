import os
from pathlib import Path

from dotenv import load_dotenv

from .learning.demo import demo_services
from .learning.workflow import live_services, make_graph

load_dotenv(override=True)
data = Path(os.getenv("PIUM_DATA_DIR", ".pium"))
demo = os.getenv("PIUM_STUDIO_DEMO") == "1"
graph = make_graph(demo_services(data / "demo") if demo else live_services(data), studio=True)
