import base64
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from http.server import ThreadingHTTPServer

import pytest
from webui.accounts import Accounts,AccessError
from webui.community import Community
from webui.collaboration import make_handler
from tests.test_collaboration import Client,NoWorkers


@pytest.fixture
def setup(tmp_path):
    accounts=Accounts(tmp_path)
    social=Community(accounts)
    def user(name):
        return accounts.authenticate(accounts.register(name,'test-password-123',name))
    return accounts,social,user('alice'),user('bobby'),user('carol')


def payload():
    name='shared_'+'a'*64+'.png'
    return {'documents':[{'metadata':{'title':'精选笔记','category':'面试','author':'原作者','url':'https://www.xiaohongshu.com/explore/example','private':'hidden','original_path':'secret'},
                          'body':'## 正文\n精选的面试资料\n![图](../../images/'+name+')'}],
            'images':{name:base64.b64encode(b'fixture-image').decode()}}


def publish(social,auth,title='面试知识库'):
    return social.publish(auth,payload(),title,'结构化复习资料',['面试','学习'])


def test_publication_is_explicit_snapshot_and_hides_private_paths(setup):
    accounts,social,a,b,c=setup
    assert social.feed(b)['total']==0
    pack=payload()
    release=social.publish(a,pack,'面试知识库','介绍',['面试'])
    pack['documents'][0]['body']='私有资料已经改变'
    public=social.detail(b,release['id'])
    assert '精选的面试资料' in public['documents'][0]['body']
    assert '/api/community/image?id=' in public['documents'][0]['body']
    assert not any(x in json.dumps(public) for x in ('original_path','secret','workspace_root','shared_key'))
    assert social.feed(b,query='面试')['total']==1
    assert social.feed(b,query='%')['total']==0
    assert social.feed(b,kind='team')['total']==0
    assert social.profile(b,'p'+a['user_id'])['publications']==1
    data,mime=social.image(release['id'],next(iter(pack['images'])))
    assert data==b'fixture-image' and mime=='image/png'


def test_unique_likes_follow_shares_and_counts_are_live(setup):
    accounts,social,a,b,c=setup
    release=publish(social,a);pid=release['id'];profile='p'+a['user_id']
    for _ in range(2):
        assert social.react(b,pid,True)['likes']==1
        assert social.react(b,pid,share=True)['shares']==1
        assert social.follow(b,profile,True)['followers']==1
    assert social.profile(c,profile)['likes']==1
    assert social.feed(b,sort='following')['total']==1
    assert social.connections(c,profile)['items'][0]['id']=='p'+b['user_id']
    assert social.connections(b,'p'+b['user_id'],'following')['items'][0]['id']==profile
    social.react(b,pid,False);social.follow(b,profile,False)
    assert social.profile(c,profile)['likes']==0
    assert social.profile(c,profile)['followers']==0
    assert social.feed(b,sort='following')['total']==0
    with pytest.raises(AccessError):
        social.follow(a,profile,True)


def test_concurrent_repeated_like_is_one_person(setup):
    _,social,a,b,c=setup
    release=publish(social,a)
    with ThreadPoolExecutor(max_workers=5) as pool:
        list(pool.map(lambda _:social.react(b,release['id'],True),range(12)))
    assert social.detail(c,release['id'])['likes']==1


def test_withdraw_closes_detail_images_import_and_stats_then_restore(setup):
    _,social,a,b,c=setup
    release=publish(social,a);pid=release['id']
    social.react(b,pid,True)
    with pytest.raises(AccessError) as error:
        social.manage(b,pid,visible=False)
    assert error.value.status==403
    social.manage(a,pid,visible=False)
    assert social.feed(b)['total']==0
    assert social.profile(b,'p'+a['user_id'])['likes']==0
    for action in (lambda:social.detail(b,pid),lambda:social.image(pid,next(iter(payload()['images']))),lambda:social.import_payload(b,pid),lambda:social.react(b,pid,True)):
        with pytest.raises(AccessError) as error:
            action()
        assert error.value.status==404
    assert social.feed(a,mine=True)['items'][0]['visible'] is False
    social.manage(a,pid,'新标题','新介绍',['新标签'])
    social.manage(a,pid,visible=True)
    assert social.detail(b,pid)['title']=='新标题'
    assert social.profile(b,'p'+a['user_id'])['likes']==1


def test_team_publication_requires_current_owner_and_follows_team(setup):
    accounts,social,a,b,c=setup
    wid=accounts.create_team(a,'协作团队')['workspace']['id']
    code=accounts.invite(a,wid,'editor','bobby')['code'];accounts.accept(b,code)
    a={**a,'workspace':wid}
    b={**b,'workspace':wid}
    with pytest.raises(AccessError) as error:
        publish(social,b)
    assert error.value.status==403
    release=publish(social,a)
    assert release['publisher']['id']==wid and release['publisher']['kind']=='team'
    assert social.profile(c,wid)['publications']==1
    assert social.follow(c,wid,True)['followers']==1
    accounts.manage_member(a,wid,b['user_id'],'transfer')
    with pytest.raises(AccessError):
        social.manage(a,release['id'],visible=False)
    assert social.feed(b,mine=True)['total']==1
    social.manage(b,release['id'],visible=False)


def test_import_has_only_published_documents_and_shared_assets(setup,tmp_path):
    from webui.kb_manager import KnowledgeBaseManager
    from webui.team_sharing import receive
    _,social,a,b,c=setup
    release=publish(social,a)
    pack=social.import_payload(b,release['id'])
    assert 'private' not in pack['documents'][0]['metadata']
    manager=KnowledgeBaseManager(tmp_path/'destination',embed=lambda t:[1.,2.,3.])
    assert receive(manager,pack)['created']==1
    assert receive(manager,social.import_payload(b,release['id']))['skipped']==1
    assert manager.listing()['total']==1
    social.manage(a,release['id'],visible=False)
    assert manager.listing()['total']==1


def test_profile_edit_and_input_validation(setup):
    _,social,a,b,c=setup
    edited=social.edit_profile(a,'新名字','我的介绍')
    assert edited['name']=='新名字' and edited['bio']=='我的介绍'
    for operation in (lambda:social.publish(a,payload(),'','',[]),lambda:social.publish(a,payload(),'名称','',['x']*9),lambda:social.image('../outside','bad.png'),lambda:social.profile(b,'../private'),lambda:social.react(b,'a'*32,liked='yes'),lambda:social.follow(b,'p'+a['user_id'],'yes')):
        with pytest.raises(AccessError):
            operation()


def test_feed_pagination_search_and_profile_privacy(setup):
    _,social,a,b,c=setup
    for i in range(14):
        publish(social,a,'资料'+str(i))
    assert len(social.feed(b)['items'])==12
    assert len(social.feed(b,page=2)['items'])==2
    assert social.feed(b,profile='p'+c['user_id'])['total']==0
    assert social.feed(c,mine=True)['total']==0
    assert social.feed(b,query='资料1')['total']==5


def test_http_community_rechecks_auth_csrf_and_management(tmp_path):
    (tmp_path/'webui').mkdir();(tmp_path/'webui/index.html').write_text('test')
    accounts=Accounts(tmp_path);social=Community(accounts)
    app=ThreadingHTTPServer(('127.0.0.1',0),make_handler(tmp_path,accounts,NoWorkers()))
    threading.Thread(target=app.serve_forever,daemon=True).start()
    try:
        url='http://127.0.0.1:'+str(app.server_port);a,b,anon=Client(url),Client(url),Client(url)
        assert anon.request('/api/community/feed')[0]==401
        a.register('alice');b.register('bobby')
        auth=accounts.authenticate(accounts.login('alice','password123'))
        release=publish(social,auth);pid=release['id']
        assert b.request('/api/community/publication?id='+pid)[0]==200
        assert b.request('/api/community/like',{'id':pid,'liked':True},{'X-CSRF-Token':'bad'})[0]==403
        assert b.request('/api/community/like',{'id':pid,'liked':True})[1]['likes']==1
        assert b.request('/api/community/visibility',{'id':pid,'visible':False})[0]==403
        assert a.request('/api/community/visibility',{'id':pid,'visible':False})[0]==200
        assert b.request('/api/community/publication?id='+pid)[0]==404
        assert b.request('/output/collaboration/publications/'+pid+'/snapshot.json')[0]==404
        assert b.request('/api/community/image?id='+pid+'&name='+next(iter(payload()['images'])))[0]==404
    finally:
        app.shutdown();app.server_close()
