#!/usr/bin/env python3
"""Apply a hash-checked Visibot bundle, with private backups and data-safe rollback.

Run as root on the verified Pi or token host. Never opens a camera or UART.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import time

ROOT=Path('/opt/english-class')
PI_FILES=['pi/visibot.py','pi/vision_geometry.py','pi/vision_cv.py','pi/vision_worker.py','pi/vision_runtime.py',
          'pi/vision_assets.py','pi/vision_client.py','pi/vision.py','pi/vision_lights.py','pi/vision_api.py','pi/english_voice.py','web/vision-control/index.html']
PUBLIC_FILES=['english_class/public_api.py','english_class/vision_relay.py',
              'pi/visibot.py','pi/vision_geometry.py','pi/vision_runtime.py','pi/vision_assets.py','web/vision-control/index.html']


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def run(args,**kwargs):
    return subprocess.run(args,check=True,**kwargs)


def read_env(path):
    # Match this project's literal environment loader, never execute shell text.
    result={}
    for line in path.read_text().splitlines():
        if not line.strip() or line.lstrip().startswith('#') or '=' not in line:continue
        k,v=line.split('=',1);result[k.strip()]=v.strip().strip('"').strip("'")
    return result


def update_env(path,values):
    original=path.stat()
    lines=path.read_text().splitlines()
    result=[]
    for line in lines:
        key=line.split('=',1)[0].strip() if '=' in line and not line.lstrip().startswith('#') else None
        if key not in values:result.append(line)
    result+=['# Visibot: dedicated device owner and explicit parent grant']
    for key,value in values.items():
        if '\n' in value or '\r' in value or '"' in value:raise ValueError('环境配置含不支持的字符')
        result.append(key+'="'+value+'"')
    atomic(path,('\n'.join(result)+'\n').encode(),0o600)
    os.chown(path,original.st_uid,original.st_gid)


def atomic(path,data,mode=0o644):
    path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_name(path.name+'.visibot-new')
    fd=os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_EXCL,mode)
    try:
        with os.fdopen(fd,'wb') as f:f.write(data);f.flush();os.fsync(f.fileno())
        os.replace(temp,path)
    finally:temp.unlink(missing_ok=True)


def rollback(backup):
    record=json.loads((backup/'manifest.json').read_text())
    # Keep all new task databases, images and any newer on-site home/calibration.
    for entry in reversed(record['files']):
        path=Path(entry['path'])
        if entry.get('protected'):continue
        if entry['existed']:
            atomic(path,(backup/entry['backup']).read_bytes(),entry['mode'])
            os.chown(path,entry['uid'],entry['gid'])
        else:path.unlink(missing_ok=True)
    if record['role']=='public':run(['nginx','-t']);run(['systemctl','reload','nginx'])
    for service in record['services']:
        if record['active'][service]:run(['systemctl','restart',service])
    print(json.dumps({'rollback':True,'backup':str(backup),'retained':'task data, photos, classroom DB, home and calibration'},ensure_ascii=False))


def install(args):
    stage=args.stage.resolve()
    role=args.role
    expected=PI_FILES if role=='pi' else PUBLIC_FILES
    manifest=json.loads((stage/'SHA256.json').read_text())
    if set(manifest)!=set(PI_FILES+PUBLIC_FILES):raise ValueError('部署文件集合不符')
    for relative in expected:
        source=stage/relative
        if source.is_symlink() or digest(source)!=manifest[relative]:raise ValueError('部署文件摘要不符：'+relative)
        if relative.endswith('.py'):compile(source.read_text(),relative,'exec')
    # Verify actual host identity, not an SSH alias or machine name alone.
    machine=Path('/etc/machine-id').read_text().strip()
    expected_machine='62e548f46c7c481d8ca444f97e8e8da2' if role=='pi' else 'a-token-machine-id-must-be-supplied'
    if role=='public':expected_machine=args.machine_id
    if not expected_machine or machine!=expected_machine:raise ValueError('设备身份不符，拒绝安装')
    services=['english-vision-web','english-edge'] if role=='pi' else ['english-public','english-brain@s001']
    backup=args.backup
    backup.mkdir(parents=True,exist_ok=False,mode=0o700)
    backup.chmod(0o700)
    record={'role':role,'machine_id':machine,'created_at':time.time(),'files':[], 'services':services,
            'active':{s:subprocess.run(['systemctl','is-active','--quiet',s]).returncode==0 for s in services}}
    seen=set()
    def save(path,protected=False):
        path=Path(path)
        if str(path) in seen:return
        seen.add(str(path))
        entry={'path':str(path),'existed':path.exists(),'protected':protected}
        if path.exists():
            s=path.stat();entry.update(mode=stat.S_IMODE(s.st_mode),uid=s.st_uid,gid=s.st_gid,sha256=digest(path),backup='files/'+str(len(record['files'])))
            dest=backup/entry['backup'];dest.parent.mkdir(exist_ok=True,mode=0o700);shutil.copy2(path,dest)
            if digest(dest)!=entry['sha256']:raise ValueError('备份摘要不符')
        record['files'].append(entry)
        atomic(backup/'manifest.json',json.dumps(record,ensure_ascii=False,indent=2).encode(),0o600)
    for relative in expected:save(ROOT/relative)
    env_path=ROOT/'.env' if role=='pi' else Path('/etc/english-class/public.env')
    save(env_path)
    models=[]
    if role=='pi':
        home=Path('/var/lib/english-class-edge/vision-home.json');save(home,True)
        if not home.is_file():raise ValueError('原默认中位缺失，拒绝部署')
        home_digest=digest(home)
        env=read_env(env_path)
        if env.get('VISION_WEB_HOST')!='100.73.202.93' or env.get('BRAIN_URL')!='https://english.bkeel.com/students/s001':raise ValueError('Pi现有调用链已变化')
        for name in ('deploy.prototxt','mobilenet_iter_73000.caffemodel','haarcascade_frontalface_default.xml'):
            source=Path('/home/chs/ugv_rpi/models')/name
            if not source.is_file():raise ValueError('缺少已核验本地模型：'+name)
            dest=ROOT/'models/vision'/name;save(dest);models.append((source,dest))
    else:
        import pwd
        account=pwd.getpwnam('english-public')
        grants=Path('/etc/english-class/vision-devices.json');save(grants)
        student_env=Path('/etc/english-class/students/s001.env');save(student_env)
        nginx=Path('/etc/nginx/sites-enabled/english-bkeel-https').resolve(strict=True);save(nginx)
        # Read the existing Pi token in-memory over the user's verified ssh pi.
        # Neither stdout of this installer nor the delivery bundle contains it.
        code="from pathlib import Path\nfor line in Path('/opt/english-class/.env').read_text().splitlines():\n if line.startswith('VISION_WEB_TOKEN='): print(line.split('=',1)[1].strip().strip(chr(34)).strip(chr(39)))"
        found=run(['ssh','-o','BatchMode=yes','pi','python3','-c',__import__('shlex').quote(code)],capture_output=True,text=True).stdout.strip()
        if len(found)<16 or '\n' in found:raise ValueError('无法读取现有设备凭证')
    try:
        for relative in expected:atomic(ROOT/relative,(stage/relative).read_bytes())
        if role=='pi':
            for source,dest in models:
                atomic(dest,source.read_bytes())
                if digest(source)!=digest(dest):raise ValueError('模型复制摘要不符')
            worker_python=ROOT/'.vision-venv/bin/python'
            if not worker_python.is_file():raise ValueError('请先安装独立的OpenCV4视觉环境，见部署说明')
            update_env(env_path,{'VISION_UNIFIED_CONTROL':'1','VISION_DEVICE_ID':'camera','VISION_OWNER_URL':'http://100.73.202.93:8765','VISION_PYTHON':str(worker_python)})
            run(['runuser','-u','chs','--','test','-r',str(env_path)])
            if digest(home)!=home_digest:raise ValueError('默认中位发生变化')
            # Only capabilities/imports: explicitly does not open the camera.
            run([str(worker_python),'-c','import cv2,numpy,PIL,picamera2; from pi.vision_cv import Perception; assert callable(getattr(cv2.dnn,"readNetFromCaffe",None)); print(Perception().capabilities())'],cwd=ROOT)
        else:
            update_env(env_path,{'VISION_DEVICES_FILE':str(grants),'VISION_RELAY_CAMERA_TOKEN':found})
            # The existing brain used the public domain for /internal/ calls.
            # Keep those authenticated calls on this same server's loopback
            # before closing /internal/ in Nginx. Credentials are unchanged.
            update_env(student_env,{'PUBLIC_URL':'http://127.0.0.1:9100'})
            existing=json.loads(grants.read_text()) if grants.exists() else {}
            device={'base_url':'http://100.73.202.93:8765','token_env':'VISION_RELAY_CAMERA_TOKEN','students':['s001']}
            if 'camera' in existing and existing['camera']!=device:raise ValueError('设备授权已存在且不同，拒绝覆盖')
            existing['camera']=device
            atomic(grants,json.dumps(existing,ensure_ascii=False,indent=2).encode(),0o600)
            os.chown(grants,account.pw_uid,account.pw_gid)
            text=nginx.read_text()
            if 'location ^~ /internal/' not in text:
                marker='    # Public API'
                if marker not in text:raise ValueError('Nginx结构变化，拒绝自动修改')
                text=text.replace(marker,'    location ^~ /internal/ { return 404; }\n\n'+marker,1)
                atomic(nginx,text.encode())
            run(['nginx','-t'])
        run([str(ROOT/'.venv/bin/python'),'-c','import pi.visibot,pi.vision_runtime; import english_class.vision_relay' if role=='public' else 'import pi.vision_api,pi.vision_client'],cwd=ROOT)
        for relative in expected:
            if digest(ROOT/relative)!=manifest[relative]:raise ValueError('部署后摘要不符')
        for service in services:run(['systemctl','restart',service])
        for service in services:run(['systemctl','is-active','--quiet',service])
        if role=='public':run(['systemctl','reload','nginx'])
    except Exception:
        rollback(backup)
        raise
    print(json.dumps({'installed':role,'backup':str(backup),'files':len(expected),'hardware_actions':0,'camera_opened':False},ensure_ascii=False))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--role',choices=['pi','public']);p.add_argument('--stage',type=Path);p.add_argument('--backup',type=Path,required=True)
    p.add_argument('--machine-id');p.add_argument('--rollback',action='store_true')
    args=p.parse_args()
    if os.geteuid()!=0:p.error('须以root执行，备份含原有私密配置')
    if args.rollback:rollback(args.backup)
    elif args.role and args.stage:install(args)
    else:p.error('安装须指定role及stage')


if __name__=='__main__':main()
