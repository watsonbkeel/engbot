"""Vision integration tests: no UART, camera, network, or paid model calls."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from pi.vision import Vision, parse_vision_command
from tests.legacy_voice_contract import Chat, route


class VisionCommandsTest(unittest.TestCase):
    def test_compound_arabic(self):
        self.assertEqual(parse_vision_command('摄像头向左转20度然后拍照告诉我有什么'),
                         {'direction':'left','angle':20,'actions':['move','capture','analyze']})

    def test_vosk_spaces_and_chinese_numbers(self):
        result=parse_vision_command('摄像头 向 左 转 二十 度 然后 拍照')
        self.assertEqual(result['angle'],20)
        self.assertEqual(result['actions'],['move','capture'])

    def test_number_variants(self):
        for text,value in [('九十',90),('一百二十',120),('十',10),('两',2)]:
            self.assertEqual(parse_vision_command('云台向右转'+text+'度')['angle'],value)

    def test_non_vision_not_hijacked(self):
        for text in ['告诉我深圳有什么好吃的','转学好吗','看一下天气','你好','上英语课']:
            self.assertIsNone(parse_vision_command(text),text)

    def test_center_and_capture_only(self):
        self.assertEqual(parse_vision_command('摄像头回中')['direction'],'center')
        self.assertEqual(parse_vision_command('拍一张照片')['actions'],['capture'])

    def test_move_preserves_other_axis_and_uses_vendor_sign(self):
        vision=Vision();vision._hardware=Mock()
        vision.execute(parse_vision_command('向左转20度'))
        vision.execute(parse_vision_command('云台向上转10度'))
        self.assertEqual((vision.x,vision.y),(-20,10))
        vision._hardware.assert_called_with('move',x=-20,y=10)

    def test_limit_blocks_io(self):
        vision=Vision();vision._hardware=Mock()
        self.assertIn('安全范围',vision.execute(parse_vision_command('向下转45度')))
        vision._hardware.assert_not_called()

    def test_compound_action_order_and_partial_failure(self):
        vision=Vision();events=[]
        vision._hardware=lambda *a,**kw:events.append('move')
        vision.capture=lambda:events.append('capture') or setattr(vision,'latest',Path('fake.jpg'))
        vision.analyze=lambda p:events.append('analyze') or '桌子'
        result=vision.execute(parse_vision_command('摄像头向左转20度然后拍照告诉我有什么'))
        self.assertEqual(events,['move','capture','analyze']);self.assertIn('桌子',result)

    def test_analysis_disabled_makes_no_paid_request(self):
        with patch.dict(os.environ,{'VISION_ANALYSIS_ENABLED':'0'}):
            self.assertIn('尚未启用',Vision().analyze(Path('does-not-exist')))

    def test_api_url_model_and_no_retry(self):
        import httpx
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'image.jpg';path.write_bytes(b'fake-jpeg')
            calls=[]
            def handle(request):
                import json
                calls.append(request)
                body=json.loads(request.content)
                self.assertEqual(body['model'],'deepseek-flash')
                self.assertEqual(request.url.path,'/v1/chat/completions')
                return httpx.Response(200,json={'choices':[{'message':{'content':'桌上有书。'}}]})
            original=httpx.Client
            with patch.dict(os.environ,{'VISION_ANALYSIS_ENABLED':'1','DEEPSEEK_API_KEY':'test-only',
                                      'DEEPSEEK_BASE_URL':'https://api.deepseek.com/v1','DEEPSEEK_MODEL':'deepseek-flash'}), \
                 patch('httpx.Client',side_effect=lambda **kw:original(transport=httpx.MockTransport(handle),**kw)):
                self.assertEqual(Vision().analyze(path),'桌上有书。')
            self.assertEqual(len(calls),1)

    def test_chat_uses_server_tts_not_llm_for_vision(self):
        poll=Mock();chat=Chat(poll=poll);chat.vision.execute=Mock(return_value='照片已保存。')
        chat._speak_result=Mock()
        self.assertTrue(chat.say_vision('拍一张照片'))
        poll.assert_not_called()
        chat._speak_result.assert_called_once_with({'segments':[{'text':'照片已保存。','language':'zh'}]})

    def test_one_utterance_routes_from_idle(self):
        edge=Mock(active=False,starting=False,final_reply=None);chat=Mock(active=False)
        result=route(edge,chat,'防空营长摄像头向左转二十度然后拍照告诉我有什么',.65,b'')
        self.assertEqual(result,'vision');chat.say_vision.assert_called_once()

    def test_two_utterances_and_no_idle_action(self):
        edge=Mock(active=False,starting=False,final_reply=None);chat=Chat(poll=Mock())
        chat._speak_result=Mock();chat.vision.execute=Mock(return_value='已完成。')
        self.assertEqual(route(edge,chat,'防空营长',.8,b''),'vision_enter')
        self.assertEqual(route(edge,chat,'摄像头向左转二十度',.65,b''),'vision')
        chat.leave_vision();chat.vision.execute.reset_mock()
        self.assertIsNone(route(edge,chat,'摄像头向左转二十度',.65,b''))
        chat.vision.execute.assert_not_called()

    def test_observed_left_asr_variants_require_vision_mode(self):
        edge=Mock(active=False,starting=False,final_reply=None,pending=None)
        for text in ('向佐 移动 三十度','向佐 三十度','向左转30度','向左转三十度'):
            with self.subTest(text=text):
                chat=Chat(poll=Mock());chat._speak_result=Mock()
                chat.vision.execute=Mock(return_value='已完成。')
                self.assertIsNone(route(edge,chat,text,.8,b''))
                chat.vision.execute.assert_not_called()
                chat.enter_vision(announce=False)
                self.assertEqual(route(edge,chat,text,.8,b''),'vision')
                chat.vision.execute.assert_called_once_with(
                    {'direction':'left','angle':30,'actions':['move']})

    def test_observed_left_asr_ambiguous_angle_never_moves(self):
        edge=Mock(active=False,starting=False,final_reply=None,pending=None)
        chat=Chat(poll=Mock());chat._speak_result=Mock()
        chat.vision.execute=Mock()
        chat.enter_vision(announce=False)
        self.assertEqual(route(edge,chat,'向佐 移动 三十多度',.8,b''),'vision_clarify')
        chat.vision.execute.assert_not_called()
        chat._speak_result.assert_called_once()
        self.assertIsNone(parse_vision_command('向右转20度然后向佐移动三十多度'))

    def test_lessons_keep_priority(self):
        edge=Mock(active=True,phase='question');chat=Mock(active=False)
        self.assertEqual(route(edge,chat,'小陈同学摄像头向左转20度',.8,b'audio'),'answer')
        chat.say.assert_not_called()


class VisionWakeModeTest(unittest.TestCase):
    def setUp(self):
        self.edge=Mock(active=False,starting=False,final_reply=None,pending=None)
        self.chat=Chat(poll=Mock(return_value={'ok':True}))
        self.chat._speak_result=Mock()
        self.chat.vision.execute=Mock(return_value='已完成。')

    def test_wake_with_spaces_and_punctuation(self):
        from pi.audio import split_vision_wake
        self.assertEqual(split_vision_wake('防空 营长，向左转20度'),(True,'向左转20度'))
        self.assertEqual(split_vision_wake('这不是防空营长'),(False,'这不是防空营长'))

    def test_wake_enters_without_chat_llm_or_hardware(self):
        self.assertEqual(route(self.edge,self.chat,'防空营长',.8,b''),'vision_enter')
        self.assertTrue(self.chat.vision_active)
        self.chat.poll.assert_not_called();self.chat.vision.execute.assert_not_called()
        self.chat._speak_result.assert_called_once()

    def test_low_confidence_ignored(self):
        self.assertIsNone(route(self.edge,self.chat,'防空营长',.4,b''))
        self.assertFalse(self.chat.vision_active)

    def test_english_switch_exits_vision(self):
        route(self.edge,self.chat,'防空营长',.8,b'')
        self.assertEqual(route(self.edge,self.chat,'小陈同学学英语',.8,b''),'start')
        self.assertFalse(self.chat.vision_active);self.edge.submit.assert_called_once_with('start')

    def test_active_lesson_requires_confirmed_pause_before_vision(self):
        self.edge.active=True;self.edge.phase='question'
        self.assertEqual(route(self.edge,self.chat,'防空营长',.8,b''),'vision_wait_pause')
        self.edge.submit.assert_called_once_with('pause')
        self.assertFalse(self.chat.vision_active)
        self.edge.phase='paused';self.edge.pending=None
        self.assertEqual(route(self.edge,self.chat,'防空营长',.8,b''),'vision_enter')
        self.assertTrue(self.chat.vision_active)
        self.assertEqual(route(self.edge,self.chat,'小陈同学学英语',.8,b''),'resume')
        self.edge.submit.assert_called_with('resume')
        self.assertFalse(self.chat.vision_active)

    def test_english_resumes_paused_lesson_after_vision_exit_or_timeout(self):
        for exit_mode in ('exit','timeout','chat'):
            with self.subTest(exit_mode=exit_mode):
                self.edge.reset_mock();self.edge.active=True;self.edge.phase='paused'
                self.chat.enter_vision(announce=False)
                if exit_mode=='timeout':
                    self.chat.vision_until=1.
                elif exit_mode=='chat':
                    self.chat.local_ack=Mock(return_value=None)
                    route(self.edge,self.chat,'小陈同学',.9,b'')
                else:
                    route(self.edge,self.chat,'退出视觉模式',.9,b'')
                self.assertEqual(route(self.edge,self.chat,'小陈同学学英语',.8,b''),'resume')
                self.edge.submit.assert_called_once_with('resume')
                self.assertFalse(self.chat.vision_active)

    def test_unconfirmed_lesson_cannot_start_hardware(self):
        self.edge.starting=True
        self.assertEqual(route(self.edge,self.chat,'防空营长拍照',.8,b''),'vision_wait_lesson')
        self.chat.vision.execute.assert_not_called()

    def test_vision_environmental_speech_not_forwarded(self):
        route(self.edge,self.chat,'防空营长',.8,b'')
        self.assertIsNone(route(self.edge,self.chat,'今天吃什么',.9,b''))
        self.chat.poll.assert_not_called();self.chat.vision.execute.assert_not_called()

    def test_chat_no_longer_executes_vision(self):
        self.chat.say('摄像头向左转20度然后拍照',True)
        self.chat.vision.execute.assert_not_called()

    def test_legacy_wake_does_not_run_camera(self):
        self.assertIsNone(route(self.edge,self.chat,'小陈同学摄像头向左转20度',.8,b''))
        self.chat.vision.execute.assert_not_called()

    def test_exit_and_chat_switch(self):
        route(self.edge,self.chat,'防空营长',.8,b'')
        self.assertEqual(route(self.edge,self.chat,'退出视觉模式',.9,b''),'vision_exit')
        self.assertFalse(self.chat.vision_active)
        route(self.edge,self.chat,'防空营长',.8,b'')
        self.chat.local_ack=Mock(return_value=None)
        self.assertEqual(route(self.edge,self.chat,'小陈同学',.9,b''),'chat')
        self.assertFalse(self.chat.vision_active)

    def test_paused_lesson_does_not_swallow_chat_after_vision_switch(self):
        self.edge.active=True;self.edge.phase='paused'
        self.chat.enter_vision(announce=False)
        self.chat.local_ack=Mock(return_value=None)
        self.assertEqual(route(self.edge,self.chat,'小陈同学',.9,b''),'chat')
        self.chat.poll.reset_mock()
        self.assertEqual(route(self.edge,self.chat,'今天吃什么',.9,b''),'say')
        self.chat.poll.assert_called_once()
        self.assertEqual(self.chat.poll.call_args.args[:2],('POST','/voice/input'))
        self.edge.submit.assert_not_called()
        self.chat.poll.reset_mock()
        self.assertEqual(route(self.edge,self.chat,'小陈同学学英语',.9,b''),'resume')
        self.edge.submit.assert_called_once_with('resume')
        self.assertFalse(self.chat.active)
        self.chat.poll.assert_not_called()

    def test_camera_command_result_uses_tts_not_model(self):
        route(self.edge,self.chat,'防空营长向左转20度然后拍照',.8,b'')
        self.chat.vision.execute.assert_called_once()
        self.chat.poll.assert_not_called()

    def test_timeout_requires_new_camera_wake(self):
        self.chat.vision_until=1.
        with patch('tests.legacy_voice_contract.time.monotonic',return_value=2.):
            self.assertFalse(self.chat.vision_active)
            self.assertIsNone(route(self.edge,self.chat,'拍一张照片',.9,b''))
        self.chat.vision.execute.assert_not_called()

    def test_low_confidence_followup_does_not_move(self):
        route(self.edge,self.chat,'防空营长',.8,b'')
        self.assertIsNone(route(self.edge,self.chat,'摄像头向左转20度',.4,b''))
        self.chat.vision.execute.assert_not_called()

    def test_speech_failure_does_not_enable_paid_analysis(self):
        self.chat._speak_result.side_effect=RuntimeError('offline')
        with patch.dict(os.environ,{'VISION_ANALYSIS_ENABLED':'0'}):
            self.assertEqual(route(self.edge,self.chat,'防空营长',.8,b''),'vision_enter')
            self.assertEqual(os.environ['VISION_ANALYSIS_ENABLED'],'0')
        self.chat.vision.execute.assert_not_called()

    def test_observed_wake_alias_is_prefix_only(self):
        from pi.audio import split_vision_wake
        self.assertEqual(split_vision_wake('防控 营长'),(True,''))
        self.assertFalse(split_vision_wake('他说防控营长')[0])

    def test_vision_tts_disambiguates_commander_without_changing_wake(self):
        with patch('tests.legacy_voice_contract.read_reply_audio',return_value=None):
            self.chat.vision_message('防空营长已就位，请说摄像头指令。')
        self.chat._speak_result.assert_called_once_with({'segments':[{
            'text':'防空营掌已就位，请说摄像头指令。','language':'zh'}]})
        from pi.audio import split_vision_wake
        self.assertTrue(split_vision_wake('防空营长')[0])
        # User-approved zhang homophones now share the visual wake prefix.
        self.assertTrue(split_vision_wake('防空营掌')[0])

    def test_vision_ack_prefers_precomputed_server_voice(self):
        self.chat.speak_audio=Mock()
        with patch('tests.legacy_voice_contract.read_reply_audio',return_value=b'cached-server-voice'):
            self.chat.enter_vision()
        self.chat.speak_audio.assert_called_once_with(b'cached-server-voice')
        self.chat._speak_result.assert_not_called()
        self.chat.poll.assert_not_called()

    def test_unparsed_visual_request_gets_feedback_not_silence(self):
        self.chat.enter_vision(announce=False)
        self.assertEqual(route(self.edge,self.chat,'摄像头向左转七十多',.9,b''),'vision_clarify')
        self.chat._speak_result.assert_called_once()
        self.chat.vision.execute.assert_not_called()

    def test_reusable_recognizer_warms_once_and_resets_between_utterances(self):
        import sys
        from pi.audio import wav_bytes
        from tests.legacy_voice_contract import ChineseRecognizer
        decoder=Mock()
        decoder.FinalResult.return_value='{"text":"防空营长","result":[{"conf":0.9}]}'
        fake=Mock();fake.KaldiRecognizer.return_value=decoder
        with patch.dict(sys.modules,{'vosk':fake}):
            recognize=ChineseRecognizer(object())
            for _ in range(2):
                self.assertEqual(recognize(wav_bytes(b'\x00\x00'*160)),('防空营长',.9))
        fake.KaldiRecognizer.assert_called_once()
        self.assertEqual(decoder.Reset.call_count,3)

    def test_wake_detection_while_playing(self):
        from tests.legacy_voice_contract import heard_wake
        self.assertTrue(heard_wake('防空 营长'))
        self.assertTrue(heard_wake('小陈 同学'))


if __name__=='__main__':
    unittest.main()
