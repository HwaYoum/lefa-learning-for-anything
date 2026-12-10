from datetime import timedelta


def lesson_count(goal):
    return goal.get("lesson_count") or min(goal["days"], 60)


def outline_lessons(goal, lessons, *, study_minutes, start_date=None):
    count = lesson_count(goal)
    if len(lessons) != count:
        raise ValueError("과정 계획의 회차 수가 맞지 않습니다.")
    cards = []
    for index, lesson in enumerate(lessons):
        if not 1 <= lesson["estimated_minutes"] <= study_minutes:
            raise ValueError("회차 예상 시간이 학습 시간 한도를 벗어났습니다.")
        offset = index * goal["days"] // count
        card = {**lesson, "lesson_id": f"lesson-{index + 1}", "position": index + 1, "week": offset // 7 + 1}
        if start_date:
            card["recommended_date"] = (start_date + timedelta(days=offset)).isoformat()
        cards.append(card)
    return cards


def lesson_markdown(lesson):
    notes = "\n".join(f"- {note}" for note in lesson["notes"])
    text = (
        f"## 학습 목표\n\n{lesson['objective']}\n\n## 핵심 개념과 예제\n\n{notes}\n\n"
        f"## 실습\n\n{lesson['practice']}\n\n## 확인 질문\n\n{lesson['recap_question']}"
    )
    if lesson.get("next_step"):
        text += f"\n\n## 다음 회차와의 연결\n\n{lesson['next_step']}"
    return text
