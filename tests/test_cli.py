import sys
from types import SimpleNamespace

import pytest

from src.__main__ import main, show_lessons


@pytest.mark.parametrize(("legacy_dir", "lefa_dir", "expected"), [
    (False, None, ".lefa"),
    (True, None, ".pium"),
    (True, "custom-data", "custom-data"),
])
def test_cli_uses_lefa_data_or_existing_legacy_data(tmp_path, monkeypatch, legacy_dir, lefa_dir, expected):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIUM_DATA_DIR", raising=False)
    monkeypatch.delenv("LEFA_DATA_DIR", raising=False)
    monkeypatch.setattr(sys, "argv", ["src", "--demo", "list"])
    monkeypatch.setattr("src.__main__.load_dotenv", lambda **kwargs: None)
    repo = SimpleNamespace(call=lambda name: [])
    monkeypatch.setattr("src.__main__.demo_services", lambda data: SimpleNamespace(repo=repo))
    if legacy_dir:
        (tmp_path / ".pium").mkdir()
    if lefa_dir:
        monkeypatch.setenv("LEFA_DATA_DIR", lefa_dir)

    assert main() == 0
    assert (tmp_path / expected / "demo").is_dir()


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
