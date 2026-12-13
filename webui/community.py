"""Explicit publication snapshots and authenticated community interactions.

Private KB paths never enter a public response. Only the selected snapshot is
readable, and withdrawing it also revokes its image and import endpoints.
"""
import base64
import hashlib
import json
import mimetypes
import re
import shutil
import time
import uuid
from pathlib import Path

from webui.accounts import AccessError
from webui.subscriptions import SubscriptionMixin

UUID=re.compile(r'[a-f0-9]{32}')
IMAGE=re.compile(r'shared_[a-f0-9]{64}\.(png|jpg|jpeg|gif|webp|bmp|tif|tiff)')


class Community(SubscriptionMixin):
    def __init__(self,accounts):
        self.accounts=accounts
        self.root=accounts.root/'publications'
        self.root.mkdir(parents=True,exist_ok=True)
        with accounts.db() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS profiles(user_id TEXT PRIMARY KEY REFERENCES users(id), bio TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS publications(id TEXT PRIMARY KEY, workspace TEXT NOT NULL,
                    author_id TEXT NOT NULL REFERENCES users(id), title TEXT NOT NULL, description TEXT NOT NULL,
                    tags TEXT NOT NULL, note_count INTEGER NOT NULL, cover TEXT NOT NULL,
                    visible INTEGER NOT NULL CHECK(visible IN (0,1)), created REAL NOT NULL, updated REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS publications_scope ON publications(workspace,visible,created);
                CREATE INDEX IF NOT EXISTS publications_author ON publications(author_id,visible);
                CREATE TABLE IF NOT EXISTS publication_likes(publication_id TEXT NOT NULL REFERENCES publications(id),
                    user_id TEXT NOT NULL REFERENCES users(id), created REAL NOT NULL, PRIMARY KEY(publication_id,user_id));
                CREATE TABLE IF NOT EXISTS publication_shares(publication_id TEXT NOT NULL REFERENCES publications(id),
                    user_id TEXT NOT NULL REFERENCES users(id), created REAL NOT NULL, PRIMARY KEY(publication_id,user_id));
                CREATE TABLE IF NOT EXISTS follows(follower_id TEXT NOT NULL REFERENCES users(id),
                    target TEXT NOT NULL, created REAL NOT NULL, PRIMARY KEY(follower_id,target));
                CREATE INDEX IF NOT EXISTS follows_target ON follows(target);
                CREATE TABLE IF NOT EXISTS friend_shares(id TEXT PRIMARY KEY,
                    sender_id TEXT NOT NULL REFERENCES users(id), recipient_id TEXT NOT NULL REFERENCES users(id),
                    workspace TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('private','public')),
                    publication_id TEXT REFERENCES publications(id), title TEXT NOT NULL, note_count INTEGER NOT NULL,
                    message TEXT NOT NULL, created REAL NOT NULL, read_at REAL,
                    revoked INTEGER NOT NULL DEFAULT 0, reason TEXT NOT NULL, digest TEXT NOT NULL, version INTEGER NOT NULL);
                CREATE INDEX IF NOT EXISTS friend_shares_received ON friend_shares(recipient_id,created);
                CREATE INDEX IF NOT EXISTS friend_shares_sent ON friend_shares(sender_id,created);
                CREATE INDEX IF NOT EXISTS friend_shares_dedup ON friend_shares(sender_id,recipient_id,kind,digest,revoked);
            ''')
        self.init_subscriptions()

    @staticmethod
    def _id(value):
        if not isinstance(value,str) or not UUID.fullmatch(value):
            raise AccessError('发布内容不存在。',404)
        return value

    @staticmethod
    def _fields(title,description,tags):
        if not isinstance(title,str) or not title.strip() or len(title.strip())>120 or any(ord(c)<32 for c in title):
            raise AccessError('知识库标题需为1–120个字符。')
        if not isinstance(description,str) or len(description)>1200:
            raise AccessError('介绍最多1200个字符。')
        if not isinstance(tags,list) or len(tags)>8 or any(not isinstance(t,str) or not t.strip() or len(t.strip())>20 for t in tags):
            raise AccessError('最多8个标签，每个标签1–20个字符。')
        return title.strip(),description.strip(),list(dict.fromkeys(t.strip() for t in tags))

    def publisher(self,auth):
        """Recheck membership, including when export finished after a role change."""
        with self.accounts.db() as db:
            scope=self.accounts._scope(db,auth['user_id'],auth['workspace'])
            if scope['role']!='owner':
                raise AccessError('团队知识库仅管理员可以对外发布或分享资料。',403)
        return scope

    def _manageable(self,db,auth,row):
        try:
            return self.accounts._scope(db,auth['user_id'],row['workspace'])['role']=='owner'
        except AccessError:
            return False

    def _row(self,db,pid,visible=True):
        self._id(pid)
        row=db.execute('SELECT * FROM publications WHERE id=?',(pid,)).fetchone()
        if not row or (visible and not row['visible']):
            raise AccessError('该知识库不存在或已撤回发布。',404)
        return row

    def _profile(self,db,target):
        if not isinstance(target,str) or not re.fullmatch(r'[pt][a-f0-9]{32}',target):
            raise AccessError('主页不存在。',404)
        if target[0]=='p':
            row=db.execute('SELECT u.id,u.name,u.username,COALESCE(p.bio,\'\') bio FROM users u LEFT JOIN profiles p ON p.user_id=u.id WHERE u.id=?',(target[1:],)).fetchone()
        else:
            row=db.execute("SELECT id,name,'' username,'团队共建与分享的知识库' bio FROM teams WHERE id=?",(target[1:],)).fetchone()
        if not row:
            raise AccessError('主页不存在。',404)
        return dict(row,id=target,kind='user' if target[0]=='p' else 'team')

    def _card(self,db,auth,row):
        author=db.execute('SELECT id,name,username FROM users WHERE id=?',(row['author_id'],)).fetchone()
        publisher=self._profile(db,row['workspace'])
        likes=db.execute('SELECT COUNT(*) FROM publication_likes WHERE publication_id=?',(row['id'],)).fetchone()[0]
        shares=db.execute('SELECT COUNT(*) FROM publication_shares WHERE publication_id=?',(row['id'],)).fetchone()[0]
        liked=bool(db.execute('SELECT 1 FROM publication_likes WHERE publication_id=? AND user_id=?',(row['id'],auth['user_id'])).fetchone())
        return {'id':row['id'],'title':row['title'],'description':row['description'],'tags':json.loads(row['tags']),
                'note_count':row['note_count'],'created':row['created'],'updated':row['updated'],
                'visible':bool(row['visible']),'likes':likes,'shares':shares,'liked':liked,
                **self.release_info(db,auth,row),
                'publisher':{k:publisher[k] for k in ('id','name','kind')},
                'author':{'id':'p'+author['id'],'name':author['name'],'username':author['username']},
                'manageable':self._manageable(db,auth,row),
                'cover_url':('/api/community/image?id='+row['id']+'&name='+row['cover']) if row['cover'] and row['visible'] else ''}

    @staticmethod
    def clean_snapshot(payload):
        if not isinstance(payload,dict):
            raise AccessError('分享内容无效。')
        documents=payload.get('documents')
        images=payload.get('images',{})
        if not isinstance(documents,list) or not 1<=len(documents)<=20 or not isinstance(images,dict):
            raise AccessError('请选择1–20篇资料进行分享。')
        # Validate and normalize even internal payloads; no original upload or cache is copied.
        clean=[];total=0;decoded={}
        for doc in documents:
            if not isinstance(doc,dict) or not isinstance(doc.get('metadata',{}),dict):
                raise AccessError('笔记结构无效。')
            body=doc.get('body');meta=doc.get('metadata',{})
            if not isinstance(body,str) or not body.strip() or len(body)>2_000_000:
                raise AccessError('笔记正文为空或过大。')
            total+=len(body.encode())
            filtered={k:str(meta.get(k,'') or '') for k in ('title','category','author','url','keywords','tags','post_id','custom_tags')}
            if isinstance(meta.get('custom_tags'),list):
                filtered['custom_tags']=[str(t)[:60] for t in meta['custom_tags'][:30]]
            clean.append({'metadata':filtered,'body':body})
        for name,value in images.items():
            if not isinstance(name,str) or not IMAGE.fullmatch(name):
                raise AccessError('无效发布图片。')
            try:
                data=base64.b64decode(value,validate=True)
            except (ValueError,TypeError):
                raise AccessError('无效图片数据。') from None
            total+=len(data);decoded[name]=data
        if total>20*1024*1024:
            raise AccessError('每次发布的图文内容最多20MB。')
        return clean,decoded

    def publish(self,auth,payload,title,description,tags):
        self.publisher(auth)
        title,description,tags=self._fields(title,description,tags)
        clean,decoded=self.clean_snapshot(payload)
        pid=uuid.uuid4().hex
        directory=self.root/pid
        directory.mkdir()
        try:
            for name,data in decoded.items():
                (directory/name).write_bytes(data)
            (directory/'snapshot.json').write_text(json.dumps({'documents':clean},ensure_ascii=False),encoding='utf-8')
            now=time.time()
            with self.accounts.db() as db:
                db.execute('BEGIN IMMEDIATE')
                scope=self.accounts._scope(db,auth['user_id'],auth['workspace'])
                if scope['role']!='owner':
                    raise AccessError('发布权限已变化，请刷新。',403)
                if db.execute('SELECT COUNT(*) FROM publications WHERE author_id=? AND visible=1',(auth['user_id'],)).fetchone()[0]>=100:
                    raise AccessError('每个账号最多保留100个公开知识库，请先撤回部分内容。')
                db.execute('INSERT INTO publications VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                           (pid,scope['id'],auth['user_id'],title,description,json.dumps(tags,ensure_ascii=False),len(clean),next(iter(decoded),''),1,now,now))
                card=self._card(db,auth,self._row(db,pid))
        except Exception:
            # Only this newly created, fixed UUID directory can be removed.
            if directory.parent==self.root and UUID.fullmatch(directory.name):
                shutil.rmtree(directory)
            raise
        self.accounts.audit(auth,'community/publish',pid)
        return card

    def feed(self,auth,query='',kind='all',page=1,sort='latest',profile='',mine=False):
        try:
            page=max(1,min(100000,int(page)))
        except (ValueError,TypeError):
            raise AccessError('无效页码。') from None
        if not isinstance(query,str) or len(query)>100 or kind not in ('all','user','team') or sort not in ('latest','popular','following'):
            raise AccessError('无效筛选条件。')
        where=['p.visible=1'];params=[]
        if mine:
            # Include withdrawn releases for the user's own and currently owned teams' management.
            where=["(p.workspace=? OR p.workspace IN (SELECT 't'||team_id FROM members WHERE user_id=? AND role='owner'))"]
            params=['p'+auth['user_id'],auth['user_id']]
        if profile:
            with self.accounts.db() as db:
                self._profile(db,profile)
            where.append('p.author_id=?' if profile[0]=='p' else 'p.workspace=?')
            params.append(profile[1:] if profile[0]=='p' else profile)
        if kind!='all':
            where.append('p.workspace LIKE ?');params.append(('p' if kind=='user' else 't')+'%')
        if query.strip():
            where.append("(p.title LIKE ? ESCAPE '!' OR p.description LIKE ? ESCAPE '!' OR p.tags LIKE ? ESCAPE '!')")
            literal=query.strip().replace('!','!!').replace('%','!%').replace('_','!_')
            params.extend(['%'+literal+'%']*3)
        if sort=='following':
            where.append("(EXISTS(SELECT 1 FROM follows f WHERE f.follower_id=? AND (f.target=p.workspace OR f.target='p'||p.author_id)))")
            params.append(auth['user_id'])
        conditions=' AND '.join(where)
        ordering='(SELECT COUNT(*) FROM publication_likes l WHERE l.publication_id=p.id) DESC,p.created DESC,p.id DESC' if sort=='popular' else 'p.created DESC,p.id DESC'
        with self.accounts.db() as db:
            total=db.execute('SELECT COUNT(*) FROM publications p WHERE '+conditions,params).fetchone()[0]
            rows=db.execute('SELECT p.* FROM publications p WHERE '+conditions+' ORDER BY '+ordering+' LIMIT 12 OFFSET ?',params+[(page-1)*12]).fetchall()
            return {'items':[self._card(db,auth,row) for row in rows],'total':total,'page':page,'pages':max(1,(total+11)//12)}

    def detail(self,auth,pid):
        with self.accounts.db() as db:
            row=self._row(db,pid)
            result=self._card(db,auth,row)
        payload=self._payload(pid)
        notes=[]
        for i,doc in enumerate(payload['documents']):
            body=doc['body']
            for name in self.release_directory(pid).iterdir():
                if IMAGE.fullmatch(name.name):
                    body=body.replace('../../images/'+name.name,'/api/community/image?id='+pid+'&name='+name.name)
            notes.append({'id':i,'title':doc['metadata']['title'],'category':doc['metadata']['category'],
                          'author':doc['metadata']['author'],'url':doc['metadata']['url'],'body':body})
        result['documents']=notes
        return result

    def _payload(self,pid):
        self._id(pid)
        path=self.release_directory(pid)/'snapshot.json'
        if not path.is_file():
            raise AccessError('发布快照暂时不可用，请联系发布者。',404)
        return json.loads(path.read_text(encoding='utf-8'))

    def image(self,pid,name):
        with self.accounts.db() as db:
            self._row(db,pid)
        if not isinstance(name,str) or not IMAGE.fullmatch(name):
            raise AccessError('图片不存在。',404)
        path=self.release_directory(pid)/name
        if not path.is_file():
            raise AccessError('图片不存在。',404)
        return path.read_bytes(),mimetypes.guess_type(name)[0] or 'application/octet-stream'

    def manage(self,auth,pid,title=None,description=None,tags=None,visible=None):
        with self.accounts.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=self._row(db,pid,False)
            if not self._manageable(db,auth,row):
                raise AccessError('你没有管理该发布内容的权限。',403)
            if visible is None:
                title,description,tags=self._fields(title,description,tags)
                db.execute('UPDATE publications SET title=?,description=?,tags=?,updated=? WHERE id=?',(title,description,json.dumps(tags,ensure_ascii=False),time.time(),pid))
            else:
                if not isinstance(visible,bool):
                    raise AccessError('无效发布状态。')
                if visible and not row['visible'] and db.execute('SELECT COUNT(*) FROM publications WHERE author_id=? AND visible=1',(row['author_id'],)).fetchone()[0]>=100:
                    raise AccessError('公开知识库已达到100个上限。')
                db.execute('UPDATE publications SET visible=?,updated=? WHERE id=?',(int(visible),time.time(),pid))
            result=self._card(db,auth,self._row(db,pid,False))
        self.accounts.audit({**auth,'workspace':row['workspace']},'community/manage',pid)
        return result

    def react(self,auth,pid,liked=None,share=False):
        if not share and not isinstance(liked,bool):
            raise AccessError('无效点赞状态。')
        with self.accounts.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=self._row(db,pid)
            table='publication_shares' if share else 'publication_likes'
            if share or liked:
                db.execute('INSERT OR IGNORE INTO '+table+' VALUES(?,?,?)',(pid,auth['user_id'],time.time()))
            else:
                db.execute('DELETE FROM publication_likes WHERE publication_id=? AND user_id=?',(pid,auth['user_id']))
            return self._card(db,auth,row)

    def profile(self,auth,target):
        with self.accounts.db() as db:
            result=self._profile(db,target)
            result['own']=target=='p'+auth['user_id']
            result['following']=bool(db.execute('SELECT 1 FROM follows WHERE follower_id=? AND target=?',(auth['user_id'],target)).fetchone())
            result['follows_you']=target[0]=='p' and bool(db.execute('SELECT 1 FROM follows WHERE follower_id=? AND target=?',(target[1:],'p'+auth['user_id'])).fetchone())
            result['mutual']=result['following'] and result['follows_you']
            result['followers']=db.execute('SELECT COUNT(*) FROM follows WHERE target=?',(target,)).fetchone()[0]
            result['following_count']=db.execute('SELECT COUNT(*) FROM follows WHERE follower_id=?',(target[1:],)).fetchone()[0] if target[0]=='p' else 0
            condition='author_id=?' if target[0]=='p' else 'workspace=?'
            parameter=target[1:] if target[0]=='p' else target
            result['publications']=db.execute('SELECT COUNT(*) FROM publications WHERE visible=1 AND '+condition,(parameter,)).fetchone()[0]
            result['likes']=db.execute('SELECT COUNT(*) FROM publication_likes l JOIN publications p ON p.id=l.publication_id WHERE p.visible=1 AND p.'+condition,(parameter,)).fetchone()[0]
            return result

    def follow(self,auth,target,following):
        if not isinstance(following,bool):
            raise AccessError('无效关注状态。')
        with self.accounts.db() as db:
            db.execute('BEGIN IMMEDIATE')
            self._profile(db,target)
            if target=='p'+auth['user_id']:
                raise AccessError('不能关注自己。')
            if following:
                db.execute('INSERT OR IGNORE INTO follows VALUES(?,?,?)',(auth['user_id'],target,time.time()))
            else:
                db.execute('DELETE FROM follows WHERE follower_id=? AND target=?',(auth['user_id'],target))
                if target[0]=='p':
                    db.execute("UPDATE friend_shares SET revoked=1,reason='双方已取消互关' WHERE revoked=0 AND ((sender_id=? AND recipient_id=?) OR (sender_id=? AND recipient_id=?))",(auth['user_id'],target[1:],target[1:],auth['user_id']))
        return self.profile(auth,target)

    def edit_profile(self,auth,name,bio):
        name=self.accounts.name(name)
        if not isinstance(bio,str) or len(bio)>300:
            raise AccessError('个人简介最多300个字符。')
        with self.accounts.db() as db:
            db.execute('UPDATE users SET name=? WHERE id=?',(name,auth['user_id']))
            db.execute('INSERT INTO profiles VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET bio=excluded.bio',(auth['user_id'],bio.strip()))
        return self.profile(auth,'p'+auth['user_id'])

    def connections(self,auth,target,kind='followers',page=1):
        try:
            page=max(1,min(100000,int(page)))
        except (ValueError,TypeError):
            raise AccessError('无效页码。') from None
        if kind not in ('followers','following'):
            raise AccessError('无效关注列表。')
        with self.accounts.db() as db:
            self._profile(db,target)
            if kind=='followers':
                rows=db.execute("SELECT 'p'||follower_id target FROM follows WHERE target=? ORDER BY created DESC LIMIT 30 OFFSET ?",(target,(page-1)*30)).fetchall()
                total=db.execute('SELECT COUNT(*) FROM follows WHERE target=?',(target,)).fetchone()[0]
            elif target[0]=='p':
                rows=db.execute('SELECT target FROM follows WHERE follower_id=? ORDER BY created DESC LIMIT 30 OFFSET ?',(target[1:],(page-1)*30)).fetchall()
                total=db.execute('SELECT COUNT(*) FROM follows WHERE follower_id=?',(target[1:],)).fetchone()[0]
            else:
                rows=[];total=0
            return {'items':[self._profile(db,r['target']) for r in rows],'total':total,'page':page,'pages':max(1,(total+29)//30)}

    def import_payload(self,auth,pid):
        with self.accounts.db() as db:
            row=self._row(db,pid)
            publisher=self._profile(db,row['workspace'])
        pack=self._payload(pid)
        for i,doc in enumerate(pack['documents']):
            doc['metadata'].update(source_type='shared',source_name=publisher['name'],
                                   shared_key=hashlib.sha256(('publication:'+pid+':'+str(i)).encode()).hexdigest())
        pack['images']={path.name:base64.b64encode(path.read_bytes()).decode() for path in self.release_directory(pid).iterdir() if IMAGE.fullmatch(path.name)}
        return pack
