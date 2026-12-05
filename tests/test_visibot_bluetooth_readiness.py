"""Readiness is observed per route; it never opens capture or changes defaults."""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from pi.vision_bluetooth import BluetoothAudio, BluetoothError, is_capture, capture_device, capture_command


ADDRESS = '11:22:33:44:55:66'
CARD = 'bluez_card.11_22_33_44_55_66'
SINK = {'name': 'bluez_output.11_22_33_44_55_66.1'}
SOURCE = {'name': 'bluez_input.11_22_33_44_55_66.1', 'monitor_of_sink': 4294967295}


class BluetoothReadinessTests(unittest.TestCase):
    def make_audio(self, directory, profile='headset-head-unit-msbc', sources=None, sinks=None):
        calls = []
        def run(args, **kwargs):
            calls.append(args)
            if 'show' in args:
                return 'Controller AA:BB:CC:DD:EE:FF Pi\nPowered: yes\n'
            if 'devices' in args:
                return 'Device ' + ADDRESS + ' Speaker\n'
            if 'info' in args:
                return 'Connected: yes\nUUID: Audio Sink (0000110b)\n'
            if args[:4] == ['pactl', '-f', 'json', 'list']:
                return json.dumps({'cards': [{'name': CARD, 'active_profile': profile,
                    'profiles': {'a2dp-sink': {'sinks': 1, 'sources': 0},
                                 'headset-head-unit-msbc': {'sinks': 1, 'sources': 1}}}],
                    'sinks': [SINK] if sinks is None else sinks,
                    'sources': [SOURCE] if sources is None else sources}[args[-1]])
            return ''
        return BluetoothAudio(directory, run), calls

    def test_separate_readiness_excludes_monitor_and_reports_profile(self):
        with TemporaryDirectory() as directory:
            audio, calls = self.make_audio(directory, sources=[{
                'name': SOURCE['name'], 'properties': {'media.class': 'Audio/Sink'}}])
            audio.save({'output': 'bluetooth', 'address': ADDRESS, 'profile': 'hfp', 'microphone': True})
            state = audio.status()
            self.assertTrue(state['output_ready'])
            self.assertFalse(state['microphone_ready'])
            self.assertFalse(state['audio_ready'])
            self.assertEqual(state['active_profile'], 'headset-head-unit-msbc')
            self.assertFalse(any('set-card-profile' in call for call in calls))

    def test_a2dp_never_claims_original_microphone_verified(self):
        with TemporaryDirectory() as directory:
            audio, _ = self.make_audio(directory, profile={'name': 'a2dp-sink'})
            audio.save({'output': 'bluetooth', 'address': ADDRESS, 'profile': 'a2dp', 'microphone': False})
            state = audio.status()
            self.assertTrue(state['output_ready'])
            self.assertIsNone(state['microphone_ready'])
            self.assertTrue(state['audio_ready'])

    def test_stale_hfp_route_is_not_ready_when_card_is_a2dp(self):
        with TemporaryDirectory() as directory:
            audio, _ = self.make_audio(directory, profile='a2dp-sink')
            audio.save({'output': 'bluetooth', 'address': ADDRESS, 'profile': 'hfp', 'microphone': True})
            state = audio.status()
            self.assertFalse(state['microphone_ready'])
            self.assertFalse(state['audio_ready'])
            self.assertIn('模式', state['route_error'])

    def test_muted_microphone_is_not_ready(self):
        with TemporaryDirectory() as directory:
            audio, _ = self.make_audio(directory, sources=[dict(SOURCE, mute=True)])
            audio.save({'output': 'bluetooth', 'address': ADDRESS, 'profile': 'hfp', 'microphone': True})
            self.assertFalse(audio.status()['microphone_ready'])

    def test_failed_select_restores_previous_profile_and_route(self):
        with TemporaryDirectory() as directory:
            audio, calls = self.make_audio(directory, profile='a2dp-sink', sources=[])
            audio.save({'output': 'system', 'microphone': False})
            from unittest.mock import patch
            with patch('pi.vision_bluetooth.time.monotonic', side_effect=[0., 4.]):
                with self.assertRaises(BluetoothError):
                    audio.action({'action': 'select', 'address': ADDRESS, 'profile': 'hfp', 'microphone': True})
            self.assertEqual(calls[-1], ['pactl', 'set-card-profile', CARD, 'a2dp-sink'])
            self.assertEqual(json.loads(audio.path.read_text()), {'output': 'system', 'microphone': False})

    def test_monitor_properties_are_rejected_even_without_monitor_suffix(self):
        for properties in ({'device.class': 'monitor'}, {'media.class': 'Audio/Sink'},
                           {'node.name': 'bluez_input.any.monitor'}):
            with self.subTest(properties=properties):
                self.assertFalse(is_capture({'name': SOURCE['name'], 'properties': properties}))

    def test_original_pulse_input_also_rejects_monitor(self):
        from unittest.mock import patch
        with TemporaryDirectory() as directory, patch.dict('os.environ', {'VISION_AUDIO_FILE': str(Path(directory)/'route.json')}):
            with self.assertRaises(BluetoothError):
                capture_device('pulse:loopback', lambda _: json.dumps([{
                    'name': 'loopback', 'properties': {'media.class': 'Audio/Sink'}}]))

    def test_direct_capture_command_cannot_open_monitor(self):
        with self.assertRaises(BluetoothError):
            capture_command('pulse:bluez_output.any.monitor')


if __name__ == '__main__':
    unittest.main()
