"""Bluetooth config uses real service contracts; device/provider substitutes stay in tests."""
import json
from pathlib import Path
import pytest


def test_bluetooth_audio_backend_has_strict_address_and_explicit_selection(tmp_path):
    from pi.vision_bluetooth import BluetoothAudio, BluetoothError
    calls=[]
    def run(args,**kw):
        calls.append(args)
        args=[x for x in args if x not in ('--timeout','3','--agent','NoInputNoOutput','25')]
        if args==['pactl','-f','json','list','cards']:return json.dumps([{'name':'bluez_card.11_22_33_44_55_66','profiles':{'a2dp-sink':{'sinks':1,'sources':0,'available':True}}}])
        if args==['pactl','-f','json','list','sinks']:return json.dumps([{'name':'bluez_output.11_22_33_44_55_66.1'}])
        if args==['pactl','-f','json','list','sources']:return '[]'
        if args[:2]==['bluetoothctl','show']:return 'Controller AA:BB:CC:DD:EE:FF Pi\n\tPowered: yes\n'
        if args[:2]==['bluetoothctl','devices']:return 'Device 11:22:33:44:55:66 Test Speaker\n'
        if args[:2]==['bluetoothctl','info']:return 'Device 11:22:33:44:55:66 Test Speaker\n\tName: Test Speaker\n\tPaired: yes\n\tConnected: yes\n\tTrusted: yes\n\tUUID: Audio Sink (0000110b-0000-1000-8000-00805f9b34fb)\n'
        return ''
    audio=BluetoothAudio(tmp_path,runner=run)
    before=audio.status();assert before['adapter']['powered'] and before['devices'][0]['connected']
    assert before['route']['output']=='system'
    with pytest.raises(BluetoothError):audio.action({'action':'connect','address':'11:22:33:44:55:66; reboot'})
    assert not any('reboot' in x for args in calls for x in args)
    audio.action({'action':'select','address':'11:22:33:44:55:66','profile':'a2dp','microphone':False})
    route=json.loads((tmp_path/'vision-audio.json').read_text());assert route['address']=='11:22:33:44:55:66' and route['microphone'] is False
    assert oct((tmp_path/'vision-audio.json').stat().st_mode & 0o777)=='0o600'
    audio.action({'action':'system'})
    assert audio.status()['route']['output']=='system'


def test_bluetooth_pair_failure_never_saves_selected_route(tmp_path):
    from pi.vision_bluetooth import BluetoothAudio,BluetoothError
    def run(args,**kw):
        if 'pair' in args:raise BluetoothError('蓝牙配对未完成，请确认设备处于配对模式')
        if 'info' in args:return 'UUID: Audio Sink (0000110b-0000-1000-8000-00805f9b34fb)'
        return ''
    audio=BluetoothAudio(tmp_path,runner=run)
    with pytest.raises(BluetoothError):audio.action({'action':'pair','address':'11:22:33:44:55:66'})
    assert not (tmp_path/'vision-audio.json').exists()


def test_voice_route_keeps_usb_input_when_bluetooth_is_output_only(tmp_path,monkeypatch):
    from pi.vision_bluetooth import audio_devices
    monkeypatch.setenv('VISION_AUDIO_FILE',str(tmp_path/'vision-audio.json'))
    (tmp_path/'vision-audio.json').write_text(json.dumps({'output':'bluetooth','address':'11:22:33:44:55:66','profile':'a2dp','microphone':False}))
    runner=lambda args:json.dumps([{'name':'bluez_'+('output' if args[-1]=='sinks' else 'input')+'.11_22_33_44_55_66.1'}])
    assert audio_devices('usb-mic','usb-speaker',runner)==('usb-mic','pulse:bluez_output.11_22_33_44_55_66.1')
    (tmp_path/'vision-audio.json').write_text(json.dumps({'output':'bluetooth','address':'11:22:33:44:55:66','profile':'hfp','microphone':True}))
    assert audio_devices('usb-mic','usb-speaker',runner)==('pulse:bluez_input.11_22_33_44_55_66.1','pulse:bluez_output.11_22_33_44_55_66.1')


def test_hfp_accepts_real_capture_sentinel_and_excludes_monitors(tmp_path,monkeypatch):
    from pi.vision_bluetooth import capture_device
    path=tmp_path/'route.json';monkeypatch.setenv('VISION_AUDIO_FILE',str(path))
    path.write_text(json.dumps({'output':'bluetooth','address':'11:22:33:44:55:66','profile':'hfp','microphone':True}))
    nodes=[{'name':'bluez_input.11_22_33_44_55_66.monitor','monitor_of_sink':0},
           {'name':'bluez_input.11_22_33_44_55_66.real','monitor_of_sink':4294967295}]
    assert capture_device('auto',lambda _:json.dumps(nodes))=='pulse:bluez_input.11_22_33_44_55_66.real'


def test_pair_unclassified_discovery_device_can_resolve_audio_after_pair(tmp_path):
    from pi.vision_bluetooth import BluetoothAudio
    paired=False
    def run(args,**kw):
        nonlocal paired
        if 'pair' in args:paired=True;return ''
        if 'info' in args:return 'Paired: yes\nUUID: Audio Sink (0000110b)' if paired else 'Name: Headset'
        return ''
    assert BluetoothAudio(tmp_path,run).action({'action':'pair','address':'11:22:33:44:55:66'})['ok']


def test_missing_speaker_does_not_break_original_mic(tmp_path,monkeypatch):
    from pi.vision_bluetooth import capture_device,playback_device,BluetoothError
    path=tmp_path/'route.json';monkeypatch.setenv('VISION_AUDIO_FILE',str(path))
    path.write_text(json.dumps({'output':'bluetooth','address':'11:22:33:44:55:66','profile':'a2dp','microphone':False}))
    assert capture_device('usb',lambda _:pytest.fail('no pulse input lookup for original mic'))=='usb'
    with pytest.raises(BluetoothError):playback_device('usb',lambda _:'[]')


def test_status_never_scans_or_opens_audio_and_reports_missing_adapter(tmp_path):
    from pi.vision_bluetooth import BluetoothAudio
    calls=[]
    def run(args,**kw):calls.append(args);return 'No default controller available'
    data=BluetoothAudio(tmp_path,run).status()
    assert not data['adapter']['available'] and 'USB' in data['message']
    assert calls==[['bluetoothctl','--timeout','3','show']]
    assert not (tmp_path/'vision-audio.json').exists()


def test_hfp_unsupported_keeps_route(tmp_path):
    from pi.vision_bluetooth import BluetoothAudio,BluetoothError
    def run(args,**kw):
        if 'info' in args:return 'Connected: yes\nUUID: Audio Sink (0000110b)'
        if args[-1]=='cards':return json.dumps([{'name':'bluez_card.11_22_33_44_55_66','profiles':{'a2dp-sink':{'sinks':1,'sources':0}}}])
        pytest.fail(str(args))
    audio=BluetoothAudio(tmp_path,run);audio.save({'output':'system','microphone':False})
    with pytest.raises(BluetoothError,match='不支持'):audio.action({'action':'select','address':'11:22:33:44:55:66','profile':'hfp','microphone':True})
    assert json.loads(audio.path.read_text())['output']=='system'


def test_voice_hot_switch_releases_old_stream_and_can_restore_usb(tmp_path,monkeypatch):
    import sys
    from types import SimpleNamespace
    from unittest.mock import Mock
    import pi.visibot_voice as m
    route=tmp_path/'route.json';monkeypatch.setenv('VISION_AUDIO_FILE',str(route));monkeypatch.setenv('VOSK_ZH_PATH',str(tmp_path));monkeypatch.setenv('CAPTURE_DEVICE','auto')
    monkeypatch.setitem(sys.modules,'vosk',SimpleNamespace(SetLogLevel=lambda _:None,Model=lambda _:None))
    monkeypatch.setattr(m,'ChineseRecognizer',Mock())
    class SpeechStub:
        def __init__(self,*args,**kwargs):
            self.epoch=0;self.refresh_pending_epoch=None;self.refresh_completed=None
            self.clear_pending=Mock();self.interrupt=Mock();self.close=Mock();self.say=Mock()
    monkeypatch.setattr(m,'Speech',SpeechStub)
    # Keep a real class boundary: CommandPipeline installs the shared session lock.
    class VoiceStub:
        def __init__(self,**kwargs):
            self.until=0.;self.client=Mock();self.client.poll_message.return_value=None
        def sync_terminal(self):return False
    monkeypatch.setattr(m,'VisualVoice',VoiceStub)
    monkeypatch.setattr(m,'find_usb_mic',Mock(return_value='usb-original'))
    monkeypatch.setattr(m,'capture_device',lambda default:'pulse:headset-mic' if m.read_route().get('microphone') else default)
    calls=[];processes=[]
    def popen(args,**kw):
        calls.append(args);p=Mock(stdout=Mock());processes.append(p);return p
    monkeypatch.setattr(m.subprocess,'Popen',popen)
    class Closed:
        n=0
        def is_set(self):return self.n>=3
        def wait(self,_):pass
    closed=Closed()
    class Selector:
        def register(self,*_):pass
        def unregister(self,*_):pass
        def close(self):pass
        def select(self,**kw):
            closed.n+=1
            route.write_text(json.dumps({'output':'bluetooth','address':'11:22:33:44:55:66','profile':'hfp','microphone':True} if closed.n==1 else {'output':'system','microphone':False}))
            return []
    monkeypatch.setattr(m.selectors,'DefaultSelector',Selector)
    m.voice_loop(closed)
    assert [c[0] for c in calls]==['arecord','parecord','arecord']
    assert calls[1][1]=='--device=headset-mic'
    for process in processes:process.terminate.assert_called_once();process.wait.assert_called_once();process.stdout.close.assert_called_once()
