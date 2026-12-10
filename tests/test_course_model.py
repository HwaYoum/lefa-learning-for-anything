from src.learning.course import outline_lessons


def test_four_weeks_and_three_sessions_create_twelve_ordered_cards_without_dates():
    goal = {"days": 28, "lesson_count": 12}
    outline = [
        {"title": f"수업 {index}", "objective": "쿼리 작성", "summary": "SQL 실습", "estimated_minutes": 30}
        for index in range(1, 13)
    ]

    lessons = outline_lessons(goal, outline, study_minutes=30)

    assert [lesson["week"] for lesson in lessons] == [1] * 3 + [2] * 3 + [3] * 3 + [4] * 3
    assert [lesson["lesson_id"] for lesson in lessons] == [f"lesson-{index}" for index in range(1, 13)]
    assert all("recommended_date" not in lesson for lesson in lessons)
