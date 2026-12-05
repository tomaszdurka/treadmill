import pytest

from treadmill import workout
from treadmill.workout import Segment


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        ("5m@4", Segment(speed=4.0, seconds=300)),
        ("90s@5.5", Segment(speed=5.5, seconds=90)),
        ("1h@3", Segment(speed=3.0, seconds=3600)),
        ("2@2.5", Segment(speed=2.5, seconds=120)),
        ("0.5m@6", Segment(speed=6.0, seconds=30)),
    ],
)
def test_parse_segment(spec, expected):
    assert workout.parse_segment(spec) == expected


@pytest.mark.parametrize("spec", ["5m", "@4", "5x@4", "0s@4", "abc"])
def test_parse_segment_rejects_garbage(spec):
    with pytest.raises(ValueError):
        workout.parse_segment(spec)


def test_from_specs_total():
    plan = workout.from_specs(["5m@3", "10m@5", "5m@3"])
    assert plan.total_seconds == 1200
    assert [s.speed for s in plan.segments] == [3.0, 5.0, 3.0]


def test_load_file(tmp_path):
    path = tmp_path / "walk.toml"
    path.write_text(
        'name = "Easy walk"\n'
        "[[segments]]\nspeed = 3.0\nminutes = 5\n"
        "[[segments]]\nspeed = 5.0\nseconds = 90\n"
        "[[segments]]\nspeed = 4.0\nminutes = 1\nseconds = 30\n"
    )
    plan = workout.load_file(path)
    assert plan.name == "Easy walk"
    assert [s.seconds for s in plan.segments] == [300, 90, 90]


def test_load_file_requires_duration(tmp_path):
    path = tmp_path / "bad.toml"
    path.write_text("[[segments]]\nspeed = 3.0\n")
    with pytest.raises(ValueError, match="needs minutes or seconds"):
        workout.load_file(path)


def test_load_file_requires_segments(tmp_path):
    path = tmp_path / "empty.toml"
    path.write_text('name = "nothing"\n')
    with pytest.raises(ValueError, match="no segments"):
        workout.load_file(path)


@pytest.mark.parametrize(
    ("seconds", "text"),
    [(30, "30s"), (60, "1m"), (90, "1m30s"), (300, "5m"), (3600, "1h00m"), (5400, "1h30m")],
)
def test_format_duration(seconds, text):
    assert workout.format_duration(seconds) == text
