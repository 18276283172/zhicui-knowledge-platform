"""SQLite accounts, expiring sessions and transactionally checked team membership."""
import hashlib
import hmac
import re
import secrets
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path


class AccessError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def password_hash(password, salt=None):
    salt = salt or secrets.token_hex(16)
    value = hashlib.pbkdf2_hmac('sha256', password.encode(), bytes.fromhex(salt), 600_000).hex()
    return salt + ':' + value


class Accounts:
    SESSION_AGE = 7 * 24 * 3600

    def __init__(self, project_root, data_root=None):
        self.project_root = Path(project_root).resolve()
        self.root = Path(data_root or self.project_root/'output/collaboration').resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root/'accounts.sqlite3'
        with self.db() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY, username TEXT UNIQUE NOT NULL,
                    name TEXT NOT NULL, password TEXT NOT NULL, created REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS user_phones(user_id TEXT PRIMARY KEY REFERENCES users(id),
                    phone TEXT UNIQUE NOT NULL, verified REAL NOT NULL, password_login INTEGER NOT NULL DEFAULT 1);
                CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id),
                    csrf TEXT NOT NULL, workspace TEXT NOT NULL, expires REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS teams(id TEXT PRIMARY KEY, name TEXT NOT NULL,
                    owner_id TEXT NOT NULL REFERENCES users(id), created REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS members(team_id TEXT NOT NULL REFERENCES teams(id),
                    user_id TEXT NOT NULL REFERENCES users(id), role TEXT NOT NULL CHECK(role IN ('owner','editor','viewer')),
                    joined REAL NOT NULL, PRIMARY KEY(team_id,user_id));
                CREATE TABLE IF NOT EXISTS invites(token TEXT PRIMARY KEY, team_id TEXT NOT NULL REFERENCES teams(id),
                    inviter TEXT NOT NULL REFERENCES users(id), role TEXT NOT NULL CHECK(role IN ('editor','viewer')),
                    target TEXT NOT NULL, expires REAL NOT NULL, used_by TEXT);
                CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, workspace TEXT NOT NULL,
                    actor TEXT NOT NULL, action TEXT NOT NULL, detail TEXT NOT NULL, created REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS audit_scope ON audit(workspace, id);
            ''')

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('PRAGMA journal_mode=WAL')
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def username(value):
        value = str(value or '').strip().casefold()
        if not re.fullmatch(r'[a-z0-9_]{3,32}', value):
            raise AccessError('账号需为3–32位字母、数字或下划线。')
        return value

    @staticmethod
    def name(value, limit=60):
        if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit or any(ord(c)<32 for c in value):
            raise AccessError('名称不能为空，且最多'+str(limit)+'个字符。')
        return value.strip()

    @staticmethod
    def _session(db, uid):
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        db.execute('INSERT INTO sessions VALUES(?,?,?,?,?)',
                   (digest(token), uid, csrf, 'p'+uid, time.time()+Accounts.SESSION_AGE))
        return token

    def register(self, username, password, name):
        username = self.username(username)
        name = self.name(name or username)
        if not isinstance(password, str) or not 8 <= len(password) <= 128:
            raise AccessError('密码需为8–128个字符。')
        hashed, uid = password_hash(password), uuid.uuid4().hex
        try:
            with self.db() as db:
                db.execute('BEGIN IMMEDIATE')
                db.execute('INSERT INTO users VALUES(?,?,?,?,?)', (uid,username,name,hashed,time.time()))
                # The existing local data remains in place and belongs only to the first account.
                db.execute("INSERT OR IGNORE INTO settings VALUES('legacy_owner',?)", (uid,))
                return self._session(db, uid)
        except sqlite3.IntegrityError:
            raise AccessError('该账号已被注册。',409) from None

    def login(self, username, password):
        username = self.username(username)
        if not isinstance(password, str) or len(password)>128:
            raise AccessError('账号或密码不正确。',401)
        with self.db() as db:
            row = db.execute('SELECT * FROM users WHERE username=?',(username,)).fetchone()
            stored = row['password'] if row else ('00'*16+':'+'00'*32)
            valid = hmac.compare_digest(password_hash(password,stored.split(':')[0]),stored)
            if not row or not valid:
                raise AccessError('账号或密码不正确。',401)
            return self._session(db,row['id'])

    def authenticate(self, token):
        if not token or len(token)>200:
            raise AccessError('请先登录知萃账号。',401)
        with self.db() as db:
            db.execute('DELETE FROM sessions WHERE expires<?',(time.time(),))
            row=db.execute('SELECT s.*,u.username,u.name FROM sessions s JOIN users u ON u.id=s.user_id WHERE token=?', (digest(token),)).fetchone()
            if not row:
                raise AccessError('登录已过期，请重新登录。',401)
            auth=dict(row)
            try:
                auth['scope']=self._scope(db,auth['user_id'],auth['workspace'])
            except AccessError:
                auth['workspace']='p'+auth['user_id']
                db.execute('UPDATE sessions SET workspace=? WHERE token=?',(auth['workspace'],auth['token']))
                auth['scope']=self._scope(db,auth['user_id'],auth['workspace'])
            return auth

    def logout(self, auth):
        with self.db() as db:
            db.execute('DELETE FROM sessions WHERE token=?',(auth['token'],))

    def _scope(self, db, uid, wid):
        if wid=='p'+uid:
            first=db.execute("SELECT value FROM settings WHERE key='legacy_owner'").fetchone()
            root=self.project_root if first and first['value']==uid else self.root/'workspaces'/wid
            return {'id':wid,'name':'我的个人知识库','kind':'personal','role':'owner','root':str(root)}
        if not isinstance(wid,str) or not re.fullmatch(r't[0-9a-f]{32}',wid):
            raise AccessError('工作区不存在或无访问权限。',403)
        row=db.execute('SELECT t.id,t.name,m.role FROM teams t JOIN members m ON t.id=m.team_id WHERE m.user_id=? AND t.id=?',(uid,wid[1:])).fetchone()
        if not row:
            raise AccessError('你已不在该团队，或没有访问权限。',403)
        return {'id':wid,'name':row['name'],'kind':'team','role':row['role'],'root':str(self.root/'workspaces'/wid)}

    @staticmethod
    def _public(scope):
        return {k:v for k,v in scope.items() if k!='root'}

    def personal_scopes(self):
        with self.db() as db:
            return [self._scope(db, row['id'], 'p' + row['id']) for row in db.execute('SELECT id FROM users')]

    def state(self, auth):
        with self.db() as db:
            phone=db.execute('SELECT phone,password_login FROM user_phones WHERE user_id=?',(auth['user_id'],)).fetchone()
            scopes=[self._public(self._scope(db,auth['user_id'],'p'+auth['user_id']))]
            for row in db.execute('SELECT team_id FROM members WHERE user_id=? ORDER BY joined',(auth['user_id'],)):
                scopes.append(self._public(self._scope(db,auth['user_id'],'t'+row['team_id'])))
        return {'user':{'id':auth['user_id'],'username':auth['username'],'name':auth['name'],
                        # Account identity is separate from ownership of a personal/team library.
                        # Registration and phone login never grant a platform administrator.
                        'role':'user','is_admin':False,
                        'phone':phone['phone'][:3]+'****'+phone['phone'][-4:] if phone else '',
                        'password_login':bool(phone['password_login']) if phone else True},
                'workspace':self._public(auth['scope']),'workspaces':scopes,'csrf':auth['csrf']}

    def switch(self, auth, wid):
        with self.db() as db:
            scope=self._scope(db,auth['user_id'],wid)
            db.execute('UPDATE sessions SET workspace=? WHERE token=?',(scope['id'],auth['token']))
        return {'workspace':self._public(scope)}

    def writable_team(self,auth,wid):
        with self.db() as db:
            scope=self._scope(db,auth['user_id'],wid)
            if scope['kind']!='team' or scope['role'] not in ('owner','editor'):
                raise AccessError('目标团队不存在或你没有编辑权限。',403)
            return scope

    def create_team(self, auth, name):
        name=self.name(name)
        tid=uuid.uuid4().hex
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            count=db.execute('SELECT COUNT(*) FROM teams WHERE owner_id=?',(auth['user_id'],)).fetchone()[0]
            if count>=20:
                raise AccessError('每个账号最多创建20个团队。')
            db.execute('INSERT INTO teams VALUES(?,?,?,?)',(tid,name,auth['user_id'],time.time()))
            db.execute('INSERT INTO members VALUES(?,?,?,?)',(tid,auth['user_id'],'owner',time.time()))
        return {'workspace':{'id':'t'+tid,'name':name,'kind':'team','role':'owner'}}

    def members(self, auth, wid):
        with self.db() as db:
            scope=self._scope(db,auth['user_id'],wid)
            if scope['kind']!='team':
                raise AccessError('请选择团队知识库。')
            rows=db.execute('SELECT u.id,u.username,u.name,m.role FROM members m JOIN users u ON u.id=m.user_id WHERE m.team_id=? ORDER BY m.joined',(wid[1:],))
            return {'workspace':self._public(scope),'members':[dict(row) for row in rows]}

    def invite(self, auth, wid, role, target=''):
        if role not in ('editor','viewer'):
            raise AccessError('请选择可编辑成员或只读成员。')
        target=self.username(target) if target else ''
        token=secrets.token_urlsafe(24)
        expires=time.time()+72*3600
        with self.db() as db:
            scope=self._scope(db,auth['user_id'],wid)
            if scope['kind']!='team' or scope['role'] not in ('owner','editor'):
                raise AccessError('只有管理员和可编辑成员可以创建邀请。',403)
            db.execute('INSERT INTO invites VALUES(?,?,?,?,?,?,NULL)',(digest(token),wid[1:],auth['user_id'],role,target,expires))
        return {'code':token,'expires':expires,'role':role,'target':target,'team_name':scope['name']}

    def accept(self, auth, token):
        if not isinstance(token,str) or len(token)>200:
            raise AccessError('邀请码无效。')
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT * FROM invites WHERE token=?',(digest(token.strip()),)).fetchone()
            if not row or row['expires']<time.time() or row['used_by']:
                raise AccessError('邀请码不存在、已使用或已过期。')
            inviter=db.execute('SELECT role FROM members WHERE team_id=? AND user_id=?',(row['team_id'],row['inviter'])).fetchone()
            if not inviter or inviter['role'] not in ('owner','editor'):
                raise AccessError('邀请人已失去邀请权限，请联系团队重新邀请。',403)
            if row['target'] and row['target']!=auth['username']:
                raise AccessError('此邀请码仅限指定账号使用。',403)
            if db.execute('SELECT 1 FROM members WHERE team_id=? AND user_id=?',(row['team_id'],auth['user_id'])).fetchone():
                raise AccessError('你已经加入该团队。',409)
            db.execute('INSERT INTO members VALUES(?,?,?,?)',(row['team_id'],auth['user_id'],row['role'],time.time()))
            db.execute('UPDATE invites SET used_by=? WHERE token=?',(auth['user_id'],row['token']))
            scope=self._scope(db,auth['user_id'],'t'+row['team_id'])
        return {'workspace':self._public(scope)}

    def manage_member(self, auth, wid, uid, operation, role=None):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            scope=self._scope(db,auth['user_id'],wid)
            if scope['kind']!='team':
                raise AccessError('请选择团队知识库。')
            if operation=='leave':
                uid=auth['user_id']
                if scope['role']=='owner':
                    raise AccessError('管理员需先转让团队再退出。')
            elif scope['role']!='owner':
                raise AccessError('只有管理员可以管理成员。',403)
            member=db.execute('SELECT role FROM members WHERE team_id=? AND user_id=?',(wid[1:],uid)).fetchone()
            if not member:
                raise AccessError('成员不存在。',404)
            if member['role']=='owner':
                raise AccessError('不能移除管理员或直接修改管理员权限。')
            if operation in ('remove','leave'):
                db.execute('DELETE FROM members WHERE team_id=? AND user_id=?',(wid[1:],uid))
            elif operation=='role' and role in ('editor','viewer'):
                db.execute('UPDATE members SET role=? WHERE team_id=? AND user_id=?',(role,wid[1:],uid))
            elif operation=='transfer':
                db.execute('UPDATE members SET role=\'editor\' WHERE team_id=? AND user_id=?',(wid[1:],auth['user_id']))
                db.execute('UPDATE members SET role=\'owner\' WHERE team_id=? AND user_id=?',(wid[1:],uid))
                db.execute('UPDATE teams SET owner_id=? WHERE id=?',(uid,wid[1:]))
            else:
                raise AccessError('无效成员操作。')
        return {'message':'成员权限已更新。'}

    def audit(self, auth, action, detail=''):
        with self.db() as db:
            db.execute('INSERT INTO audit(workspace,actor,action,detail,created) VALUES(?,?,?,?,?)',
                (auth['workspace'],auth['user_id'],action,str(detail)[:200],time.time()))

    def activity(self, auth):
        with self.db() as db:
            rows=db.execute('SELECT a.action,a.detail,a.created,u.name FROM audit a JOIN users u ON u.id=a.actor WHERE workspace=? ORDER BY a.id DESC LIMIT 30',(auth['workspace'],))
            return {'items':[dict(row) for row in rows]}
