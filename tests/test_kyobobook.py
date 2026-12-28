# -*- coding: utf-8 -*-
"""네트워크와 BookOasis 없이 도는 테스트. 실행: python -m pytest tests"""
import hashlib
import importlib.util
import io
import os
import sqlite3
import sys
import types

import pytest
from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Gateway:
    def __init__(self):
        self.con = sqlite3.connect(':memory:')
        self.con.row_factory = sqlite3.Row
        self.con.execute(
            'CREATE TABLE books (id INTEGER, library_id INTEGER, title TEXT, author TEXT,'
            ' isbn TEXT, file_path TEXT, cover_image TEXT, publisher TEXT, link TEXT,'
            ' release_date TEXT, summary TEXT, genre TEXT, cover_updated_at TEXT)')
        self.con.execute("INSERT INTO books (id, library_id, title, summary, genre, file_path)"
                         " VALUES (1, 7, '옛 제목', '옛 소개', '옛 장르', '/a/1권.epub')")

    def fetch_all(self, q, p=()):
        return self.con.execute(q, p).fetchall()

    def fetch_one(self, q, p=()):
        return self.con.execute(q, p).fetchone()

    def execute(self, q, p=()):
        self.con.execute(q, p)

    def book(self):
        return dict(self.fetch_one('SELECT * FROM books WHERE id = 1'))


class MariaGateway(Gateway):
    """PRAGMA는 실패하고 SHOW COLUMNS만 되는 MariaDB 흉내."""

    def fetch_all(self, q, p=()):
        if q.startswith('PRAGMA'):
            raise RuntimeError('syntax error')
        if q.startswith('SHOW COLUMNS'):
            return [{'Field': r['name']} for r in super().fetch_all('PRAGMA table_info(books)')]
        return super().fetch_all(q, p)


class Response:
    def __init__(self, body=b'', status=200):
        self.content = body if isinstance(body, bytes) else body.encode('utf-8')
        self.status_code = status

    @property
    def text(self):
        return self.content.decode('utf-8')

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


@pytest.fixture
def env(monkeypatch, tmp_path):
    base = types.ModuleType('plugins.metadata.base')

    class Base:
        cfg, gw = {}, None

        def get_plugin_config(self, db_type, default=None):
            return self.cfg

        def get_db_gateway(self, db_type):
            return self.gw
    base.BaseMetadataProvider = Base
    covers = types.ModuleType('services.cover_storage_service')
    covers.get_covers_dir = lambda: str(tmp_path / 'covers')
    for name, mod in {'plugins': types.ModuleType('plugins'),
                      'plugins.metadata': types.ModuleType('plugins.metadata'),
                      'plugins.metadata.base': base,
                      'services': types.ModuleType('services'),
                      'services.cover_storage_service': covers}.items():
        monkeypatch.setitem(sys.modules, name, mod)
    spec = importlib.util.spec_from_file_location('kyobo_ut', os.path.join(ROOT, 'kyobobook.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    p = mod.KyoboBookMetadataProvider()
    p.gw, p.cfg = Gateway(), {}
    calls = []

    def serve(handler):
        def get(url, headers=None, timeout=None):
            calls.append(url)
            return handler(url, headers or {})
        monkeypatch.setattr(mod.requests, 'get', get)
    return types.SimpleNamespace(mod=mod, p=p, serve=serve, calls=calls, tmp=tmp_path)


def detail_html(code='S1', isbn='9788936434120', authors=None):
    authors = authors or ('<span class="inline-flex gap-1"><a>한강</a>'
                          '<span class="text-gray-800">저자(글)</span></span>'
                          '<span class="inline-flex gap-1"><a>김역자</a>'
                          '<span class="text-gray-800">번역</span></span>')
    return f'''<html><head><title>책 {code} - 교보문고</title>
<meta property="og:image" content="https://img/{code}.jpg"/>
<script type="application/ld+json">{{"@type":"Book","name":"x"}}</script>
<script type="application/ld+json">{{"@type":"BreadcrumbList","itemListElement":[
{{"position":3,"name":"소설"}},{{"position":1,"name":"홈"}},{{"position":2,"name":"국내도서"}},
{{"position":4,"name":"한국소설"}}]}}</script></head><body>
<span class="prod_title">책 {code}</span><div id="author-info">{authors}</div>
<div id="publisher-info"><a>창비</a><span>2014년 05월 19일</span></div>
<div id="bookSimpleIntro"><div>짧은 소개</div></div>
<div id="bookDescription"><style>.a{{color:red}}</style><div>첫 줄<br/>둘째
 줄 &lt;강조&gt;<img src="x"/>그림 뒤 글</div><p><b>새</b>&nbsp;문단</p><!-- 숨김 --></div>
<div id="bookBasicInfo"><table><tr><th>ISBN</th><td>{isbn}</td></tr></table></div>
</body></html>'''


def search_html(n):
    li = ''.join(f'''<li class="prod_item"><input class="result_checkbox" data-bid="97889364341{i:02d}"/>
<div class="prod_name_group"><a class="prod_info" href="https://product.kyobobook.co.kr/detail/S{i}">
<span id="cmdtName_{i}">책 S{i}</span></a></div>
<div class="prod_author_info"><a class="author rep">한강</a></div>
<div class="prod_publish"><a>창비</a><span class="date">2014년 05월 19일</span></div></li>''' for i in range(n))
    ebook = ('<li class="prod_item"><div class="prod_name_group"><a class="prod_info" '
             'href="https://ebook-product.kyobobook.co.kr/dig/E1">전자책</a></div></li>')
    return f'<html><body><main><ul class="prod_list">{ebook}{li}</ul></main></body></html>'


def kyobo(n):
    """실제 사이트처럼 데스크톱 UA로 연 상세페이지는 200에 빈 본문을 준다."""
    def handler(url, headers):
        if '/search' in url:
            return Response(search_html(n))
        if 'iPhone' not in headers['User-Agent']:
            return Response('')
        return Response(detail_html(url.rsplit('/', 1)[1]))
    return handler


def png(color='red'):
    buf = io.BytesIO()
    Image.new('RGB', (4, 4), color).save(buf, 'PNG')
    return buf.getvalue()


def test_search_details_order_and_hints(env):
    env.serve(kyobo(8))
    env.p.cfg = {'MAX_DOWNLOADS': '3'}
    items = env.p.search('general', '한강')
    assert [i['title'] for i in items] == [f'책 S{n}' for n in range(8)]
    assert [bool(i['description']) for i in items] == [True] * 3 + [False] * 5
    assert items[0]['genre'] == '소설, 한국소설'
    assert items[0]['author'] == '한강'
    assert items[0]['pubDate'] == items[7]['pubDate'] == '2014-05-19'
    assert items[7]['cover'].endswith('/9788936434107.jpg')


def test_description_is_plain_text(env):
    env.serve(kyobo(1))
    text = env.p.search('general', 'x')[0]['description']
    assert text == '짧은 소개\n\n첫 줄\n둘째 줄 <강조>그림 뒤 글\n\n새 문단'


def test_search_survives_detail_failure(env):
    def handler(url, headers):
        return Response(search_html(2)) if '/search' in url else Response('', 500)
    env.serve(handler)
    assert [i['title'] for i in env.p.search('general', 'x')] == ['책 S0', '책 S1']


def test_search_failure_returns_empty_and_prints(env, capsys):
    env.serve(lambda url, headers: Response('', 503))
    assert env.p.search('general', 'x') == []
    assert '검색 요청 실패' in capsys.readouterr().out


def test_grouped_authors_and_isbn(env):
    # 실제 페이지처럼 이름 사이 쉼표가 역할과 같은 클래스를 쓴다.
    name = '<span class="inline-flex items-center"><a>%s</a>%s</span>'
    comma = '<span class="text-gray-800">,</span>'
    grouped = ('<span class="inline-flex gap-1">' + name % ('정재웅', comma)
               + name % ('김성안', comma) + name % ('박수빈', '')
               + ' <span class="text-gray-800">저자(글)</span></span>')
    env.serve(lambda u, h: Response(detail_html(isbn='9781847941831 ( 1847941834 )', authors=grouped)))
    item = env.p._fetch_detail('https://product.kyobobook.co.kr/detail/S1', {})
    assert item['author'] == '정재웅, 김성안, 박수빈'
    assert item['isbn'] == '9781847941831'


@pytest.mark.parametrize('gateway', [Gateway, MariaGateway])
def test_apply_fetches_missing_fields_and_saves(env, gateway):
    env.p.gw = gateway()
    site = kyobo(8)
    env.serve(lambda u, h: Response(png()) if u.endswith('.jpg') else site(u, h))
    env.p.cfg = {'MAX_DOWNLOADS': 1}
    item = env.p.search('general', 'x')[5]
    assert not item['description']
    ok, _ = env.p.apply('general', 1, item)
    book = env.p.gw.book()
    assert ok and book['title'] == '책 S5' and book['release_date'] == '2014-05-19'
    assert book['summary'].startswith('짧은 소개') and book['genre'] == '소설, 한국소설'
    name = 'book_%s.webp' % hashlib.md5('/a/1권.epub'.encode()).hexdigest()
    assert book['cover_image'] == '7/' + name
    saved = env.tmp / 'covers' / '7'
    assert os.listdir(saved) == [name]
    assert os.stat(saved / name).st_mode & 0o777 == 0o644


def test_apply_keeps_old_values_and_skips_placeholder(env, monkeypatch):
    blank = png('white')
    monkeypatch.setattr(env.mod, 'PLACEHOLDER_COVER_MD5', hashlib.md5(blank).hexdigest())
    env.serve(lambda u, h: Response(blank) if u.endswith('.jpg') else Response('', 500))
    ok, _ = env.p.apply('general', 1, {
        'title': '새 제목', 'description': '', 'isbn': '9788936434120',
        'link': 'https://product.kyobobook.co.kr/detail/S1'})
    book = env.p.gw.book()
    assert ok and book['title'] == '새 제목'
    assert (book['summary'], book['genre'], book['cover_image']) == ('옛 소개', '옛 장르', None)


def test_category_off_leaves_genre(env):
    env.serve(kyobo(1))
    env.p.cfg = {'GET_CATEGORY': False}
    env.p.apply('general', 1, {'title': 't', 'description': 'd', 'genre': '소설',
                               'link': 'https://product.kyobobook.co.kr/detail/S1'})
    assert env.p.gw.book()['genre'] == '옛 장르'
    assert env.calls == []


def test_genre_drops_store_level(env):
    join = env.p._join_genre
    assert join(['홈', '독일도서', '독일문학', '소설']) == '독일문학, 소설'
    assert join(['홈', '국내도서']) == ''


def test_apply_ignores_foreign_link(env):
    env.serve(kyobo(1))
    env.p.apply('general', 1, {'title': 't', 'link': 'http://127.0.0.1/detail/S1'})
    assert env.calls == []


def test_log_file_only_when_enabled(env):
    log = os.path.join(ROOT, 'kyobobook_debug.log')
    env.serve(kyobo(1))
    env.p.search('general', 'x')
    assert not os.path.exists(log)
