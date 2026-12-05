"""The active voice runtime must have no English lesson or chat routing."""
from unittest.mock import Mock

def test_english_wake_never_enters_visual_or_classroom():
 from pi.visibot_voice import VisualVoice
 client=Mock();voice=VisualVoice(client=client,speak=Mock())
 assert voice.handle('小陈同学学英语',.99) is False
 client.task_text.assert_not_called()
 client.execute.assert_not_called()


def test_visual_wake_and_diverse_goal_go_directly_to_owner():
 from pi.visibot_voice import VisualVoice
 client=Mock();say=Mock();voice=VisualVoice(client=client,speak=say)
 assert voice.handle('防空营长，你能否找到一个很帅的男人',.95)
 client.task_text.assert_called_once_with('你能否找到一个很帅的男人')
 client.execute.assert_not_called()


def test_idle_environmental_goal_requires_visual_wake():
 from pi.visibot_voice import VisualVoice
 client=Mock();voice=VisualVoice(client=client,speak=Mock())
 assert voice.handle('找到一个人脸',.99) is False
 assert voice.handle('防空营长',.9)
 assert voice.handle('找到一个人脸',.95)
 client.task_text.assert_called_once_with('找到一个人脸')
