"""Device-scoped reference lifecycle; online recognition sends selected images."""
import json
import os
from pathlib import Path
import re
import time
import uuid
from .visibot import TaskError, encode


class Assets:
    def __init__(self,directory,worker):
        self.directory=Path(directory)/'references'
        self.directory.mkdir(parents=True,exist_ok=True,mode=0o700)
        self.worker=worker
        from .vision_media import PhotoVault
        self.vault=PhotoVault(Path(directory).parent)

    def upload(self,body):
        subject=body.get('subject')
        mode=body.get('match_mode','appearance')
        if subject is not None and (not isinstance(subject,(tuple,list)) or len(subject)!=4):
            raise TaskError('请明确选定参考图主体范围；多主体不能自动猜测',422)
        from .visibot import TaskInput
        ident=uuid.uuid4().hex
        try:
            TaskInput(request_id=ident,description='reference',target_kind='reference',quantity='single',match_mode='appearance',reference_id=ident,subject=subject or [0,0,1,1])
        except ValueError:
            raise TaskError('主体范围无效',422) from None
        data=body.get('data','')
        if not isinstance(data,str) or len(data)>5_400_000:
            raise TaskError('参考图超过4MB',413)
        path=self.directory/(ident+'.jpg')
        try:
            result=self.worker.call({'action':'reference','data':data,'subject':subject,'match_mode':mode,'path':str(path)})
            path.chmod(0o600)
            self.vault.seal(path)
            record={'reference_id':ident,'subject':list(subject or result['subject']),'created_at':time.time(),'draft':True,'retain_until':time.time()+86400,**result}
            metadata=self.directory/(ident+'.json')
            fd=os.open(metadata,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
            with os.fdopen(fd,'w') as stream:
                stream.write(encode(record));stream.flush();os.fsync(stream.fileno())
            return record
        except Exception:
            path.unlink(missing_ok=True)
            raise

    def get(self,ident):
        if not re.fullmatch(r'[a-f0-9]{32}',ident):
            raise TaskError('参考图编号无效',404)
        try:
            record=json.loads((self.directory/(ident+'.json')).read_text())
            path=self.directory/(ident+'.jpg')
            if not path.is_file() or (record.get('draft') and record.get('retain_until',0)<=time.time()): raise FileNotFoundError()
            return record,path
        except (OSError,ValueError):
            raise TaskError('参考图不存在或已删除，请重新上传',404) from None

    def save(self,ident):
        record,path=self.get(ident)
        record.update(draft=False,retain_until=None)
        temp=path.with_suffix('.tmp')
        fd=os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
        with os.fdopen(fd,'w') as stream:stream.write(encode(record));stream.flush();os.fsync(stream.fileno())
        os.replace(temp,path.with_suffix('.json'))
        return record

    def expire_drafts(self):
        for metadata in self.directory.glob('*.json'):
            record=json.loads(metadata.read_text())
            if record.get('draft') and record.get('retain_until',0)<=time.time():
                path=metadata.with_suffix('.jpg')
                if path.is_file():
                    key=__import__('hashlib').sha256(self.vault.read(path)).hexdigest()
                    (self.directory.parent/'thumbnails'/(key+'.jpg')).unlink(missing_ok=True)
                    path.unlink()
                metadata.unlink()

    def list(self):
        records=[]
        for path in sorted(self.directory.glob('*.json'),key=lambda p:p.stat().st_mtime,reverse=True)[:50]:
            try: records.append(self.get(path.stem)[0])
            except TaskError: pass
        return {'references':records,'retention':'参考图保存在本设备直到明确删除；执行识别时发送给主模型，主模型失败时发送给备用模型'}

    def delete(self,ident):
        _,path=self.get(ident)
        key=__import__('hashlib').sha256(self.vault.read(path)).hexdigest()
        (self.directory.parent/'thumbnails'/(key+'.jpg')).unlink(missing_ok=True)
        path.unlink();path.with_suffix('.json').unlink()
        return {'ok':True}
