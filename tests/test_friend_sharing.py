import json
import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer

import pytest

from webui.accounts import Accounts, AccessError
from webui.community import Community
from webui.friend_sharing import FriendSharing
from webui.collaboration import make_handler
from tests.test_community import payload, publish
from tests.test_collaboration import Client, NoWorkers


@pytest.fixture
def setup(tmp_path):
    accounts=Accounts(tmp_path); community=Community(accounts); friends=FriendSharing(community)
    users=[accounts.authenticate(accounts.register(n,'test-password-123',n)) for n in ('alice','bobby','carol')]
    return accounts,community,friends,*users


def connect(community,a,b):
    community.follow(a,'p'+b['user_id'],True)
    community.follow(b,'p'+a['user_id'],True)


def send(friends,a,b,**kwargs):
    return friends.send(a,'p'+b['user_id'],'好友专享','一起学习',payload=payload(),**kwargs)


def test_single_follow_self_and_team_are_not_friends(setup):
    accounts,c,f,a,b,d=setup
    for recipient in (a,b):
        with pytest.raises(AccessError): send(f,a,recipient)
    c.follow(a,'p'+b['user_id'],True)
    assert c.profile(a,'p'+b['user_id'])['following']
    assert not c.profile(a,'p'+b['user_id'])['mutual']
    assert c.profile(b,'p'+a['user_id'])['follows_you']
    with pytest.raises(AccessError) as error: send(f,a,b)
    assert error.value.status==403
    connect(c,a,b)
    assert c.profile(a,'p'+b['user_id'])['mutual']
    assert f.people(a,friends=True)['total']==1
    wid=accounts.create_team(a,'团队')['workspace']['id']
    c.follow(b,wid,True)
    with pytest.raises(AccessError): f.validate_send(a,wid,'分享')


def test_selected_snapshot_private_inbox_images_read_and_revoke(setup):
    accounts,c,f,a,b,d=setup;connect(c,a,b)
    shared=send(f,a,b);sid=shared['id']
    assert c.feed(b)['total']==0
    assert f.inbox(b)['total']==1 and f.inbox(d)['total']==0
    assert f.inbox(a,sent=True)['total']==1
    assert f.unread(b)=={'unread':1}
    detail=f.detail(b,sid)
    assert '精选的面试资料' in detail['documents'][0]['body']
    assert '/api/community/friend-image?' in detail['documents'][0]['body']
    assert all(s not in json.dumps(detail) for s in ('original_path','secret','shared_key','workspace_root'))
    image=next(iter(payload()['images']))
    assert f.image(b,sid,image)[0]==b'fixture-image'
    assert f.detail(a,sid)['sent']
    for action in (lambda:f.detail(d,sid),lambda:f.image(d,sid,image),lambda:f.import_payload(d,sid),lambda:f.revoke(d,sid)):
        with pytest.raises(AccessError) as error: action()
        assert error.value.status==404
    with pytest.raises(AccessError): f.mark_read(a,sid)
    assert f.mark_read(b,sid)=={'unread':0}
    assert f.inbox(a,sent=True)['items'][0]['read']
    with pytest.raises(AccessError): f.revoke(b,sid)
    f.revoke(a,sid)
    assert not f.inbox(b)['items'][0]['available']
    for action in (lambda:f.detail(b,sid),lambda:f.image(b,sid,image),lambda:f.import_payload(b,sid)):
        with pytest.raises(AccessError) as error: action()
        assert error.value.status==410


def test_cancel_follow_permanently_revokes_old_shares(setup):
    _,c,f,a,b,d=setup;connect(c,a,b);shared=send(f,a,b)
    c.follow(b,'p'+a['user_id'],False)
    assert f.unread(b)['unread']==0
    assert not f.inbox(b)['items'][0]['available']
    connect(c,a,b)
    with pytest.raises(AccessError): f.detail(b,shared['id'])
    fresh=send(f,a,b)
    assert fresh['id']!=shared['id'] and fresh['available']


def test_forward_other_authors_public_release_preserves_attribution_and_dedup(setup):
    _,c,f,a,b,d=setup;connect(c,a,b)
    public=publish(c,d)
    result=f.send(a,'p'+b['user_id'],message='看看这份资料',publication=public['id'])
    assert not (f.root/result['id']).exists()
    detail=f.detail(b,result['id'])
    assert detail['author']['id']=='p'+d['user_id'] and detail['publisher']['id']=='p'+d['user_id']
    assert c.detail(b,public['id'])['shares']==1
    assert f.send(a,'p'+b['user_id'],publication=public['id'])['duplicate']
    assert f.inbox(b)['total']==1
    assert f.import_payload(b,result['id'])==c.import_payload(b,public['id'])
    c.manage(d,public['id'],visible=False)
    assert not f.inbox(b)['items'][0]['available']
    with pytest.raises(AccessError): f.import_payload(b,result['id'])
    assert f.unread(b)['unread']==0
    # Forwarding does not grant management rights over the original.
    with pytest.raises(AccessError): c.manage(a,public['id'],visible=True)


def test_duplicate_concurrent_send_and_import_identity(setup):
    _,c,f,a,b,d=setup;connect(c,a,b)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results=list(pool.map(lambda _:send(f,a,b),range(8)))
    assert len({r['id'] for r in results})==1
    sid=results[0]['id']
    assert f.import_payload(b,sid)==f.import_payload(b,sid)
    with pytest.raises(AccessError): f.import_payload(a,sid)
    assert len(list(f.root.iterdir()))==1


def test_people_literal_search_pagination_no_credentials(setup):
    accounts,c,f,a,b,d=setup
    assert f.people(a,query='%')['total']==0
    assert f.people(a,query='bobb')['items'][0]['id']=='p'+b['user_id']
    assert f.people(a,query='alice')['total']==0
    data=json.dumps(f.people(a))
    assert all(word not in data for word in ('password','phone','token','csrf','root'))
    with pytest.raises(AccessError): f.people(a,page='wrong')
    with pytest.raises(AccessError): f.inbox(a,page='wrong')
    connect(c,a,b)
    assert f.people(a,friends=True)['items'][0]['mutual']


def test_team_private_export_requires_owner_rechecks_after_transfer(setup):
    accounts,c,f,a,b,d=setup;connect(c,a,b)
    wid=accounts.create_team(a,'团队')['workspace']['id']
    code=accounts.invite(a,wid,'editor','bobby')['code'];accounts.accept(b,code)
    aa={**a,'workspace':wid};bb={**b,'workspace':wid}
    with pytest.raises(AccessError) as error: send(f,bb,a)
    assert error.value.status==403
    share=send(f,aa,b)
    assert f.detail(b,share['id'])['available']
    accounts.manage_member(a,wid,b['user_id'],'transfer')
    with pytest.raises(AccessError): f.detail(b,share['id'])
    assert not f.inbox(b)['items'][0]['available']
    # Sender can still withdraw an old outgoing share after losing team ownership.
    assert f.revoke(a,share['id'])['message']


@pytest.mark.parametrize('change',[{'title':''},{'message':'x'*301},{'payload':{'documents':[]}}, {'payload':{'documents':[None]}}])
def test_invalid_input_leaves_no_share_or_files(setup,change):
    _,c,f,a,b,d=setup;connect(c,a,b)
    args={'title':'知识库','message':'','payload':payload()};args.update(change)
    with pytest.raises(AccessError):f.send(a,'p'+b['user_id'],**args)
    assert f.inbox(b)['total']==0 and not list(f.root.iterdir())


def test_rate_limit_persists_in_database(setup):
    accounts,c,f,a,b,d=setup;connect(c,a,b)
    for i in range(20):
        pack=payload();pack['documents'][0]['body']+='\n'+str(i)
        f.send(a,'p'+b['user_id'],'知识库',payload=pack)
    with pytest.raises(AccessError) as error:send(f,a,b)
    assert error.value.status==429


def test_http_auth_csrf_and_mutual_check_before_worker(setup,tmp_path):
    accounts,c,f,a,b,d=setup
    app=ThreadingHTTPServer(('127.0.0.1',0),make_handler(tmp_path,accounts,NoWorkers()))
    threading.Thread(target=app.serve_forever,daemon=True).start()
    try:
        base='http://127.0.0.1:'+str(app.server_port)
        ca=Client(base);cb=Client(base);cc=Client(base)
        assert ca.request('/api/community/friend-inbox')[0]==401
        ca.state=ca.request('/api/auth/login',{'username':'alice','password':'test-password-123'})[1]
        cb.state=cb.request('/api/auth/login',{'username':'bobby','password':'test-password-123'})[1]
        cc.state=cc.request('/api/auth/login',{'username':'carol','password':'test-password-123'})[1]
        assert ca.request('/api/community/friend-send',{'recipient':'p'+b['user_id'],'title':'私有资料','documents':[]})[0]==403
        connect(c,a,b);public=publish(c,d)
        status,result=ca.request('/api/community/friend-send',{'recipient':'p'+b['user_id'],'publication':public['id']})
        assert status==200
        sid=result['id']
        assert cb.request('/api/community/friend-detail?id='+sid)[0]==200
        assert cc.request('/api/community/friend-detail?id='+sid)[0]==404
        assert cb.request('/api/community/friend-read',{'id':sid},extra={'X-CSRF-Token':'wrong'})[0]==403
        assert cb.request('/api/community/friend-read',{'id':sid})[0]==200
        assert ca.request('/api/community/friend-revoke',{'id':sid})[0]==200
        assert cb.request('/api/community/friend-detail?id='+sid)[0]==410
        assert ca.request('/api/community/people')[0]==200
        assert ca.request('/output/collaboration/friend_shares/'+sid+'/snapshot.json')[0]==404
    finally:
        app.shutdown();app.server_close()
