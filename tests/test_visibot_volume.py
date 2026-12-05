"""Output-volume control must select the playback endpoint, never the microphone."""
import json
from pathlib import Path
import pytest

MIXER = """Simple mixer control 'PCM',0
  Capabilities: pvolume pswitch pswitch-joined
  Playback channels: Front Left - Front Right
  Limits: Playback 0 - 151
  Front Left: Playback 60 [40%] [-17.13dB] [on]
  Front Right: Playback 60 [40%] [-17.13dB] [on]
Simple mixer control 'PCM',1
  Capabilities: pvolume pvolume-joined
  Playback channels: Mono
  Mono: Playback 44 [29%] [-20.13dB]
Simple mixer control 'Mic',0
  Capabilities: cvolume cswitch
  Capture channels: Mono
  Mono: Capture 151 [100%] [-0.06dB] [on]
"""


def alsa(tmp_path, monkeypatch):
    from pi.vision_volume import OutputVolume
    monkeypatch.setenv('PLAYBACK_DEVICE', 'plughw:CARD=MCP01,DEV=0')
    monkeypatch.setenv('VISION_AUDIO_FILE', str(tmp_path / 'route.json'))
    current = [MIXER]
    calls = []
    def runner(args):
        calls.append(args)
        if 'sset' in args:
            percent = next(x for x in args if x.endswith('%'))
            current[0] = MIXER.replace('[40%]', '['+percent+']')
        return current[0]
    return OutputVolume(runner=runner,topology_reader=lambda _:''), calls, current


def test_without_verified_topology_only_selected_playback_control_is_touched(tmp_path,monkeypatch):
    volume,calls,_=alsa(tmp_path,monkeypatch)
    state=volume.read()
    assert state['available'] is True and state['volume']==40 and state['muted'] is False
    assert state['device']=='MCP01' and state['backend']=='alsa'
    assert not any('sset' in c for c in calls)
    result=volume.set({'volume':90,'output_id':state['output_id']})
    assert result['volume']==90
    writes=[c for c in calls if 'sset' in c]
    assert writes==[['amixer','-c','MCP01','sset','PCM,0','playback','90%','unmute']]


@pytest.mark.parametrize('bad',[-1,101,True,'90',1.5,None])
def test_rejects_invalid_percent_before_any_io(tmp_path,monkeypatch,bad):
    from pi.vision_volume import VolumeError
    volume,calls,_=alsa(tmp_path,monkeypatch)
    with pytest.raises(VolumeError):volume.set({'volume':bad,'output_id':'a'*64})
    assert not calls


def test_changed_output_cannot_receive_a_stale_slider_command(tmp_path,monkeypatch):
    from pi.vision_volume import VolumeError
    volume,calls,_=alsa(tmp_path,monkeypatch)
    ident=volume.read()['output_id']
    monkeypatch.setenv('PLAYBACK_DEVICE','plughw:CARD=OtherSpeaker,DEV=0')
    with pytest.raises(VolumeError,match='输出设备已变化'):volume.set({'volume':90,'output_id':ident})
    assert not any('sset' in c for c in calls)


def test_unavailable_or_ambiguous_output_is_not_reported_as_zero(tmp_path,monkeypatch):
    from pi.vision_volume import OutputVolume
    monkeypatch.setenv('VISION_AUDIO_FILE',str(tmp_path/'route.json'))
    monkeypatch.setenv('PLAYBACK_DEVICE','default')
    state=OutputVolume(runner=lambda _:pytest.fail('must not guess default card')).read()
    assert state['available'] is False and state['volume'] is None and state['message']


def test_capture_only_mixer_is_not_adjustable(tmp_path,monkeypatch):
    volume,calls,current=alsa(tmp_path,monkeypatch)
    current[0]=MIXER[MIXER.index("Simple mixer control 'Mic'"):]
    assert volume.read()['available'] is False
    assert not any('sset' in c for c in calls)


def test_muted_output_is_read_and_explicit_volume_unmutes(tmp_path,monkeypatch):
    volume,calls,current=alsa(tmp_path,monkeypatch)
    current[0]=MIXER.replace('[on]','[off]')
    state=volume.read();assert state['muted'] is True
    assert volume.set({'volume':75,'output_id':state['output_id']})['muted'] is False


def test_write_failure_is_not_automatically_retried(tmp_path,monkeypatch):
    from pi.vision_volume import OutputVolume,VolumeError
    volume,calls,_=alsa(tmp_path,monkeypatch)
    ident=volume.read()['output_id'];attempts=[]
    def fail(args):
        if 'sset' in args:attempts.append(args);raise VolumeError('设置未确认')
        return MIXER
    volume=OutputVolume(runner=fail,topology_reader=lambda _:'')
    with pytest.raises(VolumeError):volume.set({'volume':90,'output_id':ident})
    assert len(attempts)==1


def test_bluetooth_volume_uses_selected_sink_without_changing_default_or_mic(tmp_path,monkeypatch):
    from pi.vision_volume import OutputVolume
    route=tmp_path/'route.json';route.write_text(json.dumps({'output':'bluetooth','address':'11:22:33:44:55:66','profile':'a2dp','microphone':False}))
    monkeypatch.setenv('VISION_AUDIO_FILE',str(route));calls=[];percent=[40]
    def runner(args):
        calls.append(args)
        if args[:3]==['pactl','-f','json']:
            return json.dumps([{'name':'bluez_output.11_22_33_44_55_66.1','description':'BT speaker','mute':False,'volume':{'front-left':{'value_percent':str(percent[0])+'%'},'front-right':{'value_percent':str(percent[0])+'%'}}}])
        if args[1]=='set-sink-volume':percent[0]=int(args[-1][:-1])
        return ''
    volume=OutputVolume(runner=runner);state=volume.read()
    result=volume.set({'volume':85,'output_id':state['output_id']})
    assert result['volume']==85 and result['backend']=='pulse'
    assert ['pactl','set-sink-volume','bluez_output.11_22_33_44_55_66.1','85%'] in calls
    assert not any('set-default-sink' in c or 'set-source-volume' in c for c in calls)


def test_volume_api_is_authenticated_and_independent_of_motion_ownership(monkeypatch):
    from fastapi.testclient import TestClient
    from pi.vision_api import create_app
    from pi.vision_volume import OutputVolume
    monkeypatch.setenv('VISION_UNIFIED_CONTROL','0')
    state={'available':True,'volume':40,'output_id':'a'*64}
    monkeypatch.setattr(OutputVolume,'read',lambda _:state)
    calls=[]
    monkeypatch.setattr(OutputVolume,'set',lambda _,body:calls.append(body) or {**state,'volume':body['volume']})
    with TestClient(create_app(token='test-only-volume-token')) as client:
        url='/api/audio/volume';headers={'Authorization':'Bearer test-only-volume-token'}
        assert client.get(url).status_code==401
        assert client.get(url,headers=headers).json()['volume']==40
        assert client.post(url,headers=headers,json={'volume':90,'output_id':'a'*64}).status_code==200
        assert calls==[{'volume':90,'output_id':'a'*64}]
        assert client.post(url,headers=headers,json={'volume':101,'output_id':'a'*64}).status_code==422
        assert client.post(url,headers=headers,json={'volume':50,'output_id':'a'*64,'command':'Mic'}).status_code==422
        assert len(calls)==1


# Captured MCP01 USB feature-unit topology: unit 9 has both master and channels.
USB_MIXER = '''USB Mixer: usb_id=0x17efa03b, ctrlif=1, ctlerr=0
  Unit: 9
    Control: name="PCM Playback Volume", index=1
    Info: id=9, control=2, cmask=0x0, channels=1, type="S16"
  Unit: 9
    Control: name="PCM Playback Volume", index=0
    Info: id=9, control=2, cmask=0x3, channels=2, type="S16"
  Unit: 9
    Control: name="PCM Playback Switch", index=0
    Info: id=9, control=1, cmask=0x0, channels=1, type="INV_BOOLEAN"
  Unit: 10
    Control: name="Mic Capture Volume", index=0
    Info: id=10, control=2, cmask=0x0, channels=1, type="S16"
'''


def usb_volume(tmp_path, monkeypatch, topology=USB_MIXER, fail_channel=False):
    import re
    from pi.vision_volume import OutputVolume, VolumeError
    alsa(tmp_path,monkeypatch)  # Isolate configured playback and route file.
    levels={'PCM,0':40,'PCM,1':29};muted=[False];calls=[]
    def runner(args):
        calls.append(args)
        if 'sset' in args:
            control=args[4]
            if control=='PCM,0' and fail_channel:raise VolumeError('设置未确认')
            levels[control]=int(args[6][:-1])
            if 'unmute' in args:muted[0]=False
        text=MIXER.replace('[40%]',f"[{levels['PCM,0']}%]").replace('[29%]',f"[{levels['PCM,1']}%]")
        if muted[0]:text=text.replace('[on]','[off]',2)
        return text
    topology_box=[topology]
    return OutputVolume(runner=runner,topology_reader=lambda _:topology_box[0]),calls,levels,muted,topology_box


def test_usb_master_read_uses_master_not_louder_channel_percentage(tmp_path,monkeypatch):
    volume,calls,levels,_,_=usb_volume(tmp_path,monkeypatch)
    levels['PCM,0']=100
    assert volume.read()['volume']==29
    assert not any('sset' in c for c in calls)


def test_usb_master_write_sets_master_then_verified_channels_without_changing_mic(tmp_path,monkeypatch):
    volume,calls,levels,muted,_=usb_volume(tmp_path,monkeypatch)
    muted[0]=True;state=volume.read();assert state['muted'] is True
    result=volume.set({'volume':90,'output_id':state['output_id']})
    assert result['volume']==90 and result['muted'] is False
    assert [c for c in calls if 'sset' in c]==[
        ['amixer','-c','MCP01','sset','PCM,1','playback','90%'],
        ['amixer','-c','MCP01','sset','PCM,0','playback','100%','unmute']]
    assert levels=={'PCM,0':100,'PCM,1':90}


def test_usb_master_zero_remains_silent_when_channel_gain_is_normalized(tmp_path,monkeypatch):
    volume,calls,_,_,_=usb_volume(tmp_path,monkeypatch)
    state=volume.read();result=volume.set({'volume':0,'output_id':state['output_id']})
    assert result['volume']==0
    assert [c[4:7] for c in calls if 'sset' in c]==[['PCM,1','playback','0%'],['PCM,0','playback','100%']]


def test_same_named_control_in_different_usb_unit_is_not_a_master_companion(tmp_path,monkeypatch):
    topology=USB_MIXER.replace('Unit: 9\n    Control: name="PCM Playback Volume", index=1','Unit: 12\n    Control: name="PCM Playback Volume", index=1').replace('id=9, control=2, cmask=0x0','id=12, control=2, cmask=0x0')
    volume,calls,_,_,_=usb_volume(tmp_path,monkeypatch,topology)
    state=volume.read();assert state['volume']==40
    volume.set({'volume':80,'output_id':state['output_id']})
    assert [c[4] for c in calls if 'sset' in c]==['PCM,0']


def test_usb_topology_change_invalidates_previous_output_id_before_any_write(tmp_path,monkeypatch):
    from pi.vision_volume import VolumeError
    volume,calls,_,_,topology=usb_volume(tmp_path,monkeypatch)
    state=volume.read();topology[0]=USB_MIXER.replace('Unit: 9','Unit: 12').replace('id=9,','id=12,')
    with pytest.raises(VolumeError,match='输出设备已变化'):volume.set({'volume':90,'output_id':state['output_id']})
    assert not any('sset' in c for c in calls)


def test_partial_usb_group_write_failure_is_reported_without_retry(tmp_path,monkeypatch):
    from pi.vision_volume import VolumeError
    volume,calls,levels,_,_=usb_volume(tmp_path,monkeypatch,fail_channel=True)
    state=volume.read()
    with pytest.raises(VolumeError,match='未确认'):volume.set({'volume':90,'output_id':state['output_id']})
    assert [c[4] for c in calls if 'sset' in c]==['PCM,1','PCM,0']
    assert levels['PCM,1']==90 and levels['PCM,0']==40


def test_usb_channel_normalization_must_be_confirmed_even_if_amixer_exits_zero(tmp_path,monkeypatch):
    from pi.vision_volume import VolumeError
    volume,calls,levels,_,_=usb_volume(tmp_path,monkeypatch)
    original=volume.runner
    def ignored_channel(args):
        if 'sset' in args and args[4]=='PCM,0':
            calls.append(args)
            return ''  # Device acknowledges the command but keeps attenuation.
        return original(args)
    volume.runner=ignored_channel
    state=volume.read()
    with pytest.raises(VolumeError,match='未确认'):
        volume.set({'volume':90,'output_id':state['output_id']})
    assert levels=={'PCM,0':40,'PCM,1':90}
