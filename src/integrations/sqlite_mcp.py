"""Private stdio MCP server for the locally signed-in learner."""
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("lefa-local-sqlite")


def connect():
    path = Path(os.environ["LEFA_MCP_DB"])
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=15)
    db.execute("""
        CREATE TABLE IF NOT EXISTS courses (
            id TEXT PRIMARY KEY, version INTEGER NOT NULL, operation TEXT NOT NULL, body TEXT NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS calendar_receipts (
            operation TEXT NOT NULL, event_key TEXT NOT NULL, receipt TEXT,
            PRIMARY KEY (operation, event_key)
        )
    """)
    db.commit()
    return db


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def read(db, course_id):
    row = db.execute("SELECT version, body FROM courses WHERE id = ?", (course_id,)).fetchone()
    return {**json.loads(row[1]), "version": row[0]} if row else None


@mcp.tool()
def read_course(course_id: str) -> dict:
    """Read the curriculum, saved source segments, and progress for this local course."""
    with closing(connect()) as db:
        return {"course": read(db, course_id)}


@mcp.tool()
def list_courses() -> dict:
    """List saved courses on this single-user installation."""
    with closing(connect()) as db:
        rows = db.execute("SELECT id, version, body FROM courses ORDER BY id").fetchall()
        return {"courses": [
            {"course_id": identifier, "version": version, "title": json.loads(body)["title"]}
            for identifier, version, body in rows
        ]}


@mcp.tool()
def save_course(course_id: str, expected_version: int, operation: str, course: dict) -> dict:
    """Commit an approved course using the version seen at approval time."""
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        current = read(db, course_id)
        if current:
            previous_operation = db.execute("SELECT operation FROM courses WHERE id = ?", (course_id,)).fetchone()[0]
            if previous_operation == operation:
                return {"status": "saved", "version": current["version"]}
        version = current["version"] if current else 0
        if expected_version != version:
            return {"status": "conflict", "version": version}
        if current:
            if course["completed"] != current["completed"]:
                raise ValueError("승인으로 완료 기록을 바꿀 수 없습니다.")
            before = {lesson["lesson_id"]: lesson for lesson in current["lessons"]}
            after = {lesson["lesson_id"]: lesson for lesson in course["lessons"]}
            if any(after.get(key) != before[key] for key in current["completed"]):
                raise ValueError("완료된 수업을 수정할 수 없습니다.")
        db.execute(
            """INSERT INTO courses VALUES (?, ?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET version=excluded.version,
                 operation=excluded.operation, body=excluded.body""",
            (course_id, version + 1, operation, encode(course)),
        )
        return {"status": "saved", "version": version + 1}


@mcp.tool()
def complete_lesson(course_id: str, lesson_id: str) -> dict:
    """Mark one current lesson complete after a direct learner request."""
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        course = read(db, course_id)
        if not course or lesson_id not in {lesson["lesson_id"] for lesson in course["lessons"]}:
            raise ValueError("저장된 과정에서 해당 수업을 찾지 못했습니다.")
        version = course.pop("version")
        if lesson_id in course["completed"]:
            return {"version": version}
        course["completed"].append(lesson_id)
        db.execute("UPDATE courses SET version=?, body=? WHERE id=?", (version + 1, encode(course), course_id))
        return {"version": version + 1}


@mcp.tool()
def calendar_claim(operation: str, event_key: str) -> dict:
    """Reserve an approved event write to prevent duplicate delivery on retries."""
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT receipt FROM calendar_receipts WHERE operation=? AND event_key=?",
                         (operation, event_key)).fetchone()
        if row:
            return {"status": "done", "event": json.loads(row[0])} if row[0] else {"status": "pending"}
        db.execute("INSERT INTO calendar_receipts VALUES (?, ?, NULL)", (operation, event_key))
        return {"status": "claimed"}


@mcp.tool()
def calendar_receipt(operation: str, event_key: str, event: dict) -> dict:
    """Record a confirmed Calendar MCP result."""
    with closing(connect()) as db, db:
        db.execute("UPDATE calendar_receipts SET receipt=? WHERE operation=? AND event_key=?",
                   (encode(event), operation, event_key))
        return {"status": "done"}


@mcp.tool()
def calendar_release(operation: str, event_key: str) -> dict:
    """Release a reserved write after the remote tool explicitly rejected it."""
    with closing(connect()) as db, db:
        db.execute("DELETE FROM calendar_receipts WHERE operation=? AND event_key=? AND receipt IS NULL",
                   (operation, event_key))
        return {"status": "released"}


if __name__ == "__main__":
    mcp.run(transport="stdio")
