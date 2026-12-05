"""Optional real WeChat login; no fake sessions when account config is absent."""
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import secrets
import sqlite3
import time
import httpx


class MiniSessions:
    def __init__(self,directory,authenticate,grant,transport=None,credential_valid=None):
        self.directory=Path(directory);self.authenticate_parent=authenticate;self.grant=grant;self.transport=transport
        self.credential_valid=credential_valid or getattr(getattr(authenticate,'__self__',None),'authenticate_digest',None)
        self.path=self.directory/'visibot-mp.sqlite3'

    @contextmanager
    def connect(self):
        self.directory.mkdir(parents=True,exist_ok=True,mode=0o700)
        if self.path.is_symlink():raise ValueError('小程序会话库不能是链接')
        # Create with restrictive permissions before sqlite opens it.
        fd=os.open(self.path,os.O_WRONLY|os.O_CREAT,0o600);os.close(fd)
        self.path.chmod(0o600)
        con=sqlite3.connect(self.path,timeout=5)
        try:
            con.execute('BEGIN IMMEDIATE')
            con.execute('CREATE TABLE IF NOT EXISTS bindings (openid_hash TEXT PRIMARY KEY,student TEXT,device TEXT)')
            if 'openid_cipher' not in [row[1] for row in con.execute('PRAGMA table_info(bindings)')]:con.execute('ALTER TABLE bindings ADD COLUMN openid_cipher BLOB')
            if 'credential_hash' not in [row[1] for row in con.execute('PRAGMA table_info(bindings)')]:con.execute('ALTER TABLE bindings ADD COLUMN credential_hash TEXT')
            con.execute('CREATE TABLE IF NOT EXISTS subscriptions (openid_hash TEXT,student TEXT,device TEXT,task_id TEXT,state TEXT,created REAL,PRIMARY KEY(openid_hash,task_id))')
            con.execute('CREATE TABLE IF NOT EXISTS sessions (token_hash TEXT PRIMARY KEY,openid_hash TEXT,student TEXT,device TEXT,expires REAL)')
            con.execute('CREATE TABLE IF NOT EXISTS tickets (hash TEXT PRIMARY KEY,identity TEXT,cipher BLOB,expires REAL)')
            con.execute('CREATE TABLE IF NOT EXISTS binding_codes (hash TEXT PRIMARY KEY,student TEXT,device TEXT,expires REAL,created REAL,used INTEGER DEFAULT 0)')
            if 'credential_hash' not in [row[1] for row in con.execute('PRAGMA table_info(binding_codes)')]:con.execute('ALTER TABLE binding_codes ADD COLUMN credential_hash TEXT')
            con.execute('CREATE TABLE IF NOT EXISTS binding_attempts (identity TEXT,device TEXT,ip TEXT,created REAL)')
            yield con
            con.commit()
        except BaseException:
            con.rollback();raise
        finally:con.close()

    @staticmethod
    def digest(value):return hashlib.sha256(value.encode()).hexdigest()

    def binding_valid(self,binding):
        # The existing parent credential record is the revocation anchor.
        # A migrated binding without an anchor requires one explicit rebind.
        if not binding or len(binding)<3 or not binding[2] or not callable(self.credential_valid):return False
        try:
            who=self.credential_valid(binding[2])
            if not who or who.get('role')!='parent' or who.get('student_id')!=binding[0]:return False
            self.grant(binding[1],who)
        except Exception:return False
        return True

    def session_valid(self,digest):
        with self.connect() as con:
            row=con.execute('SELECT student,device,openid_hash FROM sessions WHERE token_hash=? AND expires>?',(digest,time.time())).fetchone()
            binding=con.execute('SELECT student,device,credential_hash FROM bindings WHERE openid_hash=?',(row[2],)).fetchone() if row else None
        if not row or not self.binding_valid(binding) or tuple(row[:2])!=tuple(binding[:2]):return None
        who={'student_id':row[0],'role':'parent','vision_device':row[1],'vision_session':True,'vision_session_id':digest}
        try:self.grant(row[1],who)
        except Exception:return None
        return who

    def authenticate(self,token):
        if not isinstance(token,str) or not token.startswith('vmp_') or not self.path.is_file():return None
        return self.session_valid(self.digest(token))

    def issue_code(self,device,who,credential=None):
        if who.get('vision_session') or who.get('role')!='parent':raise ValueError('仅原设备家长凭证可签发绑定码')
        self.grant(device,who)
        if not isinstance(credential,str) or not self.binding_valid((who['student_id'],device,self.digest(credential))):
            raise ValueError('签发绑定码需要当前有效的原家长凭证')
        now=time.time();code=secrets.token_urlsafe(24)
        with self.connect() as con:
            count=con.execute('SELECT COUNT(*) FROM binding_codes WHERE student=? AND device=? AND created>?',(who['student_id'],device,now-600)).fetchone()[0]
            active=con.execute('SELECT COUNT(*) FROM binding_codes WHERE device=? AND used=0 AND expires>?',(device,now)).fetchone()[0]
            if count>=5 or active>=5:raise ValueError('绑定码签发频繁，请稍后重试')
            con.execute('INSERT INTO binding_codes (hash,student,device,expires,created,used,credential_hash) VALUES (?,?,?,?,?,0,?)',
                        (self.digest(code),who['student_id'],device,now+600,now,self.digest(credential)))
        return {'device_id':device,'binding_code':code,'expires_at':now+600}

    def _session(self,con,identity,binding):
        if not self.binding_valid(binding):raise ValueError('设备绑定授权已失效，请重新验证连接密码')
        token='vmp_'+secrets.token_urlsafe(32);expires=time.time()+86400
        con.execute('DELETE FROM sessions WHERE expires<=?',(time.time(),))
        con.execute('INSERT INTO sessions VALUES (?,?,?,?,?)',(self.digest(token),identity,*binding[:2],expires))
        return {'binding_required':False,'token':token,'student_id':binding[0],'device_id':binding[1],'expires_at':expires}

    def exchange(self,body,ip='unknown'):
        ticket=body.get('login_ticket','');code=body.get('binding_code','');device=body.get('device_id','')
        if not all(isinstance(v,str) and len(v)<=256 for v in (ticket,code,device)):raise ValueError('绑定资料无效')
        now=time.time();failure=None;result=None
        with self.connect() as con:
            row=con.execute('SELECT identity,cipher FROM tickets WHERE hash=? AND expires>?',(self.digest(ticket),now)).fetchone()
            if not row:raise ValueError('登录凭据过期，请重新微信登录')
            identity,cipher=row
            con.execute('DELETE FROM binding_attempts WHERE created<?',(now-600,))
            identity_count=con.execute('SELECT COUNT(*) FROM binding_attempts WHERE identity=?',(identity,)).fetchone()[0]
            device_count=con.execute('SELECT COUNT(*) FROM binding_attempts WHERE device=?',(device,)).fetchone()[0]
            ip_count=con.execute('SELECT COUNT(*) FROM binding_attempts WHERE ip=?',(ip,)).fetchone()[0]
            if identity_count>=5 or device_count>=20 or ip_count>=30:raise ValueError('绑定尝试频繁，请10分钟后重试')
            issued=con.execute('SELECT student,device,credential_hash FROM binding_codes WHERE hash=? AND device=? AND used=0 AND expires>?',(self.digest(code),device,now)).fetchone()
            if not self.binding_valid(issued):
                con.execute('INSERT INTO binding_attempts VALUES (?,?,?,?)',(identity,device,ip,now));failure='绑定码无效或已失效，请重新获取'
            else:
                self.grant(device,{'student_id':issued[0]})
                # One transaction consumes code/ticket, replaces binding and revokes old sessions.
                con.execute('DELETE FROM sessions WHERE openid_hash=?',(identity,))
                con.execute('INSERT OR REPLACE INTO bindings (openid_hash,student,device,openid_cipher,credential_hash) VALUES (?,?,?,?,?)',
                            (identity,*issued[:2],cipher,issued[2]))
                con.execute('UPDATE binding_codes SET used=1 WHERE hash=?',(self.digest(code),))
                con.execute('DELETE FROM tickets WHERE identity=?',(identity,))
                result=self._session(con,identity,issued)
        if failure:raise ValueError(failure)
        return result

    async def login(self,body,ip='unknown'):
        if body.get('login_ticket'):return self.exchange(body,ip)
        appid=os.environ.get('VISIBOT_WECHAT_APP_ID','');secret=os.environ.get('VISIBOT_WECHAT_APP_SECRET','')
        if not appid or not secret:raise ValueError('微信登录尚未配置，请联系管理员')
        code=body.get('code')
        if not isinstance(code,str) or not 8<=len(code)<=256:raise ValueError('微信登录码无效，请重新登录')
        async with httpx.AsyncClient(timeout=10,trust_env=False,follow_redirects=False,transport=self.transport) as client:
            response=await client.get('https://api.weixin.qq.com/sns/jscode2session',params={'appid':appid,'secret':secret,'js_code':code,'grant_type':'authorization_code'})
            response.raise_for_status();result=response.json()
        if not isinstance(result,dict) or result.get('errcode') not in (None,0):raise ValueError('微信登录未成功，请重新登录')
        openid=result.get('openid')
        if not isinstance(openid,str) or not openid:raise ValueError('微信登录未成功，请重新登录')
        identity=self.digest(appid+':'+openid)
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from pi.vision_media import PhotoVault
        nonce=secrets.token_bytes(12);cipher=nonce+AESGCM(PhotoVault(self.directory).key()).encrypt(nonce,openid.encode(),b'visibot-openid')
        with self.connect() as con:
            binding=con.execute('SELECT student,device,credential_hash FROM bindings WHERE openid_hash=?',(identity,)).fetchone()
            credential=body.get('parent_credential')
            if credential:
                if not isinstance(credential,str) or len(credential)>256:raise ValueError('绑定需要本人的有效家长凭证')
                who=self.authenticate_parent(credential)
                if (not who or who['role']!='parent' or
                        ('student_id' in body and who['student_id']!=body['student_id'])):raise ValueError('绑定需要本人的有效家长凭证')
                device=body.get('device_id')
                if not isinstance(device,str) or not 1<=len(device)<=64:raise ValueError('设备编号无效')
                self.grant(device,who);binding=(who['student_id'],device,self.digest(credential))
                if not self.binding_valid(binding):raise ValueError('绑定凭证核验尚未配置或已失效')
                con.execute('DELETE FROM sessions WHERE openid_hash=?',(identity,))
                con.execute('DELETE FROM tickets WHERE identity=?',(identity,))
                con.execute('INSERT OR REPLACE INTO bindings (openid_hash,student,device,openid_cipher,credential_hash) VALUES (?,?,?,?,?)',
                            (identity,*binding[:2],cipher,binding[2]))
            if self.binding_valid(binding):return self._session(con,identity,binding)
            if binding:
                con.execute('DELETE FROM sessions WHERE openid_hash=?',(identity,))
                con.execute('DELETE FROM bindings WHERE openid_hash=?',(identity,))
                con.execute('DELETE FROM subscriptions WHERE openid_hash=?',(identity,))
            ticket='vlt_'+secrets.token_urlsafe(32)
            con.execute('DELETE FROM tickets WHERE expires<=? OR identity=?',(time.time(),identity))
            con.execute('INSERT INTO tickets VALUES (?,?,?,?)',(self.digest(ticket),identity,cipher,time.time()+300))
            return {'binding_required':True,'login_ticket':ticket,'expires_in':300}

    def revoke(self,token,unbind=False):
        if not self.path.is_file():return
        with self.connect() as con:
            digest=hashlib.sha256(token.encode()).hexdigest()
            row=con.execute('SELECT openid_hash FROM sessions WHERE token_hash=?',(digest,)).fetchone()
            if row:
                con.execute('DELETE FROM sessions WHERE openid_hash=?',(row[0],))
                if unbind:
                    con.execute('DELETE FROM tickets WHERE identity=?',(row[0],))
                    con.execute('DELETE FROM bindings WHERE openid_hash=?',(row[0],))
                    con.execute('DELETE FROM subscriptions WHERE openid_hash=?',(row[0],))

    def notification_config(self):
        import json,re
        template=os.environ.get('VISIBOT_WECHAT_TEMPLATE_ID','')
        try:fields=json.loads(os.environ.get('VISIBOT_WECHAT_TEMPLATE_FIELDS','{}'))
        except ValueError:fields={}
        enabled=bool(template and fields and all(re.fullmatch(r'(?:thing|phrase|number|time)[0-9]+',k) and v in ('status','photos','time') for k,v in fields.items())
            and os.environ.get('VISIBOT_WECHAT_APP_ID') and os.environ.get('VISIBOT_WECHAT_APP_SECRET'))
        return {'enabled':enabled,'template_id':template if enabled else '', 'fields':fields if enabled else {}}

    def subscribe(self,token,task_id):
        if not self.notification_config()['enabled']:raise ValueError('订阅通知尚未配置')
        if not __import__('re').fullmatch(r'[a-f0-9]{32}',task_id):raise ValueError('任务编号无效')
        with self.connect() as con:
            row=con.execute('SELECT openid_hash,student,device FROM sessions WHERE token_hash=? AND expires>?',(hashlib.sha256(token.encode()).hexdigest(),time.time())).fetchone()
            if not row:raise ValueError('微信会话已过期')
            binding=con.execute('SELECT student,device,credential_hash FROM bindings WHERE openid_hash=?',(row[0],)).fetchone()
            if not self.binding_valid(binding) or tuple(row[1:])!=tuple(binding[:2]):raise ValueError('微信设备授权已失效')
            con.execute('INSERT OR IGNORE INTO subscriptions VALUES (?,?,?,?,?,?)',(row[0],row[1],row[2],task_id,'pending',time.time()))
        return {'ok':True,'task_id':task_id}

    def pending_notifications(self):
        if not self.path.is_file():return []
        with self.connect() as con:
            return con.execute("SELECT s.openid_hash,s.student,s.device,s.task_id,b.openid_cipher FROM subscriptions s JOIN bindings b ON b.openid_hash=s.openid_hash WHERE s.state='pending' AND s.created>? LIMIT 30",(time.time()-86400,)).fetchall()

    async def notify(self,item,task):
        import json,datetime
        config=self.notification_config()
        if not config['enabled'] or not item[4]:return
        with self.connect() as con:
            binding=con.execute('SELECT student,device,credential_hash FROM bindings WHERE openid_hash=?',(item[0],)).fetchone()
            if not self.binding_valid(binding) or tuple(item[1:3])!=tuple(binding[:2]):return
            changed=con.execute("UPDATE subscriptions SET state='sending' WHERE openid_hash=? AND task_id=? AND state='pending'",(item[0],item[3])).rowcount
        if not changed:return
        try:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
            from pi.vision_media import PhotoVault
            cipher=bytes(item[4]);openid=AESGCM(PhotoVault(self.directory).key()).decrypt(cipher[:12],cipher[12:],b'visibot-openid').decode()
            async with httpx.AsyncClient(timeout=10,trust_env=False,follow_redirects=False,transport=self.transport) as client:
                if not getattr(self,'access_token',None) or self.access_until<time.monotonic():
                    response=await client.get('https://api.weixin.qq.com/cgi-bin/token',params={'grant_type':'client_credential','appid':os.environ['VISIBOT_WECHAT_APP_ID'],'secret':os.environ['VISIBOT_WECHAT_APP_SECRET']})
                    response.raise_for_status();value=response.json()
                    self.access_token=value['access_token'];self.access_until=time.monotonic()+max(30,int(value['expires_in'])-120)
                values={'status':'完成' if task['state']=='completed' else '未完成','photos':str(sum(p.get('data',{}).get('verified',False) for p in task.get('photos',[]))),'time':datetime.datetime.now().strftime('%Y-%m-%d %H:%M')}
                data={field:{'value':values[source]} for field,source in config['fields'].items()}
                response=await client.post('https://api.weixin.qq.com/cgi-bin/message/subscribe/send',params={'access_token':self.access_token},json={'touser':openid,'template_id':config['template_id'],'page':'pages/framing/index','data':data})
                response.raise_for_status()
                if response.json().get('errcode')!=0:raise ValueError('微信未确认通知')
            state='sent'
        except Exception:state='failed_unconfirmed'
        with self.connect() as con:con.execute('UPDATE subscriptions SET state=? WHERE openid_hash=? AND task_id=?',(state,item[0],item[3]))

