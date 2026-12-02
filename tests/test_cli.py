from pium.__main__ import show_lessons


def test_show_lessons_distinguishes_segments_from_the_same_video(capsys):
    title = "SQL 입문 강의"
    first_url = "https://www.youtube.com/watch?v=SQLdemo0001&t=0s"
    second_url = "https://www.youtube.com/watch?v=SQLdemo0001&t=60s"
    show_lessons([{
        "lesson_id": "lesson-1",
        "title": "SELECT 배우기",
        "objective": "원하는 열을 조회한다.",
        "sources": [
            {"id": "SQLdemo0001:0-60", "start": 0, "end": 60, "title": title,
             "concept": "SQL 사용 이유", "url": first_url},
            {"id": "SQLdemo0001:60-120", "start": 60, "end": 120, "title": title,
             "concept": "SELECT와 FROM 실습", "url": second_url},
        ],
    }])

    output = capsys.readouterr().out
    assert f"00:00–01:00 · SQL 사용 이유 · {first_url}" in output
    assert f"01:00–02:00 · SELECT와 FROM 실습 · {second_url}" in output
    assert output.count(title) == 1
