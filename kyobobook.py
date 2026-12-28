# -*- coding: utf-8 -*-
"""교보문고 검색 결과와 정적 상품 상세 페이지에서 메타데이터를 가져옵니다."""

import copy
import hashlib
import html
import json
import logging
import os
import re
import sys
import tempfile
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from io import BytesIO
from logging.handlers import RotatingFileHandler
from urllib.parse import quote, urljoin

import requests
from lxml.html import fromstring

from plugins.metadata.base import BaseMetadataProvider

_LOG_FILE_NAME = 'kyobobook_debug.log'
_logger = logging.getLogger('bookoasis.kyobobook')
_logger.setLevel(logging.DEBUG)
_logger.propagate = False
if not _logger.handlers:
    try:
        log_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), _LOG_FILE_NAME)
        _handler = RotatingFileHandler(
            log_path, maxBytes=512 * 1024, backupCount=3, encoding='utf-8', delay=True)
        _handler.setFormatter(logging.Formatter(
            '%(asctime)s [%(levelname)s] %(message)s', datefmt='%Y-%m-%d %H:%M:%S'))
        _logger.addHandler(_handler)
    except Exception:
        _fallback = logging.StreamHandler()
        _fallback.setFormatter(logging.Formatter('[kyobobook] %(levelname)s %(message)s'))
        _logger.addHandler(_fallback)

PRODUCT_BASE_URL = 'https://product.kyobobook.co.kr'
DETAIL_PREFIX = PRODUCT_BASE_URL + '/detail/'
SEARCH_BASE_URL = 'https://search.kyobobook.co.kr'
SEARCH_URL = SEARCH_BASE_URL + '/search?keyword=%s&gbCode=TOT&target=total'
COVER_BASE_URL = 'https://contents.kyobobook.co.kr/sih/fit-in/458x0/pdt/%s.jpg'
REQUEST_TIMEOUT = 10
USER_AGENT = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
              'AppleWebKit/537.36 (KHTML, like Gecko) '
              'Chrome/124.0.0.0 Safari/537.36')
HEADERS = {'User-Agent': USER_AGENT, 'Accept-Language': 'ko-KR,ko;q=0.9'}
# 상세페이지는 데스크톱 UA에 200과 0바이트 본문을 준다(2026-12-28 실측).
DETAIL_HEADERS = {
    'User-Agent': ('Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) '
                   'AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 '
                   'Mobile/15E148 Safari/604.1'),
    'Accept': 'text/html',
    'Accept-Language': 'ko-KR,ko;q=0.9',
}
# 표지가 없는 책에 교보문고가 200으로 주는 안내 그림
PLACEHOLDER_COVER_MD5 = 'bfcb50282a9819f380b12ad010a6f197'

DEFAULTS = {
    'MAX_DOWNLOADS': 5,
    'GET_CATEGORY': True,
    'GET_ALL_AUTHORS': False,
    'ENABLE_LOGGING': False,
}
PRIMARY_AUTHOR_ROLES = ('저자', '지음', '글', '저', '원작')


class KyoboBookMetadataProvider(BaseMetadataProvider):
    """교보문고 메타데이터 제공자"""

    id = 'kyobobook'
    name = '교보문고 (KyoboBook)'
    is_searchable = True

    config_schema = [
        {
            'key': 'MAX_DOWNLOADS',
            'label': '검색결과 중 상세조회할 최대 개수 (1=가장 빠름)',
            'type': 'number',
            'default': DEFAULTS['MAX_DOWNLOADS'],
        },
        {
            'key': 'GET_CATEGORY',
            'label': '교보문고 분류를 장르로 적용',
            'type': 'checkbox',
            'default': DEFAULTS['GET_CATEGORY'],
        },
        {
            'key': 'GET_ALL_AUTHORS',
            'label': '모든 참여 저자 가져오기 (번역자, 삽화가 등 포함)',
            'type': 'checkbox',
            'default': DEFAULTS['GET_ALL_AUTHORS'],
        },
        {
            'key': 'ENABLE_LOGGING',
            'label': '디버그 로그 남기기',
            'type': 'checkbox',
            'default': DEFAULTS['ENABLE_LOGGING'],
        },
    ]

    update_manifest = {
        'enabled': True,
        'provider': 'github-raw',
        'raw_base_url': 'https://raw.githubusercontent.com/yume-script/kyobobook/refs/heads/main',
        'files': ['kyobobook.py', '__init__.py', 'VERSION', 'requirements.txt'],
        'version_file': 'VERSION',
        'version_key': 'plugin version',
        'show_sample_update_button': True,
    }

    @staticmethod
    def _logging_enabled(cfg):
        return bool(cfg.get('ENABLE_LOGGING', DEFAULTS['ENABLE_LOGGING']))

    @classmethod
    def _log(cls, cfg, level, msg, *args):
        if cls._logging_enabled(cfg):
            _logger.log(level, msg, *args)

    @classmethod
    def _log_exception(cls, cfg, msg, *args):
        # 설정과 관계없이 서버 로그에 한 줄은 남겨 조용히 실패하지 않게 한다.
        print('[kyobobook] %s: %r' % (msg % args, sys.exc_info()[1]))
        if cls._logging_enabled(cfg):
            _logger.error(msg, *args)
            _logger.error(traceback.format_exc())

    def search(self, db_type, query):
        q = str(query or '').strip()
        cfg = self.get_plugin_config(db_type, default={})
        if not q:
            return []

        max_results = max(1, min(20, self._as_int(
            cfg.get('MAX_DOWNLOADS'), DEFAULTS['MAX_DOWNLOADS'])))
        try:
            root = self._fetch_search_page(q, cfg)
            if root is None:
                return []
            candidates = self._parse_search_results(root, cfg)[:20]
        except Exception:
            self._log_exception(cfg, '검색 요청 실패: query=%r', q)
            return []

        detailed_count = min(max_results, len(candidates))
        results = [None] * detailed_count

        def fetch_one(candidate):
            try:
                item = self._fetch_detail(candidate['detail_url'], cfg)
            except Exception:
                self._log_exception(cfg, '상세페이지 조회 실패: url=%s',
                                    candidate['detail_url'])
                item = None
            if item:
                self._fill_from_search_hint(item, candidate, cfg)
                return item
            return self._item_from_search_hint(candidate, cfg)

        if detailed_count:
            with ThreadPoolExecutor(max_workers=min(5, detailed_count)) as executor:
                futures = [executor.submit(fetch_one, candidate)
                           for candidate in candidates[:detailed_count]]
                results = [future.result() for future in futures]

        results.extend(self._item_from_search_hint(candidate, cfg)
                       for candidate in candidates[detailed_count:20])
        return results

    def apply(self, db_type, book_id, item_data):
        cfg = self.get_plugin_config(db_type, default={})
        if not item_data:
            return False, '적용할 메타데이터가 없습니다.'

        item = dict(item_data)
        link = item.get('link') or ''
        genre_enabled = bool(cfg.get('GET_CATEGORY', DEFAULTS['GET_CATEGORY']))
        needs_description = not item.get('description')
        needs_genre = genre_enabled and not item.get('genre')
        if (needs_description or needs_genre) and link.startswith(DETAIL_PREFIX):
            try:
                detail = self._fetch_detail(link, cfg)
                if detail:
                    for field in ('description', 'genre'):
                        if not item.get(field) and detail.get(field):
                            item[field] = detail[field]
            except Exception:
                self._log_exception(cfg, 'apply 상세페이지 조회 실패: url=%s', link)

        try:
            gateway = self.get_db_gateway(db_type)
        except Exception as e:
            self._log_exception(cfg, 'DB 연결 실패: book_id=%s', book_id)
            return False, 'DB 연결 실패: %s' % e

        def pragma_columns():
            info = gateway.fetch_all('PRAGMA table_info(books)')
            return [row['name'].lower() for row in info] if info else []

        def show_columns():
            info = gateway.fetch_all('SHOW COLUMNS FROM books')
            return [row['Field'].lower() for row in info] if info else []

        columns = []
        for inspect in (pragma_columns, show_columns):
            try:
                columns = inspect()
                if columns:
                    break
            except Exception:
                continue

        cover_rel_path = None
        cover_url = item.get('cover')
        if not cover_url and item.get('isbn'):
            isbn13 = self._isbn13(item['isbn'])
            if isbn13:
                cover_url = COVER_BASE_URL % isbn13
        if cover_url and 'cover_image' in columns:
            cover_rel_path = self._download_cover(gateway, book_id, cover_url, cfg)

        set_parts = []
        params = []

        def add_if_allowed(column, value):
            if value and (column in columns or not columns):
                set_parts.append('%s = ?' % column)
                params.append(value)

        add_if_allowed('title', item.get('title'))
        add_if_allowed('author', item.get('author'))
        add_if_allowed('publisher', item.get('publisher'))
        if item.get('description') and 'summary' in columns:
            add_if_allowed('summary', item['description'])
        if item.get('link') and 'link' in columns:
            add_if_allowed('link', item['link'])
        if 'release_date' in columns:
            add_if_allowed('release_date', item.get('pubDate'))
        if item.get('isbn') and 'isbn' in columns:
            add_if_allowed('isbn', item['isbn'])
        if genre_enabled and 'genre' in columns:
            add_if_allowed('genre', item.get('genre'))
        if cover_rel_path:
            add_if_allowed('cover_image', cover_rel_path)
            if 'cover_updated_at' in columns:
                set_parts.append('cover_updated_at = CURRENT_TIMESTAMP')

        if not set_parts:
            return False, '적용할 메타데이터가 없습니다.'
        try:
            sql = 'UPDATE books SET %s WHERE id = ?' % ', '.join(set_parts)
            gateway.execute(sql, params + [book_id])
            return True, '[교보문고] 정보가 성공적으로 적용되었습니다.'
        except Exception as e:
            self._log_exception(cfg, 'apply DB 반영 실패: book_id=%s', book_id)
            return False, '메타데이터 적용 실패: %s' % e

    def _download_cover(self, gateway, book_id, cover_url, cfg):
        try:
            from PIL import Image
        except ImportError:
            self._log(cfg, logging.WARNING, 'Pillow가 없어 표지 저장을 건너뜁니다.')
            return None

        try:
            book = gateway.fetch_one(
                'SELECT file_path, library_id FROM books WHERE id = ?', (book_id,))
            if not book:
                return None
            file_path = book['file_path'] if 'file_path' in book.keys() else book.get('file_path')
            library_id = book['library_id'] if 'library_id' in book.keys() else book.get('library_id')

            try:
                from services.cover_storage_service import get_covers_dir
                covers_dir = os.path.join(get_covers_dir(), str(library_id))
            except ImportError:
                base_dir = os.path.abspath(
                    os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..'))
                covers_dir = os.path.join(base_dir, 'covers', str(library_id))
            os.makedirs(covers_dir, exist_ok=True)

            response = requests.get(cover_url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
            response.raise_for_status()
            if hashlib.md5(response.content).hexdigest() == PLACEHOLDER_COVER_MD5:
                return None

            # 코어와 같은 규칙(전체 경로의 md5). 파일명만 쓰면 다른 폴더의
            # 같은 이름 책끼리 표지를 덮어쓴다.
            name_for_hash = str(file_path or book_id)
            book_hash = hashlib.md5(name_for_hash.encode('utf-8')).hexdigest()
            cover_filename = 'book_%s.webp' % book_hash
            dest_path = os.path.join(covers_dir, cover_filename)
            fd, temp_path = tempfile.mkstemp(suffix='.webp', dir=covers_dir)
            os.close(fd)
            try:
                with Image.open(BytesIO(response.content)) as image:
                    image.save(temp_path, 'WEBP', quality=95)
                os.chmod(temp_path, 0o644)  # mkstemp 기본값은 0600
                os.replace(temp_path, dest_path)
            finally:
                if os.path.exists(temp_path):
                    os.unlink(temp_path)

            self._log(cfg, logging.DEBUG, '표지 저장 완료: %s', dest_path)
            return '%s/%s' % (library_id, cover_filename)
        except Exception:
            self._log_exception(cfg, '표지 저장 실패: book_id=%s url=%s', book_id, cover_url)
            return None

    def _fetch_search_page(self, query, cfg):
        url = SEARCH_URL % quote(query)
        self._log(cfg, logging.DEBUG, '검색 요청 URL: %s', url)
        response = requests.get(url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
        response.encoding = 'utf-8'
        raw = response.text.strip()
        self._log(cfg, logging.DEBUG, '검색 응답 본문 길이: %d자', len(raw))
        return fromstring(raw) if raw else None

    def _parse_search_results(self, root, cfg=None):
        found = []
        seen_urls = set()
        for scope in root.xpath('//main') or [root]:
            items = scope.xpath(
                './/ul[contains(@class,"prod_list")]/li[contains(@class,"prod_item")]')
            for li in items:
                links = li.xpath(
                    './/div[contains(@class,"prod_name_group")]//a[@class="prod_info"]')
                if not links or not links[0].get('href'):
                    continue
                link = urljoin(PRODUCT_BASE_URL, links[0].get('href'))
                if 'product.kyobobook.co.kr/detail/' not in link or link in seen_urls:
                    continue
                title_nodes = links[0].xpath('.//span[starts-with(@id,"cmdtName_")]')
                title = re.sub(r'\s{2,}', ' ',
                               (title_nodes[0].text_content() if title_nodes
                                else links[0].text_content()).strip())
                if not title:
                    continue
                seen_urls.add(link)

                checkbox = li.xpath('.//input[contains(@class,"result_checkbox")]')
                author_links = li.xpath(
                    './/div[@class="prod_author_info"]//a[contains(@class,"author")]')
                authors_all = [a.text_content().strip().strip(',').strip()
                               for a in author_links if a.text_content().strip()]
                authors_rep = [a.text_content().strip().strip(',').strip()
                               for a in author_links
                               if 'rep' in (a.get('class') or '').split()
                               and a.text_content().strip()]
                pub_nodes = li.xpath('.//div[@class="prod_publish"]')
                publisher = None
                pubdate_text = None
                if pub_nodes:
                    publishers = pub_nodes[0].xpath('.//a')
                    dates = pub_nodes[0].xpath('.//span[@class="date"]')
                    publisher = publishers[0].text_content().strip() if publishers else None
                    pubdate_text = dates[0].text_content().strip() if dates else None
                found.append({
                    'title': title,
                    'detail_url': link,
                    'isbn': checkbox[0].get('data-bid') if checkbox else None,
                    'authors_rep': authors_rep,
                    'authors_all': authors_all,
                    'publisher': publisher,
                    'pubdate_text': pubdate_text,
                })
        return found

    def _fill_from_search_hint(self, item, candidate, cfg):
        get_all = bool(cfg.get('GET_ALL_AUTHORS', DEFAULTS['GET_ALL_AUTHORS']))
        if not item.get('author'):
            names = candidate['authors_all'] if get_all else (
                candidate['authors_rep'] or candidate['authors_all'][:1])
            if names:
                item['author'] = ', '.join(names)
        for field, key in (('isbn', 'isbn'), ('publisher', 'publisher')):
            if not item.get(field) and candidate.get(key):
                item[field] = candidate[key]
        if not item.get('pubDate') and candidate.get('pubdate_text'):
            parsed = self._parse_korean_date(candidate['pubdate_text'])
            if parsed:
                item['pubDate'] = parsed.strftime('%Y-%m-%d')
        if not item.get('cover'):
            isbn13 = self._isbn13(item.get('isbn'))
            if isbn13:
                item['cover'] = COVER_BASE_URL % isbn13

    def _item_from_search_hint(self, candidate, cfg):
        get_all = bool(cfg.get('GET_ALL_AUTHORS', DEFAULTS['GET_ALL_AUTHORS']))
        names = candidate['authors_all'] if get_all else (
            candidate['authors_rep'] or candidate['authors_all'][:1])
        isbn = candidate.get('isbn') or ''
        item = {
            'title': candidate['title'],
            'author': ', '.join(names) if names else '',
            'publisher': candidate.get('publisher') or '',
            'description': '',
            'isbn': isbn,
            'cover': '',
            'link': candidate['detail_url'],
            'source': '교보문고',
        }
        isbn13 = self._isbn13(isbn)
        if isbn13:
            item['cover'] = COVER_BASE_URL % isbn13
        if candidate.get('pubdate_text'):
            parsed = self._parse_korean_date(candidate['pubdate_text'])
            if parsed:
                item['pubDate'] = parsed.strftime('%Y-%m-%d')
        return item

    def _fetch_detail(self, url, cfg):
        self._log(cfg, logging.DEBUG, '상세페이지 요청: %s', url)
        response = requests.get(url, headers=DETAIL_HEADERS, timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
        response.encoding = 'utf-8'
        raw = response.text.strip()
        if not raw:
            self._log(cfg, logging.WARNING, '상세 본문이 비어 있어 기본 헤더로 재시도합니다: %s', url)
            response = requests.get(url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
            response.raise_for_status()
            response.encoding = 'utf-8'
            raw = response.text.strip()
        if not raw:
            self._log(cfg, logging.WARNING, '상세 응답 본문이 비어 있습니다: %s', url)
            return None
        root = fromstring(raw)

        book_id = self._parse_book_id(url, root)
        title = self._parse_title(root)
        if not title or not book_id:
            return None

        authors = self._parse_authors(root, cfg)
        isbn, table_date = self._parse_basic_info_table(root)
        publisher, pubdate = self._parse_publisher_and_date(root)
        pubdate = pubdate or table_date
        genre = self._parse_genre(root, cfg)
        cover = self._parse_cover(root)
        if not cover and self._isbn13(isbn):
            cover = COVER_BASE_URL % self._isbn13(isbn)

        item = {
            'title': title,
            'author': ', '.join(authors) if authors else '',
            'publisher': publisher or '',
            'description': self._parse_comments(root, cfg),
            'isbn': isbn or '',
            'cover': cover or '',
            'link': url,
            'source': '교보문고',
            'source_id': book_id,
        }
        if genre:
            item['genre'] = genre
        if pubdate:
            item['pubDate'] = pubdate.strftime('%Y-%m-%d')
        return item

    @staticmethod
    def _parse_book_id(url, root):
        canonical = root.xpath('//link[@rel="canonical"]/@href')
        for candidate in ([canonical[0]] if canonical else []) + [url]:
            match = re.search(r'/detail/([^/?#]+)', candidate)
            if match:
                return match.group(1)
        return None

    @staticmethod
    def _parse_title(root):
        nodes = root.xpath('//span[@class="prod_title"]')
        if nodes and nodes[0].text_content().strip():
            return nodes[0].text_content().strip()
        values = root.xpath('//meta[@property="og:title"]/@content')
        if values:
            return re.sub(r'\s*-\s*교보문고\s*$', '', values[0]).strip()
        values = root.xpath('//title')
        if values:
            return re.sub(r'\s*-\s*교보문고\s*$', '', values[0].text_content()).strip()
        return None

    @staticmethod
    def _parse_authors(root, cfg):
        spans = root.xpath(
            '//div[@id="author-info"]'
            '//span[contains(@class,"inline-flex") and contains(@class,"gap-1") and .//a]')
        pairs = []
        seen = set()
        for span in spans:
            # 이름 사이 쉼표도 같은 클래스라, 묶음 바로 아래의 역할만 읽는다.
            role_nodes = span.xpath('./span[contains(@class,"text-gray-800")]')
            role = role_nodes[0].text_content().strip() if role_nodes else ''
            for node in span.xpath('.//a'):
                name = re.sub(r'\s{2,}', ' ', node.text_content()).strip().strip(',').strip()
                if name and name not in seen:
                    pairs.append((name, role))
                    seen.add(name)
        if not pairs:
            return []
        if cfg.get('GET_ALL_AUTHORS', DEFAULTS['GET_ALL_AUTHORS']):
            return [name for name, _ in pairs]
        primary = [name for name, role in pairs
                   if not role or any(label in role for label in PRIMARY_AUTHOR_ROLES)]
        return primary or [pairs[0][0]]

    @staticmethod
    def _parse_basic_info_table(root):
        isbn = None
        pubdate = None
        for row in root.xpath('//div[@id="bookBasicInfo"]//table//tr'):
            th = row.xpath('.//th')
            td = row.xpath('.//td')
            if not th or not td:
                continue
            key = th[0].text_content().strip()
            value = re.sub(r'\s{2,}', ' ', td[0].text_content().strip())
            if key == 'ISBN':
                digits = re.findall(r'(?<!\d)(?:97[89]\d{10}|\d{9}[\dXx])(?!\d)', value)
                isbn = next((part for part in digits if len(part) == 13 and part.startswith(('978', '979'))),
                            next((part for part in digits if len(part) == 10), None))
            elif '발행' in key or '출시' in key:
                pubdate = KyoboBookMetadataProvider._parse_korean_date(value)
        return isbn, pubdate

    @staticmethod
    def _parse_publisher_and_date(root):
        publisher = None
        pub_date = None
        blocks = root.xpath('//div[@id="publisher-info"]')
        if blocks:
            links = blocks[0].xpath('.//a')
            if links:
                publisher = links[0].text_content().strip()
            for node in blocks[0].xpath('.//span'):
                text = node.text_content().strip()
                if re.search(r'\d{4}년', text):
                    pub_date = KyoboBookMetadataProvider._parse_korean_date(text)
                    break
        return publisher, pub_date

    @staticmethod
    def _parse_korean_date(text):
        match = re.search(r'(\d{4})년', text or '')
        if not match:
            return None
        year = int(match.group(1))
        month_match = re.search(r'(\d{1,2})월', text)
        day_match = re.search(r'(\d{1,2})일', text)
        try:
            return datetime(year, int(month_match.group(1)) if month_match else 1,
                            int(day_match.group(1)) if day_match else 1)
        except ValueError:
            return None

    @staticmethod
    def _parse_comments(root, cfg):
        fragments = []
        for element_id in ('bookSimpleIntro', 'bookDescription'):
            nodes = root.xpath('//*[@id=$element_id]', element_id=element_id)
            if nodes:
                clone = copy.deepcopy(nodes[0])
                for node in clone.xpath(
                        './/style|.//script|.//noscript|.//svg|.//button|.//img'
                        '|.//comment()'):
                    if node.getparent() is not None:
                        node.drop_tree()  # 뒤따르는 본문(tail)은 남긴다

                chunks = []

                def walk(node):
                    if node.text:
                        chunks.append(re.sub(r'\s+', ' ', node.text))
                    for child in node:
                        tag = child.tag.lower() if isinstance(child.tag, str) else ''
                        if tag == 'br':
                            chunks.append('\n')
                        else:
                            walk(child)
                            if tag in {'p', 'div', 'li', 'h1', 'h2', 'h3',
                                       'h4', 'h5', 'h6', 'tr'}:
                                chunks.append('\n\n')
                        if child.tail:
                            chunks.append(re.sub(r'\s+', ' ', child.tail))

                walk(clone)
                text = html.unescape(''.join(chunks)).replace('\xa0', ' ')
                text = re.sub(r'[ \t\f\v]+', ' ', text)
                text = re.sub(r' *\n *', '\n', text)
                text = re.sub(r'\n(?:[ \t]*\n)+', '\n\n', text).strip()
                if text:
                    fragments.append(text)
        return '\n\n'.join(fragments)

    @staticmethod
    def _parse_cover(root):
        images = root.xpath('//meta[@property="og:image"]/@content')
        if images and images[0] and 'noimage' not in images[0].lower():
            return images[0]
        return None

    @staticmethod
    def _parse_genre(root, cfg):
        if not cfg.get('GET_CATEGORY', DEFAULTS['GET_CATEGORY']):
            return ''
        scripts = root.xpath('//script[@type="application/ld+json"]/text()')
        for raw in scripts:
            try:
                data = json.loads(raw)
            except (TypeError, ValueError):
                continue
            objects = data if isinstance(data, list) else [data]
            for obj in objects:
                if not isinstance(obj, dict) or obj.get('@type') != 'BreadcrumbList':
                    continue
                entries = obj.get('itemListElement') or []
                entries = sorted(
                    (entry for entry in entries if isinstance(entry, dict)),
                    key=lambda entry: entry.get('position', 0))
                names = [str(entry.get('name') or '').strip() for entry in entries]
                genre = KyoboBookMetadataProvider._join_genre(names)
                if genre:
                    return genre

        return KyoboBookMetadataProvider._join_genre(
            [node.text_content().strip()
             for node in root.xpath('//ol[@aria-label="breadcrumb"]/li/a')])

    @staticmethod
    def _join_genre(names):
        # '홈 > 국내도서 > 소설 > 한국소설' 에서 홈과 매장 구분(…도서)은 장르가 아니다.
        names = [name for name in names if name and name.upper() not in ('홈', 'HOME')]
        if names and names[0].endswith('도서'):
            names = names[1:]
        return ', '.join(names)

    @staticmethod
    def _isbn13(value):
        match = re.search(r'(?<!\d)97[89]\d{10}(?!\d)', str(value or ''))
        return match.group(0) if match else None

    @staticmethod
    def _as_int(value, default):
        try:
            return int(value)
        except (TypeError, ValueError):
            return default
