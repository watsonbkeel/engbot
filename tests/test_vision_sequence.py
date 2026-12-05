from pathlib import Path
from unittest.mock import Mock

import pytest

from pi.vision import Vision, parse_vision_command


def test_multi_axis_moves_preserve_spoken_order():
    command = parse_vision_command("摄像头向右转30度向上转30度")
    assert [step["direction"] for step in command["steps"]] == ["right", "up"]
    vision = Vision()
    vision._hardware = Mock()
    vision.execute(command)
    assert (vision.x, vision.y) == (30, 30)
    assert [call.args for call in vision._hardware.call_args_list] == [
        ("move",), ("move",)
    ]
    assert vision._hardware.call_args_list[0].kwargs == {"x": 30, "y": 0}
    assert vision._hardware.call_args_list[1].kwargs == {"x": 30, "y": 30}


def test_ambiguous_number_is_not_executed():
    assert parse_vision_command("摄像头向左转七十多") is None


def test_any_ambiguous_or_fractional_move_rejects_whole_plan():
    for text in ('向右转30度向上转七十多','向右转30度然后向上转1.5度',
                 '向右转30度然后向上转三十多度','向右转30度然后向上转-10度'):
        assert parse_vision_command(text) is None, text


def test_failure_stops_remaining_steps_and_preserves_completed_state():
    vision = Vision()
    vision._hardware = Mock(side_effect=[None, RuntimeError('云台控制失败')])
    result = vision.execute(parse_vision_command('向右30度向上30度向左10度'))
    assert vision._hardware.call_count == 2
    assert (vision.x, vision.y) == (30, 0)
    assert '云台控制失败' in result


@pytest.mark.parametrize("text", [
    "向右转30度然后向左转七十多", "拍照再向左转七十多度", "向右转30度向上转三十点五度",
    "向左转-30度然后拍照", "向左转三四十度", "向左转30到40度", "向上转30.5度",
    "向右转30度然后向上一点", "向右转30度然后向左转几十度", "向右转30度然后向上转半圈",
])
def test_ambiguous_plan_rejected_as_a_whole(text):
    assert parse_vision_command(text) is None


@pytest.mark.parametrize("text", ["向左70", "向上三十"])
def test_explicit_direction_can_omit_unit(text):
    assert parse_vision_command(text) is not None


@pytest.mark.parametrize("text", ["告诉我深圳有什么好吃的", "上下三十页", "左右70个人", "下30个订单"])
def test_ordinary_numeric_speech_not_hijacked(text):
    assert parse_vision_command(text) is None


def test_actions_and_center_aliases_follow_spoken_order(tmp_path, monkeypatch):
    monkeypatch.setenv('VISION_HOME_FILE', str(tmp_path / 'home.json'))
    vision = Vision()
    vision.save_default_center()
    events = []
    vision._hardware = lambda action, **kw: events.append((action, kw))
    def capture():
        events.append(("capture", {}))
        vision.latest = Path("fake.jpg")
    vision.capture = capture
    vision.analyze = lambda path: events.append(("analyze", {})) or "桌子"
    result = vision.execute(parse_vision_command("摄像头向右30度拍照归位向上20度再拍照告诉我有什么"))
    assert [event[0] for event in events] == ["move", "capture", "move", "move", "capture", "analyze"]
    assert events[2][1] == {"x": 0, "y": 0}
    assert (vision.x, vision.y) == (0, 20)
    assert "桌子" in result


def test_hardware_failure_stops_remaining_actions_and_preserves_completed_state():
    vision = Vision()
    vision._hardware = Mock(side_effect=[None, RuntimeError("云台控制失败")])
    vision.capture = Mock()
    vision.analyze = Mock()
    result = vision.execute(parse_vision_command("向右转30度然后向上转20度再拍照告诉我有什么"))
    assert vision._hardware.call_count == 2
    assert (vision.x, vision.y) == (30, 0)
    assert result.count("已发送摄像头转动指令") == 1
    assert "云台控制失败" in result
    vision.capture.assert_not_called()
    vision.analyze.assert_not_called()


def test_invalid_intermediate_position_rejected_even_if_final_position_safe():
    vision = Vision()
    vision._hardware = Mock()
    vision.capture = Mock()
    result = vision.execute(parse_vision_command("拍照向上转100度然后向下转50度"))
    assert "安全范围" in result
    vision._hardware.assert_not_called()
    vision.capture.assert_not_called()


def test_multi_axis_out_of_bounds_has_no_partial_move():
    command = parse_vision_command("向右转170度然后向右转20度")
    vision = Vision()
    vision._hardware = Mock()
    result = vision.execute(command)
    assert "安全范围" in result
    vision._hardware.assert_not_called()
    assert (vision.x, vision.y) == (0, 0)
