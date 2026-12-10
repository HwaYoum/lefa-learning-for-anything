from dotenv import load_dotenv

from .config import data_dir, env_value
from .learning.demo import demo_services
from .learning.workflow import live_services, make_graph

load_dotenv(override=True)
data = data_dir()
demo = env_value("LEFA_STUDIO_DEMO") == "1"
graph = make_graph(demo_services(data / "demo") if demo else live_services(data), studio=True)
