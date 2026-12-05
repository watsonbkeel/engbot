"""Media inventory in the existing task database, with durable read tombstones.

Legacy objects retain their original deadlines (including no deadline). No camera
or provider work is performed by indexing, listing, expiry or cleanup.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import time
from .visibot import TaskError, encode

NAME=re.compile(r'(?:task|observation|capture)_[a-f0-9]{32}\.jpg')
ACTIVE="('queued','running','paused','stopping','awaiting_confirmation','interrupted')"

class MediaInventory:
    def __init__(self,runtime):
        self.runtime=runtime;self.owner=runtime.owner
        with self.owner.store.connect() as con:
            con.execute('''CREATE TABLE IF NOT EXISTS media (
                photo_id TEXT PRIMARY KEY,name TEXT UNIQUE,collection TEXT,path TEXT,
                source TEXT,task_id TEXT,generation INTEGER,captured REAL,expires REAL,
                deleted INTEGER DEFAULT 0,purged INTEGER DEFAULT 0,cleanup_error TEXT,data TEXT)''')
            con.execute('CREATE INDEX IF NOT EXISTS media_filter ON media(source,task_id,generation,captured)')
            self.sync(con)

    def add(self,con,name,path,source,task_id=None,generation=None,data=None):
        if not NAME.fullmatch(name):raise TaskError('图像编号无效',422)
        data=data or {};created=data.get('captured_at',data.get('saved_at'))
        collection='photos' if source=='manual' else 'assets'
        con.execute('''INSERT INTO media (photo_id,name,collection,path,source,task_id,generation,captured,expires,data) VALUES (?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(name) DO UPDATE SET
                source=CASE WHEN excluded.source='orphan' THEN media.source ELSE excluded.source END,
                task_id=COALESCE(excluded.task_id,media.task_id),
                generation=COALESCE(excluded.generation,media.generation),
                captured=COALESCE(excluded.captured,media.captured),
                expires=COALESCE(excluded.expires,media.expires),
                data=CASE WHEN excluded.data='{}' THEN media.data ELSE excluded.data END''',
            (hashlib.sha256(name.encode()).hexdigest()[:32],name,collection,str(path),source,task_id,generation,created,data.get('retain_until'),encode(data)))
        if data.get('expired'):con.execute('UPDATE media SET deleted=1 WHERE name=?',(name,))

    def sync(self,con):
        # A one-way, non-destructive inventory. Missing historical fields stay unknown.
        for row in con.execute('SELECT p.*,t.generation,t.payload FROM photos p JOIN tasks t ON t.id=p.task_id').fetchall():
            data=json.loads(row['data']);self.add(con,row['name'],self.runtime.directory/row['name'],'task',row['task_id'],data.get('generation'),data)
        for row in con.execute('SELECT * FROM observations').fetchall():
            data=json.loads(row['data']);self.add(con,row['id'],self.runtime.directory/row['id'],'observation',row['task_id'],data.get('generation'),data)
        for path in self.runtime.directory.glob('*.jpg'):
            if NAME.fullmatch(path.name) and not path.is_symlink():self.add(con,path.name,path,'observation' if path.name.startswith('observation_') else 'orphan')
        directory=Path(os.environ.get('VISION_IMAGE_DIR','/home/chs/vision_images'))
        if directory.is_dir():
            for path in directory.glob('capture_*.jpg'):
                if NAME.fullmatch(path.name) and not path.is_symlink():self.add(con,path.name,path,'manual')

    def path(self,name):
        with self.owner.lock,self.owner.store.connect() as con:
            row=con.execute('SELECT * FROM media WHERE name=?',(name,)).fetchone()
            if not row or row['deleted'] or (row['expires'] is not None and row['expires']<=time.time()):raise TaskError('图像已到期或已删除',404)
            path=Path(row['path'])
            if path.is_symlink() or not path.is_file():raise TaskError('图像不存在',404)
            return path

    def gallery(self,offset=0,task_id=None,generation=None,source='all'):
        if source not in ('all','manual','task') or not 0<=offset<=100000 or (generation is not None and generation<1):raise TaskError('相册筛选无效',422)
        clauses=["source IN ('manual','task')","deleted=0","(expires IS NULL OR expires>?)"];args=[time.time()]
        if source!='all':clauses.append('source=?');args.append(source)
        if task_id:clauses.append('task_id=?');args.append(task_id)
        if generation is not None:clauses.append('generation=?');args.append(generation)
        with self.owner.lock,self.owner.store.connect() as con:
            rows=con.execute('SELECT * FROM media WHERE '+' AND '.join(clauses)+' ORDER BY captured DESC,rowid DESC LIMIT 21 OFFSET ?',(*args,offset)).fetchall()
            photos=[]
            for row in rows[:20]:
                task=con.execute('SELECT payload FROM tasks WHERE id=?',(row['task_id'],)).fetchone()
                photos.append({**json.loads(row['data']),'photo_id':row['photo_id'],'name':row['name'],'collection':row['collection'],'source':row['source'],'task_id':row['task_id'],'generation':row['generation'],'captured_at':row['captured'],'retain_until':row['expires'],'description':json.loads(task[0])['description'] if task else '手动拍摄'})
        return {'photos':photos,'next_offset':offset+20 if len(rows)>20 else None}

    def groups(self,offset=0):
        if not 0<=offset<=100000:raise TaskError('分页无效',422)
        with self.owner.lock,self.owner.store.connect() as con:
            rows=con.execute("SELECT task_id,generation,source,COUNT(*) AS count,MAX(captured) AS latest FROM media WHERE source IN ('manual','task') AND deleted=0 AND (expires IS NULL OR expires>?) GROUP BY task_id,generation,source ORDER BY latest DESC LIMIT 21 OFFSET ?",(time.time(),offset)).fetchall()
            groups=[]
            for row in rows[:20]:
                item=dict(row);task=con.execute('SELECT payload FROM tasks WHERE id=?',(row['task_id'],)).fetchone()
                item['description']=json.loads(task[0])['description'] if task else '手动拍摄';groups.append(item)
        return {'groups':groups,'next_offset':offset+20 if len(rows)>20 else None}

    def delete(self,photo_id):
        if not re.fullmatch(r'[a-f0-9]{32}',photo_id):raise TaskError('照片编号无效',422)
        with self.owner.lock,self.owner.store.connect() as con:
            row=con.execute("SELECT * FROM media WHERE photo_id=? AND source!='observation'",(photo_id,)).fetchone()
            if row:con.execute('UPDATE media SET deleted=1 WHERE photo_id=?',(photo_id,))
        self.cleanup()
        with self.owner.store.connect() as con:
            pending=con.execute('SELECT 1 FROM media WHERE photo_id=? AND purged=0',(photo_id,)).fetchone()
        return {'ok':True,'cleanup_pending':bool(pending)}

    def delete_all(self,body):
        if body.get('confirmed') is not True or not re.fullmatch(r'[A-Za-z0-9_-]{8,80}',body.get('request_id','')):raise TaskError('请明确确认删除范围',422)
        with self.owner.lock,self.owner.store.connect() as con:
            old=self.owner.store.replay(con,body['request_id'],'delete-all-photos',body)
            if old is not None:return old
            if self.owner._active(con) or self.owner.inflight or self.owner.manual_inflight:raise TaskError('请先停止任务并等待当前动作结束')
            self.sync(con)
            ids=[r[0] for r in con.execute('SELECT photo_id FROM media WHERE deleted=0')]
            con.executemany('UPDATE media SET deleted=1 WHERE photo_id=?',[(i,) for i in ids])
            result={'ok':True,'deleted':len(ids),'cutoff':time.time(),'cleanup_pending':True,'scope':'设备全部照片与观察图；不含参考图'}
            self.owner.store.finish(con,body['request_id'],result)
        self.cleanup()
        with self.owner.lock,self.owner.store.connect() as con:
            result['cleanup_pending']=any(con.execute('SELECT 1 FROM media WHERE photo_id=? AND purged=0',(i,)).fetchone() for i in ids)
            self.owner.store.finish(con,body['request_id'],result)
        return result

    def cleanup_status(self):
        with self.owner.store.read() as con:
            row=con.execute('SELECT COUNT(*),SUM(CASE WHEN cleanup_error IS NOT NULL THEN 1 ELSE 0 END) FROM media WHERE deleted=1 AND purged=0').fetchone()
            return {'pending':row[0],'failed_retries':row[1] or 0,'interval_seconds':60}

    def cleanup(self):
        # Commit inaccessibility before filesystem changes; retry failed purges.
        with self.owner.lock,self.owner.store.connect() as con:
            self.sync(con)
            for item in con.execute('SELECT name,task_id,data FROM media WHERE deleted=0 AND expires IS NOT NULL AND expires<=?',(time.time(),)).fetchall():
                data=json.loads(item['data']);data['expired']=True
                con.execute('UPDATE photos SET data=? WHERE task_id=? AND name=?',(encode(data),item['task_id'],item['name']))
            con.execute('UPDATE media SET deleted=1 WHERE expires IS NOT NULL AND expires<=?',(time.time(),))
            rows=con.execute('SELECT * FROM media WHERE deleted=1 AND purged=0').fetchall()
        for row in rows:
            try:
                path=Path(row['path'])
                if path.is_file():
                    key=hashlib.sha256(self.runtime.vault.read(path)).hexdigest()
                    (self.runtime.directory/'thumbnails'/(key+'.jpg')).unlink(missing_ok=True)
                    path.unlink()
                with self.owner.store.connect() as con:con.execute('UPDATE media SET purged=1,cleanup_error=NULL WHERE photo_id=?',(row['photo_id'],))
            except Exception:
                with self.owner.store.connect() as con:con.execute('UPDATE media SET cleanup_error=? WHERE photo_id=?',('文件清理失败，等待重试',row['photo_id']))
        with self.owner.store.connect() as con:
            return {'cleanup_pending':con.execute('SELECT COUNT(*) FROM media WHERE deleted=1 AND purged=0').fetchone()[0]}
