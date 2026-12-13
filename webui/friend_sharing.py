"""Mutual-follower inbox; selected private snapshots never enter the public feed."""
import base64
import hashlib
import json
import mimetypes
import shutil
import time
import uuid

from webui.accounts import AccessError
from webui.community import IMAGE


class FriendSharing:
    def __init__(self, community):
        self.community = community
        self.accounts = community.accounts
        self.root = self.accounts.root / 'friend_shares'
        self.root.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def mutual(db, left, right):
        return left != right and db.execute(
            "SELECT COUNT(*) FROM follows WHERE (follower_id=? AND target=?) OR (follower_id=? AND target=?)",
            (left, 'p'+right, right, 'p'+left)).fetchone()[0] == 2

    def people(self, auth, query='', friends=False, page=1):
        if not isinstance(query, str) or len(query) > 100:
            raise AccessError('搜索内容最多100个字符。')
        try:
            page = max(1, min(100000, int(page)))
        except (ValueError, TypeError):
            raise AccessError('无效页码。') from None
        literal = query.strip().replace('!', '!!').replace('%', '!%').replace('_', '!_')
        where = "u.id<>? AND (u.name LIKE ? ESCAPE '!' OR u.username LIKE ? ESCAPE '!')"
        args = [auth['user_id'], '%'+literal+'%', '%'+literal+'%']
        if friends:
            where += " AND EXISTS(SELECT 1 FROM follows WHERE follower_id=? AND target='p'||u.id) AND EXISTS(SELECT 1 FROM follows WHERE follower_id=u.id AND target=?)"
            args += [auth['user_id'], 'p'+auth['user_id']]
        with self.accounts.db() as db:
            total = db.execute('SELECT COUNT(*) FROM users u WHERE '+where, args).fetchone()[0]
            rows = db.execute('SELECT u.id FROM users u WHERE '+where+' ORDER BY u.name,u.id LIMIT 20 OFFSET ?', args+[(page-1)*20]).fetchall()
            items = []
            for row in rows:
                person = self.community._profile(db, 'p'+row['id'])
                person['following'] = bool(db.execute('SELECT 1 FROM follows WHERE follower_id=? AND target=?', (auth['user_id'], person['id'])).fetchone())
                person['follows_you'] = bool(db.execute('SELECT 1 FROM follows WHERE follower_id=? AND target=?', (row['id'], 'p'+auth['user_id'])).fetchone())
                person['mutual'] = person['following'] and person['follows_you']
                items.append(person)
            return {'items': items, 'total': total, 'page': page, 'pages': max(1, (total+19)//20)}

    def _recipient(self, db, auth, recipient):
        profile = self.community._profile(db, recipient)
        if profile['kind'] != 'user' or not self.mutual(db, auth['user_id'], recipient[1:]):
            raise AccessError('只能分享给互相关注的用户，请先双方关注。', 403)
        return recipient[1:]

    def validate_send(self, auth, recipient, title='', message='', publication=None):
        if not isinstance(message, str) or len(message) > 300:
            raise AccessError('附言最多300个字符。')
        if publication is None:
            self.community._fields(title, '', [])
            scope = self.community.publisher(auth)
        with self.accounts.db() as db:
            self._recipient(db, auth, recipient)
            if publication is not None:
                self.community._row(db, publication)
            count = db.execute('SELECT COUNT(*) FROM friend_shares WHERE sender_id=? AND created>?', (auth['user_id'], time.time()-3600)).fetchone()[0]
            if count >= 20:
                raise AccessError('每小时最多发送20份好友分享，请稍后再试。', 429)

    def send(self, auth, recipient, title='', message='', publication=None, payload=None):
        self.validate_send(auth, recipient, title, message, publication)
        clean, decoded = self.community.clean_snapshot(payload) if publication is None else ([], {})
        digest = hashlib.sha256(json.dumps({'workspace': auth['workspace'], 'documents': clean, 'images': sorted(decoded)}, sort_keys=True, ensure_ascii=False).encode()).hexdigest() if publication is None else publication
        sid = uuid.uuid4().hex
        directory = self.root / sid
        try:
            with self.accounts.db() as db:
                db.execute('BEGIN IMMEDIATE')
                rid = self._recipient(db, auth, recipient)
                if publication is None:
                    if self.accounts._scope(db, auth['user_id'], auth['workspace'])['role'] != 'owner':
                        raise AccessError('分享权限已变化，请刷新后重试。', 403)
                    title = title.strip()
                    count = len(clean)
                else:
                    row = self.community._row(db, publication)
                    title, count = row['title'], row['note_count']
                previous = db.execute('SELECT * FROM friend_shares WHERE sender_id=? AND recipient_id=? AND kind=? AND digest=? AND revoked=0',
                    (auth['user_id'], rid, 'public' if publication else 'private', digest)).fetchone()
                if previous:
                    return {**self._card(db, auth, previous), 'duplicate': True}
                if db.execute('SELECT COUNT(*) FROM friend_shares WHERE sender_id=? AND created>?', (auth['user_id'], time.time()-3600)).fetchone()[0] >= 20:
                    raise AccessError('每小时最多发送20份好友分享，请稍后再试。', 429)
                if publication is None:
                    directory.mkdir()
                    for name, data in decoded.items():
                        (directory/name).write_bytes(data)
                    (directory/'snapshot.json').write_text(json.dumps({'documents': clean}, ensure_ascii=False), encoding='utf-8')
                db.execute('INSERT INTO friend_shares VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (sid, auth['user_id'], rid, auth['workspace'], 'public' if publication else 'private', publication,
                     title, count, message.strip(), time.time(), None, 0, '', digest, 1))
                if publication:
                    db.execute('INSERT OR IGNORE INTO publication_shares VALUES(?,?,?)', (publication, auth['user_id'], time.time()))
                result = self._card(db, auth, db.execute('SELECT * FROM friend_shares WHERE id=?', (sid,)).fetchone())
        except Exception:
            if directory.is_dir():
                shutil.rmtree(directory)
            raise
        self.accounts.audit(auth, 'friends/send', sid)
        return result

    def _available(self, db, row):
        if row['revoked']:
            return row['reason'] or '发送者已撤回'
        if not self.mutual(db, row['sender_id'], row['recipient_id']):
            return '双方已不是互关好友'
        if row['kind'] == 'public':
            public = db.execute('SELECT visible FROM publications WHERE id=?', (row['publication_id'],)).fetchone()
            return '' if public and public['visible'] else '原作者已撤回公开知识库'
        try:
            if self.accounts._scope(db, row['sender_id'], row['workspace'])['role'] != 'owner':
                return '发送者已无团队管理权限'
        except AccessError:
            return '发送者已离开来源团队'
        return ''

    def _row(self, db, auth, sid, readable=True):
        self.community._id(sid)
        row = db.execute('SELECT * FROM friend_shares WHERE id=? AND (sender_id=? OR recipient_id=?)', (sid, auth['user_id'], auth['user_id'])).fetchone()
        if not row:
            raise AccessError('分享不存在。', 404)
        if readable:
            reason = self._available(db, row)
            if reason:
                raise AccessError('这份分享已不可访问：'+reason+'。已保存的独立副本会保留。', 410)
        return row

    def _card(self, db, auth, row):
        reason = self._available(db, row)
        return {'id': row['id'], 'kind': row['kind'], 'title': row['title'], 'note_count': row['note_count'],
                'message': row['message'], 'created': row['created'], 'read': row['read_at'] is not None,
                'sender': self.community._profile(db, 'p'+row['sender_id']),
                'recipient': self.community._profile(db, 'p'+row['recipient_id']),
                'sent': row['sender_id'] == auth['user_id'], 'available': not reason, 'reason': reason,
                'publication_id': row['publication_id']}

    def inbox(self, auth, sent=False, page=1):
        try:
            page = max(1, min(100000, int(page)))
        except (ValueError, TypeError):
            raise AccessError('无效页码。') from None
        field = 'sender_id' if sent else 'recipient_id'
        with self.accounts.db() as db:
            total = db.execute('SELECT COUNT(*) FROM friend_shares WHERE '+field+'=?', (auth['user_id'],)).fetchone()[0]
            rows = db.execute('SELECT * FROM friend_shares WHERE '+field+'=? ORDER BY created DESC,id DESC LIMIT 12 OFFSET ?', (auth['user_id'], (page-1)*12)).fetchall()
            return {'items': [self._card(db, auth, r) for r in rows], 'total': total, 'page': page, 'pages': max(1, (total+11)//12)}

    def unread(self, auth):
        with self.accounts.db() as db:
            rows = db.execute('SELECT * FROM friend_shares WHERE recipient_id=? AND read_at IS NULL AND revoked=0', (auth['user_id'],)).fetchall()
            return {'unread': sum(not self._available(db, r) for r in rows)}

    def detail(self, auth, sid):
        with self.accounts.db() as db:
            row = self._row(db, auth, sid)
            result = self._card(db, auth, row)
        if row['kind'] == 'public':
            public = self.community.detail(auth, row['publication_id'])
            result.update(documents=public['documents'], publisher=public['publisher'], author=public['author'])
        else:
            pack = json.loads((self.root/sid/'snapshot.json').read_text(encoding='utf-8'))
            notes = []
            for i, doc in enumerate(pack['documents']):
                meta = doc['metadata']
                body = doc['body']
                for path in (self.root/sid).iterdir():
                    if IMAGE.fullmatch(path.name):
                        body = body.replace('../../images/'+path.name, '/api/community/friend-image?id='+sid+'&name='+path.name)
                notes.append({'id': i, 'title': meta['title'], 'category': meta['category'], 'author': meta['author'], 'url': meta['url'], 'body': body})
            result['documents'] = notes
        return result

    def image(self, auth, sid, name):
        with self.accounts.db() as db:
            row = self._row(db, auth, sid)
            if row['kind'] != 'private' or not isinstance(name, str) or not IMAGE.fullmatch(name):
                raise AccessError('图片不存在。', 404)
            path = self.root/sid/name
            if not path.is_file():
                raise AccessError('图片不存在。', 404)
            return path.read_bytes(), mimetypes.guess_type(name)[0] or 'application/octet-stream'

    def mark_read(self, auth, sid):
        with self.accounts.db() as db:
            row = self._row(db, auth, sid)
            if row['recipient_id'] != auth['user_id']:
                raise AccessError('只有接收者可以标记已读。', 403)
            db.execute('UPDATE friend_shares SET read_at=COALESCE(read_at,?) WHERE id=?', (time.time(), sid))
        return self.unread(auth)

    def revoke(self, auth, sid):
        with self.accounts.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = self._row(db, auth, sid, False)
            if row['sender_id'] != auth['user_id']:
                raise AccessError('只有发送者可以撤回分享。', 403)
            db.execute("UPDATE friend_shares SET revoked=1,reason='发送者已撤回' WHERE id=?", (sid,))
        self.accounts.audit(auth, 'friends/revoke', sid)
        return {'message': '已撤回分享，已保存的独立副本会保留。'}

    def import_payload(self, auth, sid):
        with self.accounts.db() as db:
            row = self._row(db, auth, sid)
            if row['recipient_id'] != auth['user_id']:
                raise AccessError('只有接收者可以保存这份分享。', 403)
            if row['kind'] == 'public':
                return self.community.import_payload(auth, row['publication_id'])
            pack = json.loads((self.root/sid/'snapshot.json').read_text(encoding='utf-8'))
            name = self.community._profile(db, 'p'+row['sender_id'])['name']
            for i, doc in enumerate(pack['documents']):
                doc['metadata'].update(source_type='shared', source_name=name,
                    shared_key=hashlib.sha256(('friend:'+sid+':'+str(i)).encode()).hexdigest())
            pack['images'] = {p.name: base64.b64encode(p.read_bytes()).decode() for p in (self.root/sid).iterdir() if IMAGE.fullmatch(p.name)}
            return pack
