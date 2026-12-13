import json
import threading
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
from webui.graph_data import GraphDataCache
from webui import server as app


def test_graph_cache_reuses_bytes_until_file_changes(tmp_path):
    path=tmp_path/'graph.json';path.write_bytes(b'{"nodes":[1],"edges":[]}')
    cache=GraphDataCache()
    with patch.object(Path,'read_bytes',autospec=True,side_effect=Path.read_bytes) as read:
        original,etag=cache.get(path)
        assert cache.get(path)==(original,etag)
        assert read.call_count==1
    path.write_bytes(b'{"nodes":[2,3],"edges":[]}')
    updated,new_etag=cache.get(path)
    assert new_etag!=etag and json.loads(updated)['nodes']==[2,3]


def test_missing_graph_is_empty_and_deletion_invalidates_cache(tmp_path):
    path=tmp_path/'graph.json';cache=GraphDataCache()
    empty,empty_etag=cache.get(path)
    assert json.loads(empty)=={'nodes':[],'edges':[]}
    path.write_bytes(b'{"nodes":[1],"edges":[]}')
    assert cache.get(path)[1]!=empty_etag
    path.unlink()
    assert cache.get(path)==(empty,empty_etag)


def test_different_project_graphs_never_share_cached_data(tmp_path):
    one=tmp_path/'one';two=tmp_path/'two'
    one.write_bytes(b'first');two.write_bytes(b'other')
    cache=GraphDataCache()
    assert cache.get(one)[0]==b'first'
    assert cache.get(two)[0]==b'other'


@pytest.fixture
def graph_server(tmp_path):
    root=tmp_path/'output/knowledge_base';root.mkdir(parents=True)
    graph=root/'graph_viz.json';graph.write_text('{"nodes":[{"id":"one"}],"edges":[]}',encoding='utf-8')
    with patch.object(app,'PROJECT_ROOT',tmp_path),patch.object(app,'_GRAPH_DATA',GraphDataCache()):
        http=app.AppServer(('127.0.0.1',0),app.APIHandler)
        thread=threading.Thread(target=http.serve_forever,daemon=True);thread.start()
        try:yield f'http://127.0.0.1:{http.server_port}',graph
        finally:http.shutdown();http.server_close();thread.join(2)


def test_graph_http_304_and_update_version(graph_server):
    base,path=graph_server
    with urlopen(base+'/graph_viz.json') as response:
        etag=response.headers['ETag'];assert json.load(response)['nodes'][0]['id']=='one'
        assert response.headers['Cache-Control']=='no-cache'
    with pytest.raises(HTTPError) as unchanged:
        urlopen(Request(base+'/graph_viz.json',headers={'If-None-Match':etag}))
    assert unchanged.value.code==304 and unchanged.value.read()==b''
    path.write_text('{"nodes":[],"edges":[]}',encoding='utf-8')
    with urlopen(Request(base+'/graph_viz.json',headers={'If-None-Match':etag})) as response:
        assert response.status==200 and response.headers['ETag']!=etag
        assert json.load(response)['nodes']==[]


def test_graph_http_missing_file_is_a_valid_empty_graph(graph_server):
    base,path=graph_server;path.unlink()
    with urlopen(base+'/graph_viz.json') as response:
        assert response.status==200 and json.load(response)=={'nodes':[],'edges':[]}
