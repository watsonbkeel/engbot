"""Device-local encryption for new Visibot media; legacy files stay intact."""
import os
from pathlib import Path
import secrets
import uuid
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC=b'VBE1'


class PhotoVault:
    def __init__(self,directory):
        self.key_path=Path(directory)/'vision-media.key'
        self.key_path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)

    def key(self):
        if not self.key_path.exists():
            temp=self.key_path.with_name(self.key_path.name+'.'+uuid.uuid4().hex+'.tmp')
            try:
                fd=os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
                with os.fdopen(fd,'wb') as stream:stream.write(secrets.token_bytes(32));stream.flush();os.fsync(stream.fileno())
                try:os.link(temp,self.key_path)
                except FileExistsError:pass
            finally:temp.unlink(missing_ok=True)
        if self.key_path.is_symlink() or self.key_path.stat().st_mode&0o077:raise ValueError('媒体密钥权限无效')
        key=self.key_path.read_bytes()
        if len(key)!=32:raise ValueError('媒体密钥无效')
        return key

    def seal(self,path):
        path=Path(path);data=path.read_bytes()
        if data.startswith(MAGIC):return
        nonce=secrets.token_bytes(12)
        encrypted=MAGIC+nonce+AESGCM(self.key()).encrypt(nonce,data,MAGIC)
        temp=path.with_name(path.name+'.'+uuid.uuid4().hex+'.tmp')
        try:
            fd=os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
            with os.fdopen(fd,'wb') as stream:stream.write(encrypted);stream.flush();os.fsync(stream.fileno())
            os.replace(temp,path)
        finally:temp.unlink(missing_ok=True)

    def read(self,path):
        data=Path(path).read_bytes()
        if not data.startswith(MAGIC):return data
        if not self.key_path.is_file():raise ValueError('媒体密钥缺失，已阻止读取；请恢复原密钥')
        return AESGCM(self.key()).decrypt(data[4:16],data[16:],MAGIC)
