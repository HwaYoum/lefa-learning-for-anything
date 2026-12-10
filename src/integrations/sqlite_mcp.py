"""Project's own MCP server: the learner's topics and lesson progress live in SQLite, curricula in the topic folders (stdio)."""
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
    db.execute("CREATE TABLE IF NOT EXISTS topics (topic TEXT PRIMARY KEY, title TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP)")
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
    with closing(connect(os.environ["LEFA_PROGRESS_DB"])) as db:
        names = [row[0] for row in db.execute("SELECT topic FROM topics ORDER BY created_at, topic")]
    topics = []
    for name in names:
        course = load(name)
        if course:
            topics.append({"topic": name, "title": course["title"], "lessons_total": len(course["lessons"]),
                           "lessons_done": len(done(name) & {x["lesson_id"] for x in course["lessons"]})})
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


@mcp.tool()
def register_topic(topic: str, title: str) -> dict:
    """Record a topic in the learner's topic table (new or renamed)."""
    with closing(connect(os.environ["LEFA_PROGRESS_DB"])) as db, db:
        db.execute("INSERT INTO topics (topic, title) VALUES (?, ?) ON CONFLICT(topic) DO UPDATE SET title=excluded.title", (topic, title))
    return {"topic": topic, "title": title}


@mcp.tool()
def mark_lesson_done(topic: str, lesson_id: str) -> dict:
    """Record that the learner finished a lesson, then return the topic's updated outline."""
    course = load(topic)
    if course is None or lesson_id not in {x["lesson_id"] for x in course["lessons"]}:
        return {"error": "topic or lesson not found", "topic": topic, "lesson_id": lesson_id}
    with closing(connect(os.environ["LEFA_PROGRESS_DB"])) as db, db:
        db.execute("INSERT OR IGNORE INTO progress VALUES (?, ?)", (topic, lesson_id))
    return topic_progress(topic)


if __name__ == "__main__":
    mcp.run(transport="stdio")
