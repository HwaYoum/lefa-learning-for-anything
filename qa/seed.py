"""Reset the QA fixtures: uv run python -m qa.seed

Creates topic `asyncio-basics` (5 lessons, lesson-01/02 completed, source notes in docs/) in the data folder.
It never touches other topics.
"""
import json
import shutil
from contextlib import closing
from pathlib import Path

from src.config import progress_db, topics_dir
from src.integrations.sqlite_mcp import connect

TOPIC = "asyncio-basics"
LESSONS = [
    ("이벤트 루프 이해", "이벤트 루프가 작업을 실행하고 asyncio.run()이 루프를 만드는 방식을 설명한다"),
    ("코루틴과 await", "async def 코루틴이 바로 실행되지 않는 이유와 await의 양보 동작을 설명한다"),
    ("Task와 gather", "create_task와 gather로 여러 작업을 동시에 실행하고 결과 순서를 설명한다"),
    ("타임아웃과 취소", "wait_for 타임아웃과 Task 취소(CancelledError) 처리 방법을 설명한다"),
    ("비동기 코드 프로파일링", "비동기 코드의 병목을 프로파일러로 측정하는 방법을 설명한다"),
]


def main():
    folder = topics_dir() / TOPIC
    shutil.rmtree(folder, ignore_errors=True)
    (folder / "docs").mkdir(parents=True)
    shutil.copy(Path(__file__).parent / "docs" / "asyncio-guide.md", folder / "docs")
    lessons = [{"lesson_id": f"lesson-{i:02d}", "title": title, "objective": goal, "estimated_minutes": 30} for i, (title, goal) in enumerate(LESSONS, 1)]
    (folder / "curriculum.json").write_text(json.dumps(
        {"topic": TOPIC, "title": "파이썬 asyncio 기초", "goal": "asyncio로 동시성 코드를 작성한다", "lessons": lessons},
        ensure_ascii=False, indent=1), encoding="utf-8")
    with closing(connect(progress_db())) as db, db:
        db.execute("INSERT INTO topics (topic, title) VALUES (?, ?) ON CONFLICT(topic) DO UPDATE SET title=excluded.title", (TOPIC, "파이썬 asyncio 기초"))
        db.execute("DELETE FROM progress WHERE topic=?", (TOPIC,))
        db.executemany("INSERT INTO progress VALUES (?, ?)", [(TOPIC, "lesson-01"), (TOPIC, "lesson-02")])
    print(f"{folder} 준비 완료: 5회차 중 lesson-01, lesson-02 완료")


if __name__ == "__main__":
    main()
