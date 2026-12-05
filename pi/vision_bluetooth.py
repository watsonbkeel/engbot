"""BlueZ pairing and application-only PipeWire routing; never changes boot UARTs.

No shell commands, default-sink changes, audio capture or playback during status.
"""
from __future__ import annotations
import json,os,re,subprocess,tempfile,time
from pathlib import Path
from threading import RLock
from typing import Literal
from pydantic import BaseModel,ConfigDict,StrictBool,model_validator

MAC=r'[0-9A-F]{2}(?::[0-9A-F]{2}){5}'
UNAVAILABLE='未发现蓝牙适配器；内置蓝牙可能为云台串口关闭，请接入USB蓝牙适配器后刷新'
class BluetoothError(RuntimeError):pass

class BluetoothInput(BaseModel):
    model_config=ConfigDict(extra='forbid')
    action:Literal['power_on','scan','pair','connect','disconnect','select','system','test_output']
    address:str|None=None
    profile:Literal['a2dp','hfp']='a2dp'
    microphone:StrictBool=False
    @model_validator(mode='after')
    def check(self):
        if self.action in ('pair','connect','disconnect','select'):
            if not isinstance(self.address,str) or not re.fullmatch(MAC,self.address.upper()):raise ValueError('蓝牙地址无效')
            self.address=self.address.upper()
        elif self.address is not None:raise ValueError('该操作不能携带设备地址')
        if self.microphone and (self.action!='select' or self.profile!='hfp'):raise ValueError('耳机麦克风须选择HFP通话模式')
        return self

def audio_path():return Path(os.environ.get('VISION_AUDIO_FILE',str(Path(os.environ.get('STATE_DIRECTORY','/var/lib/english-class-edge'))/'vision-audio.json')))
def read_route(path=None):
    path=path or audio_path()
    if not path.exists():return {'output':'system','microphone':False}
    try:
        value=json.loads(path.read_text())
        if value.get('output')=='system':return {'output':'system','microphone':False}
        if (value.get('output')!='bluetooth' or not re.fullmatch(MAC,value.get('address','')) or value.get('profile') not in ('a2dp','hfp') or type(value.get('microphone')) is not bool or (value['microphone'] and value['profile']!='hfp')):raise ValueError()
        return {k:value[k] for k in ('output','address','profile','microphone')}
    except (OSError,ValueError,TypeError):raise BluetoothError('音频配置无效，请恢复原音频或重新选择蓝牙设备') from None

def audio_environment():
    env=os.environ.copy();env.setdefault('XDG_RUNTIME_DIR','/run/user/'+str(os.getuid()));env.setdefault('PULSE_SERVER','unix:'+env['XDG_RUNTIME_DIR']+'/pulse/native');env['LC_ALL']='C';return env

def execute(args,timeout=5):
    try:result=subprocess.run(args,capture_output=True,text=True,timeout=timeout,env=audio_environment(),check=False)
    except (OSError,subprocess.TimeoutExpired):raise BluetoothError('蓝牙或音频服务未响应，请检查适配器及系统音频服务') from None
    output=result.stdout
    if result.returncode or re.search(r'(?im)\b(Failed|AuthenticationFailed|ConnectionAttemptFailed|not available|not ready|No default controller)\b',output):raise BluetoothError('蓝牙操作未完成，请确认设备已进入配对模式且未被手机占用')
    return output

def pulse_list(kind,runner=execute):
    try:
        value=json.loads(runner(['pactl','-f','json','list',kind]))
        if not isinstance(value,list):raise ValueError()
        return value
    except (ValueError,TypeError):raise BluetoothError('音频服务返回无效，请刷新后重试') from None

def matches(node,address):
    props=node.get('properties',{});address=address.upper()
    return any(str(props.get(k,'')).upper()==address for k in ('api.bluez5.address','device.string','bluetooth.address')) or address.replace(':','_') in str(node.get('name','')).upper()

def is_capture(node):
    props=node.get('properties',{})
    return (bool(node.get('name'))
            and not str(node.get('name','')).lower().endswith('.monitor')
            and not str(props.get('node.name','')).lower().endswith('.monitor')
            and node.get('monitor_of_sink') in (None,4294967295,'4294967295')
            and not node.get('monitor_source')
            and str(props.get('device.class','')).lower()!='monitor'
            and str(props.get('media.class','')).lower() not in ('audio/sink','audio/sink/virtual'))

def active_profile(card):
    value=card.get('active_profile') if card else None
    return value.get('name') if isinstance(value,dict) else value if isinstance(value,str) else None

def profile_matches(profile,mode):
    return bool(profile and profile.startswith('headset-head-unit' if mode=='hfp' else 'a2dp-sink'))

def node_ready(node):
    if not node or not node.get('name') or node.get('mute') is True:return False
    port=next((p for p in node.get('ports',[]) if p.get('name')==node.get('active_port')),None)
    return not port or port.get('availability') not in (False,'no','not available')

def audio_nodes(address,runner=execute):
    sink=next((n for n in pulse_list('sinks',runner) if matches(n,address)),None)
    source=next((n for n in pulse_list('sources',runner) if matches(n,address) and is_capture(n)),None)
    return sink,source

def audio_devices(capture,playback,runner=execute):
    route=read_route()
    if route['output']=='system':return capture,playback
    sink,source=audio_nodes(route['address'],runner)
    if not sink:raise BluetoothError('已选蓝牙音频未连接；请在网页重连或恢复原音频')
    if route['microphone'] and not source:raise BluetoothError('蓝牙耳机麦克风不可用；请重连HFP或恢复原麦克风')
    return ('pulse:'+source['name'] if route['microphone'] else capture),'pulse:'+sink['name']

def capture_device(default,runner=execute):
    route=read_route()
    if not route.get('microphone'):
        if default.startswith('pulse:'):
            source=next((n for n in pulse_list('sources',runner) if n.get('name')==default[6:] and is_capture(n)),None)
            if not source:raise BluetoothError('原麦克风未就绪；扬声器回环不能用作语音输入')
        return default
    source=next((n for n in pulse_list('sources',runner) if matches(n,route['address']) and is_capture(n)),None)
    if not source:raise BluetoothError('蓝牙耳机麦克风不可用；请重连HFP或恢复原麦克风')
    return 'pulse:'+source['name']

def playback_device(default,runner=execute):
    route=read_route()
    if route['output']=='system':return default
    sink=next((n for n in pulse_list('sinks',runner) if matches(n,route['address'])),None)
    if not sink:raise BluetoothError('已选蓝牙音频未连接；请在网页重连或恢复原音频')
    return 'pulse:'+sink['name']

def playback_command(device):
    if device.startswith('pulse:'):return ['paplay','--device='+device[6:]]
    return ['aplay','-q','-D',device]
def capture_command(device):
    if device.startswith('pulse:'):
        if not device[6:] or device[6:].lower().endswith('.monitor'):raise BluetoothError('扬声器回环不能用作语音输入')
        return ['parecord','--device='+device[6:],'--raw','--format=s16le','--rate=16000','--channels=1']
    return ['arecord','-q','-D',device,'-t','raw','-f','S16_LE','-r','16000','-c','1']

class BluetoothAudio:
    def __init__(self,state_dir,runner=None):
        self.path=Path(os.environ.get('VISION_AUDIO_FILE',str(Path(state_dir)/'vision-audio.json')));self.runner=runner or execute;self.lock=RLock()
    def save(self,route):
        self.path.parent.mkdir(parents=True,exist_ok=True)
        fd,name=tempfile.mkstemp(dir=self.path.parent,prefix='.vision-audio-')
        try:
            with os.fdopen(fd,'w') as stream:os.fchmod(stream.fileno(),0o600);json.dump(route,stream);stream.flush();os.fsync(stream.fileno())
            os.replace(name,self.path)
        finally:Path(name).unlink(missing_ok=True)
    def info(self,address):
        text=self.runner(['bluetoothctl','--timeout','3','info',address])
        def flag(name):return bool(re.search(r'(?m)^\s*'+name+r': yes\s*$',text))
        name=re.search(r'(?m)^\s*Name: (.+)$',text)
        return {'address':address,'name':(name[1][:120] if name else address),'paired':flag('Paired'),'connected':flag('Connected'),'trusted':flag('Trusted'),'audio':bool(re.search(r'0000110[ab]|0000111[ef]|00001108|Icon: audio-(headset|headphones|card)',text,re.I))}
    def status(self):
        route_error=''
        try:route=read_route(self.path)
        except BluetoothError as exc:route={'output':'invalid','microphone':False};route_error=str(exc)
        readiness={'audio_ready':False,'output_ready':False,'microphone_ready':False if route.get('microphone') else None,'active_profile':None}
        try:controller=self.runner(['bluetoothctl','--timeout','3','show'])
        except BluetoothError:return {'adapter':{'available':False,'powered':False},'devices':[],'route':route,'route_error':route_error,'message':UNAVAILABLE,**readiness}
        address=re.search(r'Controller ('+MAC+r')',controller,re.I)
        if not address:return {'adapter':{'available':False,'powered':False},'devices':[],'route':route,'route_error':route_error,'message':UNAVAILABLE,**readiness}
        powered=bool(re.search(r'(?m)^\s*Powered: yes\s*$',controller));devices=[]
        listing=self.runner(['bluetoothctl','--timeout','3','devices']);deadline=time.monotonic()+6
        for found in re.finditer(r'(?m)^Device ('+MAC+r') (.+)$',listing,re.I):
            if len(devices)>=20 or time.monotonic()>deadline:break
            try:devices.append(self.info(found[1].upper()))
            except BluetoothError:devices.append({'address':found[1].upper(),'name':found[2][:120],'paired':False,'connected':False,'trusted':False,'audio':False,'error':'设备信息未确认'})
        if route['output']=='bluetooth':
            try:
                card=next((c for c in pulse_list('cards',self.runner) if matches(c,route['address'])),None)
                profile=active_profile(card);sink,source=audio_nodes(route['address'],self.runner)
                same_profile=profile_matches(profile,route['profile'])
                readiness['active_profile']=profile
                readiness['output_ready']=same_profile and node_ready(sink)
                if route['microphone']:readiness['microphone_ready']=same_profile and node_ready(source)
                readiness['audio_ready']=bool(readiness['output_ready'] and (readiness['microphone_ready'] or not route['microphone']))
                if not same_profile:route_error='实际蓝牙音频模式与所选模式不一致，请重新选择音频用途'
                elif not readiness['output_ready']:route_error='蓝牙输出未就绪，请检查连接、静音和输出端口'
                elif route['microphone'] and not readiness['microphone_ready']:route_error='蓝牙麦克风未就绪，请检查HFP输入、静音和输入端口'
            except BluetoothError as exc:route_error=str(exc)
        return {'adapter':{'available':True,'address':address[1].upper(),'powered':powered},'devices':devices,'route':route,**readiness,'route_error':route_error,'message':'蓝牙已开启；扫描和配对由您明确发起' if powered else '蓝牙未开启，请点击开启蓝牙'}
    def action(self,payload):
        try:body=BluetoothInput.model_validate(payload)
        except ValueError:raise BluetoothError('蓝牙配置参数无效') from None
        if not self.lock.acquire(blocking=False):raise BluetoothError('蓝牙操作正在进行，请稍候刷新')
        try:
            action,address=body.action,body.address
            if action=='test_output':
                import io,math,struct,wave
                output=io.BytesIO()
                with wave.open(output,'wb') as stream:
                    stream.setparams((1,2,16000,0,'NONE',''));stream.writeframes(b''.join(struct.pack('<h',int(1800*math.sin(2*math.pi*440*i/16000))) for i in range(8000)))
                device=playback_device(os.environ.get('PLAYBACK_DEVICE','default'))
                try:result=subprocess.run(playback_command(device),input=output.getvalue(),stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=5,env=audio_environment(),check=False)
                except (OSError,subprocess.TimeoutExpired):raise BluetoothError('测试音播放未确认，请检查音频设备') from None
                if result.returncode:raise BluetoothError('测试音播放未确认，请检查音频设备')
                return {'ok':True,'message':'半秒测试音播放请求完成，请确认是否实际听到；这不验证麦克风'}
            if action=='system':self.save({'output':'system','microphone':False});return {'ok':True,'message':'已恢复原音频配置，麦克风会自动切换；未修改系统默认设备'}
            if action=='power_on':self.runner(['bluetoothctl','--timeout','3','power','on']);return {'ok':True,'message':'蓝牙开启请求已完成，请刷新设备'}
            if action=='scan':
                self.runner(['bluetoothctl','--timeout','8','scan','on'],timeout=11)
                return {'ok':True,'message':'扫描结束，请选择自己的耳机或音箱'}
            device=self.info(address)
            if action in ('connect','select') and not device['audio']:raise BluetoothError('所选设备未确认支持蓝牙音频，请重新扫描或选择耳机/音箱')
            if action=='pair':
                self.runner(['bluetoothctl','--agent','NoInputNoOutput','--timeout','25','pair',address],timeout=28)
                device=self.info(address)
                if not device['paired']:raise BluetoothError('蓝牙配对未完成，请确认设备处于配对模式')
                self.runner(['bluetoothctl','--timeout','3','trust',address])
            elif action in ('connect','disconnect'):
                self.runner(['bluetoothctl','--timeout','12',action,address],timeout=15)
                if self.info(address)['connected']!=(action=='connect'):raise BluetoothError('蓝牙连接状态未确认，请刷新后重试')
            elif action=='select':
                if not device['connected']:raise BluetoothError('请先连接蓝牙设备，再选择音频用途')
                cards=pulse_list('cards',self.runner);card=next((c for c in cards if matches(c,address)),None)
                if not card:raise BluetoothError('蓝牙音频尚未就绪，请连接后稍候刷新')
                profiles=card.get('profiles',{});prefix='headset-head-unit' if body.profile=='hfp' else 'a2dp-sink'
                candidates=[key for key,value in profiles.items() if key.startswith(prefix) and value.get('available') not in (False,'no') and value.get('sinks',0)>0 and (not body.microphone or value.get('sources',0)>0)]
                if not candidates:raise BluetoothError('该设备不支持所选音频模式；音箱不支持麦克风')
                profile=next((p for p in candidates if 'msbc' in p),candidates[0])
                previous=active_profile(card)
                try:
                    self.runner(['pactl','set-card-profile',card['name'],profile])
                    sink,source=audio_nodes(address,self.runner)
                    deadline=time.monotonic()+3
                    while (not node_ready(sink) or (body.microphone and not node_ready(source))) and time.monotonic()<deadline:
                        time.sleep(.15);sink,source=audio_nodes(address,self.runner)
                    if not node_ready(sink) or (body.microphone and not node_ready(source)):raise BluetoothError('蓝牙音频切换尚未就绪，请稍候再选择；原配置保留')
                    self.save({'output':'bluetooth','address':address,'profile':body.profile,'microphone':body.microphone})
                except (BluetoothError,OSError):
                    if previous and previous!=profile:
                        try:self.runner(['pactl','set-card-profile',card['name'],previous])
                        except BluetoothError:raise BluetoothError('蓝牙模式恢复未确认，请重新选择音频用途；原配置文件保留') from None
                    raise
            return {'ok':True,'message':'蓝牙操作已确认；连接不等于已切换播报，请选择音频用途' if action!='select' else '已保存本项目音频用途，新的播报/收音自动使用；请现场测试'}
        finally:self.lock.release()
