"""Five-minute, exact-object media links. Never encode parent credentials."""
import base64
import hashlib
import hmac
import json
import re
import secrets
import time


class MediaSigner:
    def __init__(self,key=None,clock=time.time):self.key=key or secrets.token_bytes(32);self.clock=clock

    def issue(self,device_id,student_id,collection,name,thumbnail=False,auth_ref=None):
        valid=(collection in ('assets','photos') and bool(re.fullmatch(r'[A-Za-z0-9_-]+\.jpg',name))) or (collection=='references' and bool(re.fullmatch(r'[a-f0-9]{32}',name)))
        if not valid:raise ValueError('媒体范围无效')
        payload=json.dumps(dict(device_id=device_id,student_id=student_id,collection=collection,name=name,thumbnail=bool(thumbnail),auth_ref=auth_ref,expires=int(self.clock())+300),sort_keys=True,separators=(',',':')).encode()
        data=base64.urlsafe_b64encode(payload).rstrip(b'=')
        signature=base64.urlsafe_b64encode(hmac.digest(self.key,data,'sha256')).rstrip(b'=')
        return (data+b'.'+signature).decode()

    def verify(self,token):
        try:
            if not isinstance(token,str) or len(token)>1024:raise ValueError()
            data,signature=token.encode().split(b'.')
            expected=base64.urlsafe_b64encode(hmac.digest(self.key,data,'sha256')).rstrip(b'=')
            if not hmac.compare_digest(signature,expected):raise ValueError()
            value=json.loads(base64.urlsafe_b64decode(data+b'='*(-len(data)%4)))
            if not self.clock()<value['expires']<=self.clock()+300:raise ValueError()
            return value
        except (ValueError,KeyError,TypeError):raise ValueError('媒体链接无效或已过期，请刷新') from None
