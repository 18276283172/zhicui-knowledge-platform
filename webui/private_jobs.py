"""Bounded, actor-scoped asynchronous records for workspace features."""
import copy
import json
import re
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone


def now():
    return datetime.now(timezone.utc).isoformat()


def identity(value):
    if not isinstance(value,str) or not re.fullmatch('[a-f0-9]{32}',value):
        raise ValueError('用户或记录编号无效。')
    return value


def version(record,value):
    if type(value) is not int or value!=record['version']:
        raise RuntimeError('记录已更新，请刷新后操作。')


class PrivateJobs:
    def __init__(self,root):
        self.root=root
        self.lock=threading.RLock()
        self.active=set()
        self.initialized=False

    @contextmanager
    def db(self):
        path=self.root/'records.sqlite3'
        if any(p.is_symlink() for p in (path,self.root,*self.root.parents)):
            raise ValueError('记录目录无效。')
        self.root.mkdir(parents=True,exist_ok=True)
        db=sqlite3.connect(path,timeout=10)
        try:
            with db:
                db.execute('CREATE TABLE IF NOT EXISTS records (actor TEXT,id TEXT,body TEXT,PRIMARY KEY(actor,id))')
                if not self.initialized:
                    for actor,rid,raw in db.execute('SELECT actor,id,body FROM records').fetchall():
                        record=json.loads(raw)
                        if record['status']=='running':
                            record.update(status='ready' if record.get('days') else 'failed',error='服务重启中断了任务，请手动重试；不会自动再次调用模型。')
                            self.save(db,actor,record)
                    db.commit()
                    self.initialized=True
                yield db
        finally:db.close()

    def load(self,db,actor,rid):
        identity(actor);identity(rid)
        row=db.execute('SELECT body FROM records WHERE actor=? AND id=?',(actor,rid)).fetchone()
        if not row:raise ValueError('记录不存在或已删除。')
        return json.loads(row[0])

    @staticmethod
    def save(db,actor,record):
        db.execute('INSERT OR REPLACE INTO records VALUES(?,?,?)',(actor,record['id'],json.dumps(record,ensure_ascii=False)))

    def get(self,actor,rid=None):
        identity(actor)
        with self.lock,self.db() as db:
            if rid:return self.load(db,actor,rid)
            items=[]
            for row in db.execute('SELECT body FROM records WHERE actor=?',(actor,)):
                record=json.loads(row[0])
                items.append({k:record.get(k) for k in ('id','title','status','created_at','updated_at','version','kind','error')})
            return {'items':sorted(items,key=lambda r:r['created_at'],reverse=True)}

    def launch(self,actor,record,work):
        # Called under lock. Each caller receives a stable initial snapshot.
        with self.db() as db:
            if actor in self.active or len(self.active)>=2:
                raise RuntimeError('已有任务进行中，或当前工作区繁忙，请稍后重试。')
            if not db.execute('SELECT 1 FROM records WHERE actor=? AND id=?',(actor,record['id'])).fetchone() and db.execute('SELECT COUNT(*) FROM records WHERE actor=?',(actor,)).fetchone()[0]>=40:
                raise RuntimeError('最多保存40条记录，请先删除不需要的记录。')
            self.save(db,actor,record)
        initial=copy.deepcopy(record)
        self.active.add(actor)
        def run():
            try:work(record)
            except Exception:
                record.update(status='ready' if record.get('days') else 'failed',error='任务未完成，请检查资料、模型配置或网络后手动重试。未自动重复调用。')
            finally:
                record['updated_at']=now()
                with self.lock:
                    try:
                        with self.db() as db:self.save(db,actor,record)
                    finally:self.active.discard(actor)
        try:threading.Thread(target=run,daemon=True,name='private-task').start()
        except Exception:
            self.active.discard(actor);record.update(status='ready' if record.get('days') else 'failed',error='任务无法启动，请重试。')
            with self.db() as db:self.save(db,actor,record)
            raise RuntimeError(record['error'])
        return initial

    def delete(self,actor,params):
        with self.lock,self.db() as db:
            item=self.load(db,actor,params.get('id'));version(item,params.get('version'))
            if item['status']=='running':raise RuntimeError('任务进行中，请完成后再删除。')
            db.execute('DELETE FROM records WHERE actor=? AND id=?',(actor,item['id']))
            return {'deleted':True}

    @staticmethod
    def fresh(title):
        return {'id':uuid.uuid4().hex,'title':title,'created_at':now(),'updated_at':now(),'version':1,'status':'running','error':''}
