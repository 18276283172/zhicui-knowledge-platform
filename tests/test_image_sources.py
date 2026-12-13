import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import urlparse
from urllib.request import Request, urlopen
from urllib.error import HTTPError

import pytest
from PIL import Image
from src.scrape.ocr_cache import image_signature, cache_path, read_cache, write_cache, validate_evidence
from src.scrape import ocr
from src.kb_agent.evidence import build_sources
from webui.kb_manager import KnowledgeBaseManager
from webui.image_sources import ImageSources, image_references, image_path, locate_text
from webui import server as app


def evidence(path):
    return {'schema':1,'image_sha256':image_signature(path),'width':600,'height':400,'engine':'Test OCR','blocks':[
        {'text':'先按慢速练习，再逐渐提速。','confidence':.98,'quad':[[20,20],[500,20],[500,60],[20,60]]},
        {'text':'练习时注意休息。','confidence':.94,'quad':[[20,100],[450,100],[450,140],[20,140]]}]}


@pytest.fixture
def library(tmp_path):
    manager=KnowledgeBaseManager(tmp_path,embed=lambda _:pytest.fail('No embedding needed'))
    folder=manager.categories/'学习';folder.mkdir(parents=True)
    images=manager.root/'images';images.mkdir()
    image=images/'post_01.png';Image.new('RGB',(600,400),'white').save(image)
    note=folder/'note.md';note.write_text('---\ntitle: 练习笔记\npost_id: post123\ncategory: 学习\nurl: https://www.xiaohongshu.com/explore/post123\n---\n\n## 正文\n\n先按慢速练习，再逐渐提速。\n\n## 图片\n\n![原图](../../images/post_01.png)\n![缺失](../../images/missing.png)\n![外链](https://example.invalid/a.png)',encoding='utf-8')
    return manager,note,image


def completed(service,job):
    deadline=time.monotonic()+4
    while time.monotonic()<deadline:
        result=service.get(job['id'])
        if result['status']!='running':return result
        time.sleep(.01)
    pytest.fail('Worker did not complete')


def test_gallery_references_and_missing_without_ocr(library):
    manager,note,image=library;service=ImageSources(manager,recognize=lambda _:pytest.fail('Gallery cannot OCR'))
    result=service.gallery('学习/note.md')
    assert [item['name'] for item in result['images']]==['post_01.png','missing.png']
    assert result['images'][0]['available'] and not result['images'][0]['cached']
    assert not result['images'][1]['available'] and not cache_path(image).exists()


@pytest.mark.parametrize('name',['../secret.png','..\\secret.png','a/b.png','.private.png','C:secret.png','a.svg',''])
def test_image_path_is_restricted(library,name):
    with pytest.raises(ValueError):image_path(library[0],name)


def test_foreign_local_images_and_encoded_traversal_not_rebound(library):
    manager,note,image=library
    note.write_text(note.read_text(encoding='utf-8')+'\n![other](../../../private/post_01.png)\n![secret](../../images/%2e%2e/private.png)',encoding='utf-8')
    assert image_references(manager,manager.document('学习/note.md'))==['post_01.png','missing.png']


def test_cache_reuses_only_identical_pixels(library):
    _,_,image=library;write_cache(image,evidence(image));assert read_cache(image)['blocks'][0]['id']==0
    Image.new('RGB',(600,400),'black').save(image);assert read_cache(image) is None


@pytest.mark.parametrize('change',[{'width':0},{'height':float('inf')},{'schema':99},{'blocks':[{'text':'bad','confidence':float('nan'),'quad':[[0,0]]*4}]},{'blocks':[{'text':'bad','confidence':.9,'quad':[[1000,0]]*4}]}])
def test_invalid_cache_coordinates_are_rejected(library,change):
    data=evidence(library[2]);data.update(change);assert validate_evidence(data,image_signature(library[2])) is None


def test_invalid_and_oversize_cache_does_not_crash(library):
    image=library[2];cache_path(image).write_text('{bad',encoding='utf-8');assert read_cache(image) is None
    cache_path(image).write_bytes(b'0'*(4*1024*1024+1));assert read_cache(image) is None


def test_fragment_match_preserves_original_text_and_cross_line_location(library):
    data=evidence(library[2]);data['blocks'][0]['text']='先按慢速练习，';data['blocks'][1]['text']='再逐渐提速。'
    result=locate_text(data,'**先按慢速练习，再逐渐提速。**')
    assert result['matched_count']==2 and result['match_basis']=='fragment_match'
    assert result['blocks'][0]['text']=='先按慢速练习，' and 'matched' not in data['blocks'][0]


def test_short_unmatched_and_keyword_modes(library):
    data=evidence(library[2])
    assert locate_text(data,'慢速')['matched_count']==0
    assert locate_text(data,'完全不同的图片正文，不在此处')['match_basis']=='no_match'
    result=locate_text(data,query='休息');assert result['match_basis']=='query_match' and result['matched_count']==1
    assert not result['blocks'][0]['matched'] and result['blocks'][1]['matched']


def test_success_saves_coordinates_and_subsequent_query_reuses_cache(library):
    manager,note,image=library;recognize=Mock(side_effect=evidence);service=ImageSources(manager,recognize)
    original=note.read_bytes()
    result=completed(service,service.start('学习/note.md',image.name,'先按慢速练习，再逐渐提速。'))
    assert result['status']=='completed' and result['evidence']['matched_count']==1 and cache_path(image).is_file()
    result=completed(service,service.start('学习/note.md',image.name,query='休息'))
    assert result['cached'] and recognize.call_count==1 and note.read_bytes()==original


def test_missing_foreign_or_long_queries_rejected(library):
    manager,note,image=library;service=ImageSources(manager)
    for name in ('missing.png','foreign.png','../private.png'):
        with pytest.raises(ValueError):service.start('学习/note.md',name)
    with pytest.raises(ValueError):service.start('学习/note.md',image.name,query='x'*201)
    with pytest.raises(ValueError):service.gallery('学习/note.md',image_name='foreign.png')


def test_moved_source_is_recovered_by_note_identity(library):
    manager,note,image=library;source=build_sources([{'path':str(note)}],'慢速练习',manager.project_root)[0]
    destination=manager.categories/'音乐'/'new.md';destination.parent.mkdir();note.rename(destination)
    gallery=ImageSources(manager).gallery(source=source)
    assert gallery['document']['id']=='音乐/new.md' and len(gallery['images'])==2
    destination.unlink()
    with pytest.raises(ValueError):ImageSources(manager).gallery(source=source)


def test_shared_images_allow_explicit_source_selection(library):
    manager,note,image=library;other=note.with_name('other.md');other.write_text(note.read_text(encoding='utf-8').replace('post123','post456'),encoding='utf-8')
    service=ImageSources(manager);assert len(service.gallery(image_name=image.name)['documents'])==2
    assert service.gallery('学习/other.md',image_name=image.name)['document']['id']=='学习/other.md'


def test_background_ocr_does_not_hold_kb_lock_and_deduplicates_running_work(library):
    manager,note,image=library;ready=threading.Event();release=threading.Event()
    def recognize(path):ready.set();release.wait(3);return evidence(path)
    service=ImageSources(manager,recognize);job=service.start('学习/note.md',image.name,query='休息');assert ready.wait(2)
    assert manager.document('学习/note.md')['title']=='练习笔记'
    assert service.start('学习/note.md',image.name,query='休息')['id']==job['id']
    with pytest.raises(RuntimeError):service.start('学习/note.md',image.name,query='慢速')
    release.set();assert completed(service,job)['status']=='completed'


def test_deleted_note_during_ocr_does_not_resurrect_cache(library):
    manager,note,image=library
    def recognize(path):result=evidence(path);note.unlink();image.unlink();return result
    service=ImageSources(manager,recognize);result=completed(service,service.start('学习/note.md',image.name))
    assert result['status']=='failed' and not cache_path(image).exists() and not image.exists()


def test_changed_image_during_ocr_is_rejected(library):
    manager,note,image=library
    def recognize(path):result=evidence(path);Image.new('RGB',(600,400),'black').save(path);return result
    service=ImageSources(manager,recognize);result=completed(service,service.start('学习/note.md',image.name))
    assert result['status']=='failed' and not cache_path(image).exists()


def test_disk_failure_preserves_viewable_result(library):
    manager,note,image=library;service=ImageSources(manager,evidence)
    with patch('webui.image_sources.write_cache',side_effect=OSError('read only')):
        result=completed(service,service.start('学习/note.md',image.name))
    assert result['status']=='completed' and not result['cache_saved'] and '未能保存' in result['message']


def test_ocr_failure_is_explicit_and_no_fake_boxes(library):
    manager,note,image=library;service=ImageSources(manager,Mock(side_effect=RuntimeError('引擎不可用')))
    result=completed(service,service.start('学习/note.md',image.name));assert result['status']=='failed' and 'evidence' not in result


def test_paddle_coordinates_and_exif_orientation(tmp_path):
    image=tmp_path/'rotated.jpg';exif=Image.Exif();exif[274]=6;Image.new('RGB',(120,240),'white').save(image,exif=exif)
    class Backend:
        __module__='paddleocr.test'
        def ocr(self,pixels,cls):
            assert pixels.shape[:2]==(120,240)
            return [[[[[1,1],[200,1],[200,40],[1,40]],['原图文字',.99]]]]
    with patch.object(ocr,'_get_backend',return_value=Backend()):
        result=ocr.ocr_image_details(image)
    assert result['width']==240 and result['height']==120 and result['blocks'][0]['text']=='原图文字'
    with patch.object(ocr,'_get_backend',side_effect=AssertionError('No reload')):
        assert ocr.ocr_image(image)=='原图文字'


def test_easyocr_uses_detailed_boxes(library):
    class Backend:
        __module__='easyocr.test'
        def readtext(self,pixels,detail,paragraph):
            assert detail==1 and paragraph is False
            return [([[0,0],[100,0],[100,30],[0,30]],'easy text',.9)]
    with patch.object(ocr,'_get_backend',return_value=Backend()):result=ocr.ocr_image_details(library[2],cache=False)
    assert result['engine']=='EasyOCR' and not cache_path(library[2]).exists()


def test_equal_size_different_images_are_not_discarded(tmp_path):
    a=tmp_path/'a';b=tmp_path/'b';a.write_bytes(b'aa');b.write_bytes(b'bb')
    with patch.object(ocr,'_get_backend',return_value=object()),patch.object(ocr,'_is_content_image',return_value=True),patch.object(ocr,'ocr_image',side_effect=['first','second']) as recognize:
        assert ocr.ocr_images([str(a),str(b)])=='first\nsecond' and recognize.call_count==2


def test_local_api_and_missing_jobs(library):
    manager,note,image=library;service=ImageSources(manager,evidence)
    with patch.object(app,'PROJECT_ROOT',manager.project_root),patch.object(app,'_IMAGE_SOURCES',service):
        http=app.AppServer(('127.0.0.1',0),app.APIHandler);threading.Thread(target=http.serve_forever,daemon=True).start();base=f'http://127.0.0.1:{http.server_port}'
        def post(path,data):return json.load(urlopen(Request(base+path,data=json.dumps(data).encode(),headers={'Content-Type':'application/json'})))
        try:
            assert post('/api/image-sources',{'document_id':'学习/note.md'})['images']
            job=post('/api/image-sources/locate',{'document_id':'学习/note.md','image_name':image.name,'query':'休息'})
            completed(service,job);assert json.load(urlopen(base+'/api/image-sources/job?id='+job['id']))['evidence']['matched_count']==1
            with pytest.raises(HTTPError) as error:urlopen(base+'/api/image-sources/job?id=missing')
            assert error.value.code==404
            with pytest.raises(HTTPError) as error:urlopen(base+'/images/'+image.name+'.ocr.json')
            assert error.value.code==404
        finally:http.shutdown();http.server_close()


def test_nonlocal_requests_never_start_ocr():
    handler=SimpleNamespace(client_address=('192.0.2.1',1),_json=Mock())
    with patch.object(app,'_IMAGE_SOURCES') as service:
        app.APIHandler._handle_api_post(handler,urlparse('/api/image-sources/locate'),{})
        assert handler._json.call_args.args[1]==403 and not service.start.called
        app.APIHandler._handle_api_get(handler,urlparse('/api/image-sources/job?id=bad'))
        assert handler._json.call_args.args[1]==403 and not service.get.called
