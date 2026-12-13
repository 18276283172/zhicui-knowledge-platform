"""Private, evidence-linked study decks and explicit, versioned review scheduling."""
from contextlib import closing
import hashlib
import json
import re
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone

from webui.ai_studio import RULES, text
from src.kb_agent.evidence import citation_info

CHINA = timezone(timedelta(hours=8))
INTERVALS = (1, 3, 7, 14, 30, 60)


class LearningCards:
    def __init__(self, studio, clock=None):
        self.studio = studio
        self.root = studio.manager.project_root / 'output/learning_cards'
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.lock = threading.RLock()
        self.active = set()
        self.initialized = False

    @staticmethod
    def identity(value):
        if not isinstance(value, str) or not re.fullmatch('[a-f0-9]{32}', value):
            raise ValueError('记录或用户编号无效。')
        return value

    def _db(self):
        # Refuse links before opening a database containing private learning data.
        path = self.root / 'cards.sqlite3'
        if any(p.is_symlink() for p in (path, self.root, *self.root.parents)):
            raise ValueError('学习记录目录无效。')
        self.root.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(path, timeout=10)
        db.execute('CREATE TABLE IF NOT EXISTS decks (actor TEXT, id TEXT, body TEXT, PRIMARY KEY(actor,id))')
        db.execute('CREATE TABLE IF NOT EXISTS reviews (actor TEXT, deck TEXT, card TEXT, time TEXT, grade TEXT)')
        db.execute('CREATE INDEX IF NOT EXISTS review_actor_time ON reviews(actor,time)')
        if not self.initialized:
            for actor, identity, body in db.execute('SELECT actor,id,body FROM decks').fetchall():
                item = json.loads(body)
                if item['status'] == 'running':
                    item.update(status='failed', error='服务重启中断了生成，请重新创建；系统没有自动重试。')
                    db.execute('UPDATE decks SET body=? WHERE actor=? AND id=?', (json.dumps(item, ensure_ascii=False), actor, identity))
            db.commit()
            self.initialized = True
        return db

    def _get(self, db, actor, identity):
        self.identity(actor); self.identity(identity)
        row = db.execute('SELECT body FROM decks WHERE actor=? AND id=?', (actor, identity)).fetchone()
        if not row:
            raise ValueError('卡片集不存在或已删除。')
        return json.loads(row[0])

    @staticmethod
    def _save(db, actor, deck):
        db.execute('INSERT OR REPLACE INTO decks VALUES (?,?,?)',
                   (actor, deck['id'], json.dumps(deck, ensure_ascii=False)))

    @staticmethod
    def version(deck, version):
        if type(version) is not int or version != deck['version']:
            raise RuntimeError('卡片集已更新，请刷新后再操作。')

    def get(self, actor, identity=None):
        self.identity(actor)
        with self.lock, closing(self._db()) as db, db:
            if identity:
                return self._get(db, actor, identity)
            decks = [json.loads(r[0]) for r in db.execute('SELECT body FROM decks WHERE actor=?', (actor,))]
            current = self.clock()
            today = current.astimezone(CHINA).date()
            days = {datetime.fromisoformat(r[0]).date() for r in db.execute(
                "SELECT DISTINCT date(time,'+8 hours') FROM reviews WHERE actor=?", (actor,))}
            start = datetime.combine(today,datetime.min.time(),tzinfo=CHINA).astimezone(timezone.utc)
            today_counts = db.execute('SELECT COUNT(*),COUNT(DISTINCT card) FROM reviews WHERE actor=? AND time>=? AND time<?',
                                      (actor,start.isoformat(),(start+timedelta(days=1)).isoformat())).fetchone()
            streak = 0
            day = today if today in days else today - timedelta(days=1)
            while day in days:
                streak += 1; day -= timedelta(days=1)
            cards = [dict(c, deck_id=d['id'], deck_title=d['title'], deck_version=d['version'])
                     for d in decks if d['status'] == 'ready' for c in d['cards']]
            due = sorted([c for c in cards if not c['suspended'] and datetime.fromisoformat(c['due_at']) <= current], key=lambda c:c['due_at'])
            upcoming=[]
            for offset in range(7):
                date=today+timedelta(days=offset)
                count=sum(not c['suspended'] and
                          (datetime.fromisoformat(c['due_at']).astimezone(CHINA).date()<=date if offset==0 else
                           datetime.fromisoformat(c['due_at']).astimezone(CHINA).date()==date) for c in cards)
                upcoming.append({'date':date.isoformat(),'count':count})
            items = [{k:d[k] for k in ('id','title','status','version','created_at','error','origin')}
                     | {'count':len(d['cards']), 'due':sum(c['deck_id']==d['id'] for c in due)} for d in decks]
            return {'items':sorted(items, key=lambda d:d['created_at'], reverse=True), 'due':due, 'upcoming':upcoming,
                    'stats':{'total':len(cards), 'due':len(due), 'reviewed_today':today_counts[1],
                             'reviews_today':today_counts[0], 'streak':streak},
                    'schedule':'忘记：10分钟；困难：1天；掌握：1→3→7→14→30→60天；熟练：跳一级。北京时间统计复习日。'}

    def generate(self, actor, params):
        self.identity(actor)
        title = text(params.get('title'), '学习主题', 100)
        count = params.get('count', 6)
        if type(count) is not int or not 3 <= count <= 12:
            raise ValueError('每次生成3–12张卡片。')
        with self.lock:
            with closing(self._db()) as db, db:
                if actor in self.active or len(self.active) >= 2:
                    raise RuntimeError('已有卡片正在生成，或当前工作区繁忙，请稍后再试。')
                if db.execute('SELECT COUNT(*) FROM decks WHERE actor=?', (actor,)).fetchone()[0] >= 60:
                    raise RuntimeError('最多保存60组卡片，请先删除不需要的卡片集。')
            origin = '知识库资料'
            gaps = []
            if params.get('interview_id'):
                interview = self.studio.get(actor, 'interview', params['interview_id'])
                gaps = list(dict.fromkeys(g for r in interview['rounds'] for g in r.get('evaluation', {}).get('gaps', [])))[:12]
                if not gaps:
                    raise ValueError('这场面试还没有点评出的薄弱点，请先完成至少一轮回答。')
                sources = interview['sources']
                origin = '面试薄弱点'
            else:
                sources = self.studio._sources(title, params.get('documents'))
            if not sources:
                raise ValueError('需要有知识库来源的资料或面试记录，才能生成可溯源卡片。')
            if not self.studio.config().api_key:
                raise ValueError('请先配置模型 API Key。')
            deck = {'id':uuid.uuid4().hex, 'title':title, 'origin':origin, 'sources':sources,
                    'created_at':self.clock().isoformat(), 'version':1, 'status':'running', 'error':'', 'cards':[]}
            with closing(self._db()) as db, db:
                self._save(db, actor, deck)
            self.active.add(actor)
            initial = json.loads(json.dumps(deck))
            def run():
                try:
                    prompt = (f'学习主题：{title}。针对资料生成恰好{count}张简洁问答复习卡片。'
                              '每张只考查一个知识点，问题不超过300字，答案以50–150字为宜，最多1200字。'
                              '仅根据提供的来源，不能编造资料外的事实。每张卡的source_ids必须是实际支持答案的整数引用编号；'
                              '答案有依据即可，不要添加不在来源中的引文。资料不足时宁可生成较少卡片。'
                              '只返回JSON：{"cards":[{"question":"问题","answer":"答案","source_ids":[1]}]}。'
                              + ('优先围绕这些面试薄弱点：'+json.dumps(gaps,ensure_ascii=False) if gaps else '')
                              + '\n资料：\n' + self.studio.context(sources))
                    result = self.studio.complete([{'role':'system','content':RULES}, {'role':'user','content':prompt}])
                    values = result.get('cards')
                    if not isinstance(values, list) or not 1 <= len(values) <= count:
                        raise ValueError('生成的卡片数量无效。')
                    valid = {s['citation_id']:s for s in sources}
                    unique = set()
                    for value in values:
                        question = text(value.get('question'), '卡片问题', 300)
                        answer = text(value.get('answer'), '卡片答案', 1200)
                        ids = value.get('source_ids')
                        if not isinstance(ids, list) or not ids or len(ids)>12 or any(type(i) is not int or i not in valid for i in ids):
                            raise ValueError('卡片缺少有效来源。')
                        # Explicit IDs are required; reject invented inline citations as well.
                        if citation_info(answer,[dict(valid[i]) for i in ids])['unknown_ids']:
                            raise ValueError('答案含无法核对的引用。')
                        fingerprint = hashlib.sha256((re.sub(r'\W','',question).casefold() +
                            json.dumps(sorted((valid[i]['document_id'],valid[i]['revision']) for i in set(ids)))).encode()).hexdigest()
                        if fingerprint in unique:
                            continue
                        unique.add(fingerprint)
                        deck['cards'].append({'id':uuid.uuid4().hex, 'question':question, 'answer':answer,
                                              'source_ids':sorted(set(ids)), 'fingerprint':fingerprint,
                                              'due_at':self.clock().isoformat(), 'step':0, 'reviews':0,
                                              'lapses':0, 'suspended':False})
                    deck['status'] = 'preview'
                except Exception:
                    deck.update(status='failed', cards=[], error='生成未完成：请检查模型配置、网络或资料内容后重新创建。系统未自动重试。')
                finally:
                    with self.lock:
                        try:
                            with closing(self._db()) as db, db:self._save(db, actor, deck)
                        finally:self.active.discard(actor)
            try:
                threading.Thread(target=run,daemon=True,name='learning-cards').start()
            except Exception:
                self.active.discard(actor)
                deck.update(status='failed',error='任务无法启动，请重新创建。')
                with closing(self._db()) as db, db:self._save(db,actor,deck)
                raise RuntimeError(deck['error'])
            return initial

    def mutate(self, actor, action, params):
        self.identity(actor)
        with self.lock, closing(self._db()) as db, db:
            deck = self._get(db, actor, params.get('id'))
            self.version(deck, params.get('version'))
            if deck['status'] == 'running':
                raise RuntimeError('卡片正在生成，请稍后操作。')
            if action == 'delete':
                db.execute('DELETE FROM reviews WHERE actor=? AND deck=?', (actor, deck['id']))
                db.execute('DELETE FROM decks WHERE actor=? AND id=?', (actor, deck['id']))
                return {'deleted':True}
            if action == 'confirm':
                if deck['status'] != 'preview':
                    raise RuntimeError('请先生成并预览卡片。')
                ids = params.get('cards')
                if not isinstance(ids,list) or not ids or any(not isinstance(i,str) for i in ids) or len(ids)!=len(set(ids)) or not set(ids)<={c['id'] for c in deck['cards']}:
                    raise ValueError('请选择有效的待加入卡片。')
                chosen = [c for c in deck['cards'] if c['id'] in ids]
                sources = [s for s in deck['sources'] if any(s['citation_id'] in c['source_ids'] for c in chosen)]
                # A source changed after preview must be reviewed again before accepting cards.
                manager=self.studio.manager
                if not manager.lock.acquire(blocking=False):
                    raise RuntimeError('知识库正在更新，请稍后再试。')
                try:
                    for source in sources:
                        if manager._read(manager._path(source['document_id']))['revision'] != source['revision']:
                            raise RuntimeError('资料已变化，请使用最新资料重新生成卡片。')
                finally:manager.lock.release()
                existing = {c['fingerprint'] for row in db.execute('SELECT body FROM decks WHERE actor=?', (actor,))
                            for d in [json.loads(row[0])] if d['status']=='ready' for c in d['cards']}
                deck['cards'] = [c for c in chosen if c['fingerprint'] not in existing]
                if not deck['cards']:
                    raise RuntimeError('这些卡片已在复习列表中，无需重复加入。')
                deck['sources'] = sources
                deck.update(status='ready', skipped_duplicates=len(chosen)-len(deck['cards']))
            elif action in ('review','edit','suspend'):
                if deck['status'] != 'ready':
                    raise RuntimeError('请先确认加入复习。')
                card = next((c for c in deck['cards'] if c['id']==params.get('card')), None)
                if card is None:
                    raise ValueError('卡片不存在。')
                if action == 'review':
                    grade = params.get('grade')
                    if grade not in ('again','hard','good','easy'):
                        raise ValueError('请选择有效的掌握程度。')
                    current = self.clock()
                    if card['suspended'] or datetime.fromisoformat(card['due_at']) > current:
                        raise RuntimeError('这张卡尚未到复习时间，或已暂停。')
                    if grade=='again':
                        card['step']=0;card['lapses']+=1;delay=timedelta(minutes=10)
                    elif grade=='hard':
                        card['step']=0;delay=timedelta(days=1)
                    else:
                        index=min(card['step']+(1 if grade=='easy' else 0),len(INTERVALS)-1)
                        delay=timedelta(days=INTERVALS[index]);card['step']=min(index+1,len(INTERVALS)-1)
                    card['due_at']=(current+delay).isoformat();card['reviews']+=1
                    db.execute('INSERT INTO reviews VALUES(?,?,?,?,?)', (actor,deck['id'],card['id'],current.isoformat(),grade))
                elif action == 'edit':
                    card['question']=text(params.get('question'),'卡片问题',300)
                    card['answer']=text(params.get('answer'),'卡片答案',1200)
                    card['edited']=True
                else:
                    if type(params.get('suspended')) is not bool:
                        raise ValueError('暂停状态无效。')
                    card['suspended']=params['suspended']
            else:
                raise ValueError('操作不存在。')
            deck['version']+=1
            self._save(db,actor,deck)
            return deck

    def export(self, actor, identity):
        deck=self.get(actor,identity)
        lines=['# '+deck['title'],'','AI 生成的学习材料，请结合原文核对。'+('（尚未确认加入复习）' if deck['status']=='preview' else ''),'']
        for i,c in enumerate(deck['cards'],1):
            lines += [f'## {i}. {c["question"]}', '',c['answer'], '', '来源编号：'+', '.join(str(v) for v in c['source_ids']),
                      '个人编辑：'+('是' if c.get('edited') else '否'), '']
        lines+=['## 原文依据','']
        for source in deck['sources']:
            lines += [f'[{source["citation_id"]}] {source["title"]} · {source["section"]}',
                      source['excerpt'], '资料版本：'+source['revision'], '']
        return {'data':'\n'.join(lines).encode('utf-8'),'mime':'text/markdown; charset=utf-8','filename':'学习卡片.md','documents':len(deck['cards']),'images':0,'missing_images':0}
