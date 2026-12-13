import base64
import json
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
import threading

import pytest

from webui.accounts import Accounts, AccessError
from webui.community import Community
from webui.collaboration import make_handler
from tests.test_collaboration import Client, NoWorkers


@pytest.fixture
def setup(tmp_path):
    accounts=Accounts(tmp_path)
    community=Community(accounts)
    people=[accounts.authenticate(accounts.register(name,'test-password-123',name)) for name in ('alice','bobby','carol')]
    return accounts,community,*people


def pack(text='第一版',image='a'):
    name='shared_'+image*64+'.png'
    return {'documents':[{'metadata':{'title':'面经复习资料'},'body':text+'\n![图](../../images/'+name+')'}],
            'images':{name:base64.b64encode(image.encode()).decode()}}


def release(c,a):
    return c.publish(a,pack(),'面经精选','面试复习',['面经'])['id']


def test_subscribe_idempotent_private_and_no_historical_push(setup):
    _,c,a,b,d=setup;pid=release(c,a)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results=list(pool.map(lambda _:c.subscribe(b,pid,True),range(8)))
    assert all(r['subscribers']==1 for r in results)
    assert c.detail(b,pid)['subscribed'] and not c.detail(d,pid)['subscribed']
    assert c.subscriptions(b)['total']==1 and c.subscriptions(d)['total']==0
    assert c.notification_count(b)['unread']==0
    with pytest.raises(AccessError):c.subscribe(a,pid,True)
    with pytest.raises(AccessError):c.subscribe(b,pid,'yes')


def test_explicit_version_update_notifies_once_and_serves_new_snapshot(setup):
    _,c,a,b,d=setup;pid=release(c,a);c.subscribe(b,pid,True)
    c.manage(a,pid,'新介绍标题','修改介绍',[])
    assert c.notification_count(b)['unread']==0
    result=c.update_release(a,pid,1,pack('第二版','b'),'新增项目经验')
    assert result['version']==2 and not result['unchanged']
    assert '第二版' in c.detail(b,pid)['documents'][0]['body']
    assert c.image(pid,'shared_'+'b'*64+'.png')[0]==b'b'
    assert 'shared_'+'b'*64+'.png' in c.import_payload(b,pid)['images']
    assert c.notifications(b)['items'][0]['summary']=='新增项目经验'
    assert c.notification_count(b)=={'unread':1}
    assert c.notification_count(a)==c.notification_count(d)=={'unread':0}
    duplicate=c.update_release(a,pid,2,pack('第二版','b'))
    assert duplicate['version']==2 and duplicate['unchanged']
    assert c.notifications(b)['total']==1
    assert len(list((c.root/pid).glob('v_*')))==1
    with pytest.raises(AccessError) as e:c.update_release(a,pid,1,pack('第三版'))
    assert e.value.status==409
    # A late subscriber is only notified for later releases.
    c.subscribe(d,pid,True)
    assert c.notifications(d)['total']==0
    c.update_release(a,pid,2,pack('第三版'))
    assert c.notifications(d)['items'][0]['version']==3


def test_unchanged_legacy_release_and_private_edits_do_not_publish(setup):
    _,c,a,b,d=setup;pid=release(c,a);c.subscribe(b,pid,True)
    result=c.update_release(a,pid,1,pack())
    assert result['unchanged'] and result['version']==1
    assert not list((c.root/pid).glob('v_*'))
    assert c.notification_count(b)['unread']==0
    c.update_release(a,pid,1,pack('改版'))
    restored=Community(c.accounts)
    assert restored.detail(b,pid)['version']==2
    assert '改版' in restored.detail(b,pid)['documents'][0]['body']
    assert restored.notification_count(b)['unread']==1


def test_read_ownership_cancel_and_resubscribe(setup):
    _,c,a,b,d=setup;pid=release(c,a);c.subscribe(b,pid,True)
    c.update_release(a,pid,1,pack('第二版'))
    nid=c.notifications(b)['items'][0]['id']
    with pytest.raises(AccessError) as e:c.read_notifications(d,nid)
    assert e.value.status==404
    assert c.notification_count(b)['unread']==1
    assert c.read_notifications(b,nid)['unread']==0
    assert c.read_notifications(b,nid)['unread']==0
    c.update_release(a,pid,2,pack('第三版'))
    c.subscribe(b,pid,False)
    assert c.notification_count(b)['unread']==0 and c.subscriptions(b)['total']==0
    c.update_release(a,pid,3,pack('第四版'))
    assert c.notifications(b)['total']==2
    c.subscribe(b,pid,True)
    assert c.notification_count(b)['unread']==0
    c.update_release(a,pid,4,pack('第五版'))
    assert c.notifications(b,unread=True)['total']==1
    assert c.read_notifications(b,all_read=True)['unread']==0


def test_withdrawn_content_hidden_and_cancel_allowed(setup):
    _,c,a,b,d=setup;pid=release(c,a);c.subscribe(b,pid,True)
    c.update_release(a,pid,1,pack('第二版'),'不公开的说明')
    c.manage(a,pid,visible=False)
    assert c.notification_count(b)['unread']==0
    item=c.notifications(b)['items'][0]
    assert not item['available'] and '不公开的说明' not in json.dumps(item,ensure_ascii=False)
    assert c.subscriptions(b)['items'][0]['title']=='知识库已撤回'
    with pytest.raises(AccessError):c.subscribe(d,pid,True)
    with pytest.raises(AccessError):c.image(pid,'shared_'+'a'*64+'.png')
    with pytest.raises(AccessError):c.update_release(a,pid,2,pack('第三版'))
    c.manage(a,pid,visible=True)
    assert c.notification_count(b)['unread']==1
    c.subscribe(b,pid,False)
    c.manage(a,pid,visible=False)
    assert not c.subscribe(b,pid,False)['subscribed']


def test_team_owner_scope_rechecked_and_viewer_can_subscribe(setup):
    accounts,c,a,b,d=setup
    wid=accounts.create_team(a,'研究组')['workspace']['id']
    invite=accounts.invite(a,wid,'viewer','bobby')['code'];accounts.accept(b,invite)
    accounts.switch(a,wid);a=accounts.authenticate(accounts.login('alice','test-password-123'));accounts.switch(a,wid)
    a={**a,'workspace':wid,'scope':accounts.state(a)['workspace']}
    pid=release(c,a)
    b={**b,'workspace':wid}
    assert c.subscribe(b,pid,True)['subscribed']
    with pytest.raises(AccessError) as e:c.update_release(b,pid,1,pack('越权'))
    assert e.value.status==403
    wrong={**a,'workspace':'p'+a['user_id']}
    with pytest.raises(AccessError) as e:c.update_release(wrong,pid,1,pack('错误工作区'))
    assert e.value.status==403
    c.update_release(a,pid,1,pack('团队第二版'))
    assert c.notification_count(b)['unread']==1


def test_concurrent_release_optimistic_lock_one_event(setup):
    _,c,a,b,d=setup;pid=release(c,a);c.subscribe(b,pid,True)
    def attempt(i):
        try:return c.update_release(a,pid,1,pack('版本'+str(i)))['version']
        except AccessError as e:return e.status
    with ThreadPoolExecutor(max_workers=3) as pool:outcomes=list(pool.map(attempt,range(3)))
    assert outcomes.count(2)==1 and outcomes.count(409)==2
    assert c.notifications(b)['total']==1
    assert len(list((c.root/pid).glob('v_*')))==1


def test_failed_file_write_keeps_previous_release_and_no_notification(setup,monkeypatch):
    from pathlib import Path
    _,c,a,b,d=setup;pid=release(c,a);c.subscribe(b,pid,True)
    write=Path.write_text
    def fail(path,*args,**kwargs):
        if path.name=='snapshot.json' and path.parent.name.startswith('v_'):
            raise OSError('isolated disk write failure')
        return write(path,*args,**kwargs)
    monkeypatch.setattr(Path,'write_text',fail)
    with pytest.raises(OSError):c.update_release(a,pid,1,pack('第二版'))
    assert c.detail(b,pid)['version']==1
    assert '第一版' in c.detail(b,pid)['documents'][0]['body']
    assert c.notification_count(b)['unread']==0
    assert not list((c.root/pid).glob('v_*'))


def test_legacy_schema_migration_preserves_publication_and_snapshot(setup):
    accounts,c,a,b,d=setup;pid=release(c,a)
    before=(c.root/pid/'snapshot.json').read_bytes()
    with accounts.db() as db:
        rows=[tuple(r) for r in db.execute('SELECT * FROM publications')]
        for table in ('publication_notifications','publication_subscriptions','publication_releases'):
            db.execute('DROP TABLE '+table)
    migrated=Community(accounts)
    with accounts.db() as db:
        assert [tuple(r) for r in db.execute('SELECT * FROM publications')]==rows
    assert (c.root/pid/'snapshot.json').read_bytes()==before
    assert migrated.detail(b,pid)['version']==1
    migrated.subscribe(b,pid,True);migrated.update_release(a,pid,1,pack('更新后'))
    assert migrated.notification_count(b)['unread']==1


def test_notification_retention_and_version_limit(setup):
    accounts,c,a,b,d=setup;pid=release(c,a);c.subscribe(b,pid,True)
    with accounts.db() as db:
        db.executemany('INSERT INTO publication_notifications(user_id,publication_id,version,summary,created) VALUES(?,?,?,?,?)',[(b['user_id'],pid,1000+i,'历史更新',i) for i in range(500)])
    c.update_release(a,pid,1,pack('第二版'))
    assert c.notifications(b)['total']==500
    assert c.notifications(b)['items'][0]['version']==2
    with accounts.db() as db:db.execute('UPDATE publication_releases SET version=50 WHERE publication_id=?',(pid,))
    with pytest.raises(AccessError,match='50个版本'):c.update_release(a,pid,50,pack('超限'))


def test_http_auth_csrf_and_notification_isolation(tmp_path):
    (tmp_path/'webui').mkdir();(tmp_path/'webui/index.html').write_text('test')
    accounts=Accounts(tmp_path);c=Community(accounts)
    server=ThreadingHTTPServer(('127.0.0.1',0),make_handler(tmp_path,accounts,NoWorkers()))
    threading.Thread(target=server.serve_forever,daemon=True).start()
    try:
        base='http://127.0.0.1:'+str(server.server_port)
        a,b,d=Client(base),Client(base),Client(base)
        assert a.request('/api/community/notifications')[0]==401
        a.register('alice');b.register('bobby');d.register('carol')
        auth=accounts.authenticate(accounts.login('alice','password123'));pid=release(c,auth)
        assert b.request('/api/community/subscribe',{'id':pid,'subscribed':True},{'X-CSRF-Token':'wrong'})[0]==403
        assert b.request('/api/community/subscribe',{'id':pid,'subscribed':True})[0]==200
        assert b.request('/api/community/subscriptions')[1]['total']==1
        assert d.request('/api/community/subscriptions?user_id='+auth['user_id'])[1]['total']==0
        c.update_release(auth,pid,1,pack('第二版'))
        nid=b.request('/api/community/notifications')[1]['items'][0]['id']
        assert d.request('/api/community/notification-read',{'id':nid})[0]==404
        assert b.request('/api/community/notification-count')[1]['unread']==1
        assert b.request('/api/community/notification-read',{'id':nid})[1]['unread']==0
        # Before exporting any data, unauthorized updates are rejected by the gateway.
        assert b.request('/api/community/release-update',{'id':pid,'version':2,'documents':[]})[0]==403
        assert a.request('/api/community/release-update',{'id':pid,'version':1,'documents':[]})[0]==409
    finally:
        server.shutdown();server.server_close()
