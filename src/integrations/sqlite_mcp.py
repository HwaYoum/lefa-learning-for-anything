"""Project's own MCP server: reads the learner's topic folders and the SQLite progress table (stdio)."""
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("lefa-topics")


def connect(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=15)
    db.execute("CREATE TABLE IF NOT EXISTS progress (topic TEXT, lesson_id TEXT, PRIMARY KEY (topic, lesson_id))")
    return db


def load(topic):
    file = Path(os.environ["LEFA_TOPICS_DIR"]) / topic / "curriculum.json"
    return json.loads(file.read_text(encoding="utf-8")) if file.is_file() else None


def done(topic):
    with closing(connect(os.environ["LEFA_PROGRESS_DB"])) as db:
        return {row[0] for row in db.execute("SELECT lesson_id FROM progress WHERE topic=?", (topic,))}


@mcp.tool()
def list_topics() -> dict:
    """List this learner's topics with a one-line progress summary each."""
    root = Path(os.environ["LEFA_TOPICS_DIR"])
    topics = []
    for folder in sorted(root.iterdir()) if root.is_dir() else []:
        course = load(folder.name)
        if course:
            topics.append({"topic": folder.name, "title": course["title"], "lessons_total": len(course["lessons"]),
                           "lessons_done": len(done(folder.name) & {x["lesson_id"] for x in course["lessons"]})})
    return {"topics": topics}


@mcp.tool()
def topic_progress(topic: str) -> dict:
    """Return one topic's full outline (every lesson) with which lessons are completed."""
    course = load(topic)
    if course is None:
        return {"error": "topic not found", "topic": topic}
    completed = done(topic)
    lessons = [{"lesson_id": x["lesson_id"], "title": x["title"], "done": x["lesson_id"] in completed}
               for x in course["lessons"]]
    pending = [x["lesson_id"] for x in lessons if not x["done"]]
    return {"topic": topic, "title": course["title"], "goal": course.get("goal", ""), "lessons": lessons,
            "completed": [x["lesson_id"] for x in lessons if x["done"]], "next_lesson_id": pending[0] if pending else None,
            "percent": round(100 * (len(lessons) - len(pending)) / len(lessons)) if lessons else 0}


if __name__ == "__main__":
    mcp.run(transport="stdio")
