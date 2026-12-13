"""Per-account publication subscriptions and explicit, immutable public releases."""
import hashlib
import json
import time
import uuid

from webui.accounts import AccessError


class SubscriptionMixin:
    def init_subscriptions(self):
        with self.accounts.db() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS publication_releases(
                    publication_id TEXT PRIMARY KEY REFERENCES publications(id),
                    version INTEGER NOT NULL, directory TEXT NOT NULL, digest TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS publication_subscriptions(
                    user_id TEXT NOT NULL REFERENCES users(id),
                    publication_id TEXT NOT NULL REFERENCES publications(id), created REAL NOT NULL,
                    PRIMARY KEY(user_id,publication_id));
                CREATE INDEX IF NOT EXISTS subscriptions_publication ON publication_subscriptions(publication_id);
                CREATE TABLE IF NOT EXISTS publication_notifications(
                    id INTEGER PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id),
                    publication_id TEXT NOT NULL REFERENCES publications(id), version INTEGER NOT NULL,
                    summary TEXT NOT NULL, created REAL NOT NULL, read_at REAL,
                    UNIQUE(user_id,publication_id,version));
                CREATE INDEX IF NOT EXISTS notifications_user ON publication_notifications(user_id,id DESC);
            ''')

    def release_state(self,db,pid):
        row=db.execute('SELECT * FROM publication_releases WHERE publication_id=?',(pid,)).fetchone()
        return dict(row) if row else {'version':1,'directory':'','digest':''}

    def release_directory(self,pid):
        self._id(pid)
        with self.accounts.db() as db:
            directory=self.release_state(db,pid)['directory']
        base=self.root/pid
        if not directory:
            return base
        # The pointer is generated internally, never an uploaded path.
        if not directory.startswith('v_') or len(directory)!=34:
            raise AccessError('公开版本暂不可用。',404)
        self._id(directory[2:])
        path=base/directory
        if path.resolve().parent!=base.resolve() or path.is_symlink():
            raise AccessError('公开版本暂不可用。',404)
        return path

    def release_info(self,db,auth,row):
        return {'version':self.release_state(db,row['id'])['version'],
                'subscribed':bool(db.execute('SELECT 1 FROM publication_subscriptions WHERE user_id=? AND publication_id=?',(auth['user_id'],row['id'])).fetchone()),
                'subscribers':db.execute('SELECT COUNT(*) FROM publication_subscriptions WHERE publication_id=?',(row['id'],)).fetchone()[0]}

    def subscribe(self,auth,pid,subscribed):
        self._id(pid)
        if not isinstance(subscribed,bool):
            raise AccessError('请选择订阅或取消订阅。')
        with self.accounts.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=self._row(db,pid,subscribed)
            if subscribed:
                if self._manageable(db,auth,row):
                    raise AccessError('无需订阅自己管理的知识库。')
                exists=db.execute('SELECT 1 FROM publication_subscriptions WHERE user_id=? AND publication_id=?',(auth['user_id'],pid)).fetchone()
                if not exists and db.execute('SELECT COUNT(*) FROM publication_subscriptions WHERE user_id=?',(auth['user_id'],)).fetchone()[0]>=500:
                    raise AccessError('最多订阅500个知识库，请先取消部分订阅。')
                db.execute('INSERT OR IGNORE INTO publication_subscriptions VALUES(?,?,?)',(auth['user_id'],pid,time.time()))
            else:
                db.execute('DELETE FROM publication_subscriptions WHERE user_id=? AND publication_id=?',(auth['user_id'],pid))
                db.execute('UPDATE publication_notifications SET read_at=COALESCE(read_at,?) WHERE user_id=? AND publication_id=?',(time.time(),auth['user_id'],pid))
            return {'id':pid,**self.release_info(db,auth,row)}

    @staticmethod
    def _page(value):
        try:
            return max(1,min(100000,int(value)))
        except (TypeError,ValueError):
            raise AccessError('无效页码。') from None

    def subscriptions(self,auth,page=1):
        page=self._page(page)
        with self.accounts.db() as db:
            total=db.execute('SELECT COUNT(*) FROM publication_subscriptions WHERE user_id=?',(auth['user_id'],)).fetchone()[0]
            rows=db.execute('SELECT p.* FROM publication_subscriptions s JOIN publications p ON p.id=s.publication_id WHERE s.user_id=? ORDER BY s.created DESC,p.id LIMIT 12 OFFSET ?',(auth['user_id'],(page-1)*12)).fetchall()
            items=[self._card(db,auth,r) if r['visible'] else {'id':r['id'],'visible':False,'title':'知识库已撤回','subscribed':True} for r in rows]
            return {'items':items,'total':total,'page':page,'pages':max(1,(total+11)//12)}

    def notification_count(self,auth):
        with self.accounts.db() as db:
            return {'unread':db.execute('SELECT COUNT(*) FROM publication_notifications n JOIN publications p ON p.id=n.publication_id WHERE n.user_id=? AND n.read_at IS NULL AND p.visible=1',(auth['user_id'],)).fetchone()[0]}

    def notifications(self,auth,page=1,unread=False):
        page=self._page(page)
        where='n.user_id=?'+(' AND n.read_at IS NULL AND p.visible=1' if unread else '')
        with self.accounts.db() as db:
            total=db.execute('SELECT COUNT(*) FROM publication_notifications n JOIN publications p ON p.id=n.publication_id WHERE '+where,(auth['user_id'],)).fetchone()[0]
            rows=db.execute('SELECT n.*,p.title,p.visible,p.note_count FROM publication_notifications n JOIN publications p ON p.id=n.publication_id WHERE '+where+' ORDER BY n.id DESC LIMIT 20 OFFSET ?',(auth['user_id'],(page-1)*20)).fetchall()
            items=[{'id':r['id'],'publication_id':r['publication_id'],'version':r['version'],
                    'title':r['title'] if r['visible'] else '知识库已撤回',
                    'summary':r['summary'] if r['visible'] else '发布者已撤回内容，暂时无法查看。',
                    'note_count':r['note_count'] if r['visible'] else 0,'available':bool(r['visible']),
                    'read':r['read_at'] is not None,'created':r['created']} for r in rows]
            return {'items':items,'total':total,'page':page,'pages':max(1,(total+19)//20),**self.notification_count(auth)}

    def read_notifications(self,auth,nid=None,all_read=False):
        if not isinstance(all_read,bool):
            raise AccessError('无效已读操作。')
        with self.accounts.db() as db:
            if all_read:
                db.execute('UPDATE publication_notifications SET read_at=COALESCE(read_at,?) WHERE user_id=?',(time.time(),auth['user_id']))
            else:
                if type(nid) is not int or nid<1:
                    raise AccessError('通知不存在。',404)
                if not db.execute('SELECT 1 FROM publication_notifications WHERE id=? AND user_id=?',(nid,auth['user_id'])).fetchone():
                    raise AccessError('通知不存在。',404)
                db.execute('UPDATE publication_notifications SET read_at=COALESCE(read_at,?) WHERE id=? AND user_id=?',(time.time(),nid,auth['user_id']))
        return self.notification_count(auth)

    def validate_release(self,auth,pid,version):
        with self.accounts.db() as db:
            row=self._row(db,pid)
            if row['workspace']!=auth['workspace'] or not self._manageable(db,auth,row):
                raise AccessError('请切换到发布该知识库的工作区，并使用所有者账号更新。',403)
            if type(version) is not int or self.release_state(db,pid)['version']!=version:
                raise AccessError('公开版本已变化，请刷新后再更新。',409)
            if version>=50:
                raise AccessError('该发布已保留50个版本，请创建新的公开知识库。')

    @staticmethod
    def _release_digest(clean,images):
        data=json.dumps(clean,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()
        h=hashlib.sha256(data)
        for name,content in sorted(images.items()):
            h.update(name.encode());h.update(hashlib.sha256(content).digest())
        return h.hexdigest()

    def update_release(self,auth,pid,version,payload,summary=''):
        self.validate_release(auth,pid,version)
        if not isinstance(summary,str) or len(summary)>300:
            raise AccessError('更新说明最多300个字符。')
        clean,images=self.clean_snapshot(payload)
        digest=self._release_digest(clean,images)
        # A new immutable directory is made ready before publishing its DB pointer.
        directory=self.root/pid/('v_'+uuid.uuid4().hex)
        directory.mkdir()
        committed=False
        try:
            for name,content in images.items():
                (directory/name).write_bytes(content)
            (directory/'snapshot.json').write_text(json.dumps({'documents':clean},ensure_ascii=False),encoding='utf-8')
            with self.accounts.db() as db:
                db.execute('BEGIN IMMEDIATE')
                row=self._row(db,pid)
                if row['workspace']!=auth['workspace'] or not self._manageable(db,auth,row):
                    raise AccessError('更新权限已变化，请刷新。',403)
                state=self.release_state(db,pid)
                if state['version']!=version:
                    raise AccessError('公开版本已变化，请刷新后再更新。',409)
                previous=state['digest']
                if not previous:
                    old=self.root/pid
                    previous=self._release_digest(json.loads((old/'snapshot.json').read_text(encoding='utf-8'))['documents'],{p.name:p.read_bytes() for p in old.iterdir() if p.is_file() and p.name.startswith('shared_')})
                if digest==previous:
                    return {**self._card(db,auth,row),'unchanged':True}
                now=time.time();next_version=version+1
                db.execute('INSERT INTO publication_releases VALUES(?,?,?,?) ON CONFLICT(publication_id) DO UPDATE SET version=excluded.version,directory=excluded.directory,digest=excluded.digest',(pid,next_version,directory.name,digest))
                db.execute('UPDATE publications SET note_count=?,cover=?,updated=? WHERE id=?',(len(clean),next(iter(images),''),now,pid))
                db.execute('INSERT OR IGNORE INTO publication_notifications(user_id,publication_id,version,summary,created) SELECT user_id,publication_id,?,?,? FROM publication_subscriptions WHERE publication_id=? AND user_id<>?',(next_version,summary.strip() or '发布者更新了公开笔记内容。',now,pid,auth['user_id']))
                # Retain at most 500 most recent notifications for each subscriber.
                for sub in db.execute('SELECT user_id FROM publication_subscriptions WHERE publication_id=?',(pid,)).fetchall():
                    db.execute('DELETE FROM publication_notifications WHERE user_id=? AND id NOT IN (SELECT id FROM publication_notifications WHERE user_id=? ORDER BY id DESC LIMIT 500)',(sub['user_id'],sub['user_id']))
                result={**self._card(db,auth,self._row(db,pid)),'unchanged':False}
            committed=True
        finally:
            if not committed:
                for file in directory.iterdir():
                    file.unlink()
                directory.rmdir()
        self.accounts.audit(auth,'community/release-update',pid)
        return result
