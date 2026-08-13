# -*- coding: utf-8 -*-
"""
BookOasis metadata plugin: KyoboBook (kyobobook.co.kr)

Calibre용 "KyoboBook Metadata Source Plugin"
(2014, YongSeok Choi <sseeookk@gmail.com>,
 Goodreads plugin by Grant Drake 기반)을
BookOasis 플러그인 계약(search/apply, plugins/metadata/guide_plugins.md)에
맞춰 이식한 버전입니다.

== 2026-08 갱신 ==
교보문고 상품 상세페이지가 예전의 EUC-KR
"detailViewKor.laf?barcode=<ISBN>" 정적 페이지에서
"https://product.kyobobook.co.kr/detail/<상품코드>" 형태의
Next.js(React) 렌더링 페이지로 완전히 바뀌었습니다. 주요 변경점:

  1. 상품 식별자가 더 이상 ISBN이 아닙니다. URL의 상품코드(예: S000220308313)는
     ISBN과 무관한 내부 코드이며, ISBN은 페이지 안의 "기본정보" 표에서
     별도로 읽어야 합니다.
  2. 응답 인코딩이 UTF-8입니다 (예전 EUC-KR 아님).
  3. 목차/시리즈/평점/추천 등 다수의 섹션이 최초 HTML에는 로딩
     스켈레톤(shimmer)만 있고, 실제 데이터는 페이지 로드 후 브라우저가
     별도로 호출하는 API에서 채워집니다. 즉 requests.get()으로 받은
     정적 HTML에는 존재하지 않습니다. 이 버전에서는 그런 섹션(시리즈,
     목차, 평점)은 시도는 하되 대체로 비어있을 수 있음을 감안했습니다.
     완전한 지원이 필요하면 브라우저 렌더링(Playwright 등)이나 실제
     내부 API 엔드포인트를 알아내 사용해야 합니다.
  4. 책소개는 더 이상 HTML 주석(`<!-- *** s:책소개 *** -->`)으로
     감싸여 있지 않고 `#bookSimpleIntro`/`#bookDescription` div로
     제공됩니다.
  5. 분류(카테고리)는 상단 breadcrumb(`ol[aria-label="breadcrumb"]`)에서
     읽습니다.

검색 결과 페이지(search.kyobobook.co.kr)의 새 마크업 샘플은 아직 확보하지
못했습니다. search()는 URL 패턴만 새 구조(`/search?keyword=`)로 갱신해
두었고, 결과 파싱은 실제 검색결과 HTML을 받는 대로 다시 맞춰야 합니다.
"""

import contextlib
import hashlib
import logging
import os
import re
import traceback
from datetime import datetime
from io import BytesIO
from logging.handlers import RotatingFileHandler
from urllib.parse import quote, urljoin

import requests
from lxml.html import fromstring, tostring

from plugins.metadata.base import BaseMetadataProvider

# ----------------------------------------------------------------------
# 디버그 로깅
# ----------------------------------------------------------------------
# 설정(config_schema)의 "ENABLE_LOGGING" 체크박스가 켜져 있을 때만 실제로
# 파일에 기록된다. 로그 파일은 이 파일과 같은 폴더(plugins/metadata/kyobobook/)
# 안에 "kyobobook_debug.log"로 생성되며, 500KB씩 최대 3개까지 순환 보관한다.
_LOG_FILE_NAME = 'kyobobook_debug.log'
_logger = logging.getLogger('bookoasis.kyobobook')
_logger.setLevel(logging.DEBUG)
_logger.propagate = False  # 코어 로거로 전파하지 않음 (중복 출력 방지)

if not _logger.handlers:
    try:
        log_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), _LOG_FILE_NAME)
        _handler = RotatingFileHandler(
            log_path, maxBytes=512 * 1024, backupCount=3, encoding='utf-8')
        _handler.setFormatter(logging.Formatter(
            '%(asctime)s [%(levelname)s] %(message)s', datefmt='%Y-%m-%d %H:%M:%S'))
        _logger.addHandler(_handler)
    except Exception:
        # 로그 파일을 만들 수 없는 환경(권한 등)이면 조용히 무시하고
        # stderr로만 내보내는 핸들러를 대신 붙인다.
        _fallback = logging.StreamHandler()
        _fallback.setFormatter(logging.Formatter('[kyobobook] %(levelname)s %(message)s'))
        _logger.addHandler(_fallback)

# 2026-08 기준: 상품 상세 페이지
PRODUCT_BASE_URL = 'https://product.kyobobook.co.kr'
DETAIL_URL = PRODUCT_BASE_URL + '/detail/%s'  # %s = 상품코드 (예: S000220308313), ISBN 아님

# 검색 URL: 사용자가 확인해 준 실제 검색 진입 URL 패턴.
# 예) https://search.kyobobook.co.kr/search?keyword=사랑하여&gbCode=TOT&target=total
#   - gbCode=TOT: 통합검색(교보문고 전체 몰). eBook만 검색하려면 EBK, sam은 SAM, 핫트랙스는 HTS
#     (검색 페이지 상단 <select id="gbCode"> 옵션값과 동일)
#   - target=total: 페이지 내부 hidden input #targetHidden 값과 동일한 통합검색 표시
SEARCH_BASE_URL = 'https://search.kyobobook.co.kr'
SEARCH_URL = SEARCH_BASE_URL + '/search?keyword=%s&gbCode=TOT&target=total'

REQUEST_TIMEOUT = 20
USER_AGENT = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
              'AppleWebKit/537.36 (KHTML, like Gecko) '
              'Chrome/124.0.0.0 Safari/537.36')
HEADERS = {'User-Agent': USER_AGENT, 'Accept-Language': 'ko-KR,ko;q=0.9'}

DEFAULTS = {
    'MAX_DOWNLOADS': 5,
    'GET_CATEGORY': True,
    'GET_ALL_AUTHORS': False,
    'APPEND_TOC': True,
    'ENABLE_LOGGING': False,
}

# 저자 역할 라벨 중 "주 저자"로 취급할 것들.
# (예: 저자(글), 지음, 글, 저자 등 / 번역·그림·엮음·감수 등은 부차 기여자로 취급)
PRIMARY_AUTHOR_ROLES = ('저자', '지음', '글', '저', '원작')


class KyoboBookMetadataProvider(BaseMetadataProvider):
    """BookOasis KyoboBook(교보문고) 메타데이터 플러그인"""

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
            'label': '교보문고 분류를 태그로 추가',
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
            'key': 'APPEND_TOC',
            'label': '상품 상세의 목차를 책소개에 덧붙이기 (가능한 경우)',
            'type': 'checkbox',
            'default': DEFAULTS['APPEND_TOC'],
        },
        {
            'key': 'ENABLE_LOGGING',
            'label': '디버그 로그 남기기 (plugins/metadata/kyobobook/kyobobook_debug.log)',
            'type': 'checkbox',
            'default': DEFAULTS['ENABLE_LOGGING'],
        },
    ]

    # 자동 업데이트 계약: raw_base_url의 <org>/<repo>/<branch>는
    # 실제 배포 저장소 경로로 교체해서 사용하세요.
    update_manifest = {
        'enabled': True,
        'provider': 'github-raw',
        'raw_base_url': (
            'https://raw.githubusercontent.com/<org>/<repo>/<branch>'
            '/plugins/metadata/kyobobook'
        ),
        'files': ['kyobobook.py', '__init__.py', 'VERSION'],
        'version_file': 'VERSION',
        'version_key': 'plugin version',
        'show_sample_update_button': True,
    }

    # ------------------------------------------------------------------
    # 디버그 로깅 헬퍼
    # ------------------------------------------------------------------

    @staticmethod
    def _logging_enabled(cfg):
        return bool(cfg.get('ENABLE_LOGGING', DEFAULTS['ENABLE_LOGGING']))

    @classmethod
    def _log(cls, cfg, level, msg, *args):
        if not cls._logging_enabled(cfg):
            return
        _logger.log(level, msg, *args)

    @classmethod
    def _log_exception(cls, cfg, msg, *args):
        if not cls._logging_enabled(cfg):
            return
        _logger.error(msg, *args)
        _logger.error(traceback.format_exc())

    # ------------------------------------------------------------------
    # 공통 계약: search / apply
    # ------------------------------------------------------------------

    def search(self, db_type, query):
        print(f"[KyoboBookMetadataProvider] search called db_type={db_type!r} query={query!r}")
        q = str(query or '').strip()
        cfg = self.get_plugin_config(db_type, default={})
        print(f"[KyoboBookMetadataProvider] config={cfg!r}")

        self._log(cfg, logging.INFO, '=== search() 시작: db_type=%s query=%r ===', db_type, q)
        if self._logging_enabled(cfg):
            self._log(cfg, logging.DEBUG, '현재 설정: %r', cfg)

        if not q:
            print("[KyoboBookMetadataProvider] empty query, returning empty items")
            self._log(cfg, logging.WARNING, '검색어가 비어 있어 빈 결과를 반환합니다.')
            return []

        max_results = self._as_int(cfg.get('MAX_DOWNLOADS'), DEFAULTS['MAX_DOWNLOADS'])
        max_results = max(1, min(20, max_results))
        self._log(cfg, logging.DEBUG, '최대 상세조회 개수: %d', max_results)

        try:
            root = self._fetch_search_page(q, cfg)
        except Exception as e:
            print(f"[KyoboBookMetadataProvider] search page fetch FAILED: {e!r}")
            import traceback
            print(traceback.format_exc())
            self._log_exception(cfg, '검색 요청 중 예외 발생: query=%r', q)
            return []

        if root is None:
            print("[KyoboBookMetadataProvider] search page response was empty")
            self._log(cfg, logging.WARNING, '검색 응답이 비어 있습니다. (root is None)')
            return []

        candidates = self._parse_search_results(root, cfg)
        print(f"[KyoboBookMetadataProvider] parsed {len(candidates)} candidate(s)")
        self._log(cfg, logging.INFO, '검색결과 후보 %d건 발견', len(candidates))
        if self._logging_enabled(cfg):
            for i, cand in enumerate(candidates[:max_results], 1):
                self._log(cfg, logging.DEBUG, '  후보[%d]: %r isbn=%r -> %s',
                           i, cand.get('title'), cand.get('isbn'), cand.get('detail_url'))

        if not candidates:
            print("[KyoboBookMetadataProvider] 0 candidates — page markup mismatch or blocked?")
            self._log(cfg, logging.WARNING,
                       '검색결과 후보가 0건입니다. 검색결과 페이지 마크업이 바뀌었거나 '
                       '차단(403/캡차 등)되었을 수 있습니다. 로그의 응답 상태/본문 길이를 확인하세요.')
            return []

        items = []
        for cand in candidates:
            if len(items) >= max_results:
                break
            detail_url = cand['detail_url']
            item = None
            try:
                item = self._fetch_detail(detail_url, cfg)
            except Exception as e:
                print(f"[KyoboBookMetadataProvider] detail fetch FAILED for {detail_url!r}: {e!r}")
                # 개별 상세페이지 실패는 건너뛰고 계속 진행
                self._log_exception(cfg, '상세페이지 조회 실패: url=%s', detail_url)

            if item:
                # 상세페이지에서 못 채운 필드는 검색결과 목록에서 이미
                # 확보한 값으로 보완한다.
                self._fill_from_search_hint(item, cand, cfg)
                self._log(cfg, logging.DEBUG, '상세 파싱 성공: title=%r isbn=%r url=%s',
                          item.get('title'), item.get('isbn'), detail_url)
                items.append(item)
            else:
                # 상세페이지 파싱이 완전히 실패해도, 검색결과 목록 자체에
                # 제목/ISBN/저자/출판사/발행일이 이미 있으므로 이것만으로도
                # 최소한의 항목을 만들어 반환한다 (상세 파싱 로직이 사이트
                # 개편으로 깨지더라도 검색 자체는 계속 동작하도록).
                item = self._item_from_search_hint(cand, cfg)
                self._log(cfg, logging.WARNING,
                           '상세 파싱 실패 — 검색결과 정보만으로 대체 항목 생성: url=%s', detail_url)
                items.append(item)

        print(f"[KyoboBookMetadataProvider] search returning {len(items)} item(s)")
        self._log(cfg, logging.INFO, '=== search() 종료: 최종 %d건 반환 ===', len(items))
        return items

    def apply(self, db_type, book_id, item_data):
        print(f"[KyoboBookMetadataProvider] apply called db_type={db_type!r} book_id={book_id!r}")
        cfg = self.get_plugin_config(db_type, default={})
        self._log(cfg, logging.INFO, '=== apply() 시작: db_type=%s book_id=%s ===', db_type, book_id)
        if self._logging_enabled(cfg):
            self._log(cfg, logging.DEBUG, 'item_data: %r', item_data)

        if not item_data:
            self._log(cfg, logging.WARNING, 'item_data가 비어 있어 적용을 건너뜁니다.')
            return False, '적용할 메타데이터가 없습니다.'

        try:
            gateway = self.get_db_gateway(db_type)
        except Exception as e:
            print(f"[KyoboBookMetadataProvider] get_db_gateway FAILED: {e!r}")
            self._log_exception(cfg, 'get_db_gateway 실패: book_id=%s', book_id)
            return False, 'DB 연결 실패: %s' % e

        # books 테이블 실제 컬럼 목록을 확인해 isbn/cover_image 등
        # 없을 수 있는 컬럼에 대한 UPDATE 오류를 피한다. (SQLite/MariaDB
        # 둘 다 지원하기 위해 두 방식을 순서대로 시도)
        def _try_pragma():
            info = gateway.fetch_all("PRAGMA table_info(books)")
            return [row['name'].lower() for row in info] if info else []

        def _try_show_columns():
            info = gateway.fetch_all("SHOW COLUMNS FROM books")
            return [row['Field'].lower() for row in info] if info else []

        columns = []
        for attempt in (_try_pragma, _try_show_columns):
            try:
                columns = attempt()
                if columns:
                    break
            except Exception as e:
                print(f"[KyoboBookMetadataProvider] column introspection attempt failed: {e!r}")
                continue
        self._log(cfg, logging.DEBUG, 'books 테이블 컬럼: %r', columns)

        # 표지 이미지: 원격 URL을 그대로 cover_image 컬럼에 넣지 않고,
        # 다운로드해서 앱의 covers/ 디렉토리에 저장한 상대경로를 넣는다
        # (BookOasis의 다른 메타데이터 플러그인과 동일한 관례).
        cover_rel_path = None
        cover_url = item_data.get('cover')
        if cover_url and 'cover_image' in columns:
            cover_rel_path = self._download_cover(gateway, book_id, cover_url, cfg)

        pub_date = item_data.get('pubDate') or ''

        set_parts = []
        params = []

        def _add(col, value):
            if col in columns or not columns:
                set_parts.append('%s = ?' % col)
                params.append(value)

        if item_data.get('title'):
            _add('title', item_data['title'])
        if item_data.get('author'):
            _add('author', item_data['author'])
        if item_data.get('publisher'):
            _add('publisher', item_data['publisher'])
        if item_data.get('description') and 'summary' in columns:
            _add('summary', item_data['description'])
        if item_data.get('link') and 'link' in columns:
            _add('link', item_data['link'])
        if pub_date and 'release_date' in columns:
            _add('release_date', pub_date)
        if item_data.get('isbn') and 'isbn' in columns:
            _add('isbn', item_data['isbn'])
        if cover_rel_path:
            _add('cover_image', cover_rel_path)
            if 'cover_updated_at' in columns:
                set_parts.append('cover_updated_at = CURRENT_TIMESTAMP')

        if not set_parts:
            self._log(cfg, logging.WARNING, '적용 가능한 필드가 없습니다. item_data=%r', item_data)
            return False, '적용할 메타데이터가 없습니다.'

        try:
            sql = 'UPDATE books SET %s WHERE id = ?' % ', '.join(set_parts)
            self._log(cfg, logging.DEBUG, 'SQL: %s / params=%r', sql, params + [book_id])
            gateway.execute(sql, params + [book_id])
            print(f"[KyoboBookMetadataProvider] apply() DB update OK for book_id={book_id!r}")
            self._log(cfg, logging.INFO, 'apply() 성공: book_id=%s', book_id)
            return True, '[교보문고] 정보가 성공적으로 적용되었습니다.'
        except Exception as e:
            print(f"[KyoboBookMetadataProvider] apply() DB update FAILED: {e!r}")
            self._log_exception(cfg, 'apply() 중 DB 반영 실패: book_id=%s', book_id)
            return False, '메타데이터 적용 실패: %s' % e

    def _download_cover(self, gateway, book_id, cover_url, cfg):
        """표지 이미지를 내려받아 covers/<library_id>/ 아래에 webp로 저장하고,
        DB의 cover_image 컬럼에 넣을 상대경로를 반환한다. Pillow가 없거나
        실패하면 None을 반환한다(적용 자체는 계속 진행됨)."""
        try:
            from PIL import Image
        except ImportError:
            self._log(cfg, logging.WARNING,
                       'Pillow가 설치되어 있지 않아 표지 다운로드를 건너뜁니다. '
                       'requirements.txt에 Pillow를 추가하고 플러그인을 재설치하세요.')
            return None

        try:
            book = gateway.fetch_one(
                'SELECT file_path, library_id FROM books WHERE id = ?', (book_id,))
            if not book:
                return None
            file_path = book['file_path'] if 'file_path' in book.keys() else book.get('file_path')
            library_id = book['library_id'] if 'library_id' in book.keys() else book.get('library_id')

            base_dir = os.path.abspath(
                os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..'))
            covers_dir = os.path.join(base_dir, 'covers', str(library_id))
            os.makedirs(covers_dir, exist_ok=True)

            name_for_hash = os.path.basename(file_path) if file_path else str(book_id)
            book_hash = hashlib.md5(name_for_hash.encode('utf-8')).hexdigest()
            cover_filename = 'book_%s.webp' % book_hash
            dest_path = os.path.join(covers_dir, cover_filename)

            resp = requests.get(cover_url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
            resp.raise_for_status()
            with Image.open(BytesIO(resp.content)) as img:
                img.save(dest_path, 'WEBP', quality=95)

            self._log(cfg, logging.DEBUG, '표지 저장 완료: %s', dest_path)
            return '%s/%s' % (library_id, cover_filename)
        except Exception:
            self._log_exception(cfg, '표지 다운로드/저장 실패: book_id=%s url=%s', book_id, cover_url)
            return None

    # ------------------------------------------------------------------
    # 검색 결과 페이지
    # ------------------------------------------------------------------

    def _fetch_search_page(self, query, cfg):
        url = SEARCH_URL % quote(query)
        print(f"[KyoboBookMetadataProvider] fetching search URL: {url}")
        self._log(cfg, logging.DEBUG, '검색 요청 URL: %s', url)
        resp = requests.get(url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
        print(f"[KyoboBookMetadataProvider] search response status={resp.status_code} "
              f"final_url={resp.url} content-type={resp.headers.get('Content-Type')}")
        self._log(cfg, logging.DEBUG, '검색 응답 status=%s, 최종 URL=%s, Content-Type=%s',
                  resp.status_code, resp.url, resp.headers.get('Content-Type'))
        resp.raise_for_status()
        resp.encoding = 'utf-8'
        raw = resp.text.strip()
        print(f"[KyoboBookMetadataProvider] search response body length: {len(raw)} chars")
        self._log(cfg, logging.DEBUG, '검색 응답 본문 길이: %d자', len(raw))
        if not raw:
            print("[KyoboBookMetadataProvider] search response body is EMPTY")
            self._log(cfg, logging.WARNING, '검색 응답 본문이 비어 있습니다.')
            return None
        return fromstring(raw)

    def _parse_search_results(self, root, cfg=None):
        # 실제 검색결과 페이지(https://search.kyobobook.co.kr/search?keyword=...
        # &gbCode=TOT&target=total) HTML을 받아 확인한 구조:
        #   <main>...<div id="result_contents">...<ul class="prod_list">
        #     <li class="prod_item"> (교보 종이책 / eBook / sam / 핫트랙스가
        #       각각 별도 <li class="prod_item"> 블록으로 반복됨)
        #
        # 각 <li class="prod_item"> 안에서:
        #   - 제목: div.prod_name_group 안의 a.prod_info 안
        #     span[id^="cmdtName_"] (앞의 "[국내도서]" 같은 분류 라벨은 제외됨)
        #   - 링크: 같은 a.prod_info의 href.
        #     종이책은 product.kyobobook.co.kr/detail/<코드>,
        #     eBook은 ebook-product.kyobobook.co.kr/... 로 도메인 자체가 달라서
        #     이 필드값만으로 종이책 여부를 정확히 가른다. (Calibre 서지정보
        #     플러그인 목적상 이 버전은 종이책만 대상으로 한다.)
        #   - ISBN/상품코드: div.prod_item 안 input.result_checkbox의
        #     data-bid(ISBN 바코드) / data-pid(상품코드, 상세페이지 URL과 동일).
        #   - 저자: div.prod_author_info 안 a[class*="author"] 각각의 텍스트.
        #     대표 저자는 class에 "rep"가 포함됨(썸네일에 노출되는 1인).
        #   - 출판사/발행일: div.prod_publish 안 a 텍스트 / span.date 텍스트.
        #
        # 헤더(GNB)/배너의 "…/detail/…" 링크(예: event.kyobobook.co.kr/detail/247513)가
        # 섞여 오탐되지 않도록 <main> 범위 안에서만 찾는다.
        found = []
        seen_urls = set()

        scope = root.xpath('//main') or [root]
        for s in scope:
            items = s.xpath('.//ul[contains(@class,"prod_list")]/li[contains(@class,"prod_item")]')
            if cfg is not None and items:
                self._log(cfg, logging.DEBUG, '<main> 안 li.prod_item %d개 발견', len(items))
            for li in items:
                info_links = li.xpath(
                    './/div[contains(@class,"prod_name_group")]//a[@class="prod_info"]')
                if not info_links:
                    continue
                a = info_links[0]
                href = a.get('href')
                if not href:
                    continue
                detail_url = urljoin(PRODUCT_BASE_URL, href)
                if 'product.kyobobook.co.kr/detail/' not in detail_url:
                    # eBook(ebook-product.kyobobook.co.kr) 등은 이 버전에서는 건너뜀
                    continue
                if detail_url in seen_urls:
                    continue

                title_node = a.xpath('.//span[starts-with(@id,"cmdtName_")]')
                title = re.sub(
                    r'\s{2,}', ' ',
                    (title_node[0].text_content() if title_node else a.text_content()).strip())
                if not title:
                    continue
                seen_urls.add(detail_url)

                checkbox = li.xpath('.//input[contains(@class,"result_checkbox")]')
                isbn = checkbox[0].get('data-bid') if checkbox else None
                product_code = checkbox[0].get('data-pid') if checkbox else None

                authors_rep = []
                authors_all = []
                author_block = li.xpath('.//div[@class="prod_author_info"]')
                if author_block:
                    for aa in author_block[0].xpath('.//a[contains(@class,"author")]'):
                        name = aa.text_content().strip()
                        if not name:
                            continue
                        authors_all.append(name)
                        if 'rep' in (aa.get('class') or '').split():
                            authors_rep.append(name)

                publisher = None
                pubdate_text = None
                pub_node = li.xpath('.//div[@class="prod_publish"]')
                if pub_node:
                    plink = pub_node[0].xpath('.//a')
                    publisher = plink[0].text_content().strip() if plink else None
                    dnode = pub_node[0].xpath('.//span[@class="date"]')
                    pubdate_text = dnode[0].text_content().strip() if dnode else None

                found.append({
                    'title': title,
                    'detail_url': detail_url,
                    'isbn': isbn,
                    'product_code': product_code,
                    'authors_rep': authors_rep,
                    'authors_all': authors_all,
                    'publisher': publisher,
                    'pubdate_text': pubdate_text,
                })

        return found

    def _fill_from_search_hint(self, item, cand, cfg):
        """상세페이지 파싱 결과(item)에서 비어 있는 필드를 검색결과
        목록에서 확보한 값(cand)으로 보완한다."""
        get_all_authors = bool(cfg.get('GET_ALL_AUTHORS', DEFAULTS['GET_ALL_AUTHORS']))
        if not item.get('author'):
            names = cand['authors_all'] if get_all_authors else (
                cand['authors_rep'] or cand['authors_all'][:1])
            if names:
                item['author'] = ', '.join(names)
        if not item.get('isbn') and cand.get('isbn'):
            item['isbn'] = cand['isbn']
        if not item.get('publisher') and cand.get('publisher'):
            item['publisher'] = cand['publisher']
        if not item.get('pubDate') and cand.get('pubdate_text'):
            pub_date = self._parse_korean_date(cand['pubdate_text'])
            if pub_date:
                item['pubDate'] = pub_date.strftime('%Y-%m-%d')

    def _item_from_search_hint(self, cand, cfg):
        """상세페이지 조회/파싱이 완전히 실패했을 때, 검색결과 목록에서
        확보한 정보만으로 최소한의 항목을 구성한다."""
        get_all_authors = bool(cfg.get('GET_ALL_AUTHORS', DEFAULTS['GET_ALL_AUTHORS']))
        names = cand['authors_all'] if get_all_authors else (
            cand['authors_rep'] or cand['authors_all'][:1])

        item = {
            'title': cand['title'],
            'author': ', '.join(names) if names else '',
            'publisher': cand.get('publisher') or '',
            'description': '',
            'isbn': cand.get('isbn') or '',
            'cover': '',
            'link': cand['detail_url'],
            'source': '교보문고',
        }
        if cand.get('pubdate_text'):
            pub_date = self._parse_korean_date(cand['pubdate_text'])
            if pub_date:
                item['pubDate'] = pub_date.strftime('%Y-%m-%d')
        return item

    # ------------------------------------------------------------------
    # 상세 페이지 (product.kyobobook.co.kr/detail/<상품코드>)
    # ------------------------------------------------------------------

    def _fetch_detail(self, url, cfg):
        self._log(cfg, logging.DEBUG, '상세페이지 요청: %s', url)
        resp = requests.get(url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
        self._log(cfg, logging.DEBUG, '상세페이지 응답 status=%s, 최종 URL=%s',
                  resp.status_code, resp.url)
        resp.raise_for_status()
        resp.encoding = 'utf-8'
        raw = resp.text.strip()
        self._log(cfg, logging.DEBUG, '상세페이지 응답 본문 길이: %d자', len(raw))
        if not raw:
            self._log(cfg, logging.WARNING, '상세페이지 응답 본문이 비어 있습니다: %s', url)
            return None
        root = fromstring(raw)

        title_node = root.xpath('//title')
        if title_node:
            page_title = title_node[0].text_content().strip()
            if not page_title:
                self._log(cfg, logging.WARNING, '<title>이 비어 있어 중단합니다: %s', url)
                return None

        book_id = self._parse_book_id(url, root)
        title = self._parse_title(root)
        self._log(cfg, logging.DEBUG, '파싱된 book_id=%r, title=%r', book_id, title)
        if not title or not book_id:
            self._log(cfg, logging.WARNING,
                       'title 또는 book_id를 찾지 못해 이 항목을 건너뜁니다: url=%s '
                       '(title=%r, book_id=%r)', url, title, book_id)
            return None

        authors = self._parse_authors(root, cfg)
        isbn, pubdate_from_table = self._parse_basic_info_table(root)
        publisher, pubdate = self._parse_publisher_and_date(root)
        if not pubdate:
            pubdate = pubdate_from_table
        comments = self._parse_comments(root, cfg)
        cover_url = self._parse_cover(root)
        tags = self._parse_tags(root, cfg)
        series, series_index = self._parse_series(root)
        rating = self._parse_rating(root)
        language = self._parse_language(root)

        item = {
            'title': title,
            'author': ', '.join(authors) if authors else '',
            'publisher': publisher or '',
            'description': comments or '',
            'isbn': isbn or '',
            'cover': cover_url or '',
            'link': url,
            'source': '교보문고',
        }
        # 확인된 핵심 스키마(title/author/publisher/description/isbn/cover/
        # link/source) 외의 부가 필드. 코어가 안 쓰면 무해하게 무시된다.
        if series:
            item['series'] = series
            if series_index:
                item['series_index'] = series_index
        if rating:
            item['rating'] = rating
        if tags:
            item['tags'] = tags
        if pubdate:
            item['pubDate'] = pubdate.strftime('%Y-%m-%d')
        if language:
            item['language'] = language
        item['source_id'] = book_id

        self._log(cfg, logging.DEBUG,
                   '상세 파싱 필드: authors=%r isbn=%r publisher=%r pubdate=%r '
                   'cover=%r tags=%r series=%r rating=%r',
                   authors, isbn, publisher, pubdate, cover_url, tags, series, rating)

        return item

    @staticmethod
    def _parse_book_id(url, root):
        # 상품코드는 canonical 링크 또는 URL 경로의 /detail/<코드> 부분.
        canon = root.xpath('//link[@rel="canonical"]/@href')
        for candidate_url in ([canon[0]] if canon else []) + [url]:
            match = re.search(r'/detail/([^/?#]+)', candidate_url)
            if match:
                return match.group(1)
        return None

    @staticmethod
    def _parse_title(root):
        title_node = root.xpath('//span[@class="prod_title"]')
        if title_node:
            text = title_node[0].text_content().strip()
            if text:
                return text

        # og:title / <title> 폴백 ("... - 교보문고" 접미사 제거)
        og_title = root.xpath('//meta[@property="og:title"]/@content')
        if og_title:
            return re.sub(r'\s*-\s*교보문고\s*$', '', og_title[0]).strip()

        title_node = root.xpath('//title')
        if title_node:
            text = title_node[0].text_content().strip()
            return re.sub(r'\s*-\s*교보문고\s*$', '', text).strip()

        return None

    @staticmethod
    def _parse_authors(root, cfg):
        # <div id="author-info"> 안의 각 <span class="inline-flex ... gap-1">가
        # "이름 + 역할(저자(글)/번역/그림 등)" 한 쌍을 이룬다.
        author_spans = root.xpath(
            '//div[@id="author-info"]'
            '//span[contains(@class,"inline-flex") and contains(@class,"gap-1")'
            ' and .//a]')

        pairs = []  # [(name, role), ...]
        seen = set()
        for span in author_spans:
            name_nodes = span.xpath('.//a')
            if not name_nodes:
                continue
            name = re.sub(r'\s{2,}', ' ', name_nodes[0].text_content().strip())
            if not name or name in seen:
                continue
            role_nodes = span.xpath('.//span[contains(@class,"text-gray-800")]')
            role = role_nodes[0].text_content().strip() if role_nodes else ''
            seen.add(name)
            pairs.append((name, role))

        if not pairs:
            return []

        get_all_authors = bool(cfg.get('GET_ALL_AUTHORS', DEFAULTS['GET_ALL_AUTHORS']))
        if get_all_authors:
            return [name for name, _role in pairs]

        primary = [name for name, role in pairs
                   if not role or any(r in role for r in PRIMARY_AUTHOR_ROLES)]
        if primary:
            return primary
        # 역할이 전부 부차 기여자뿐이면(예: 편역자만 표기) 첫 번째 인물만 사용
        return [pairs[0][0]]

    @staticmethod
    def _parse_basic_info_table(root):
        # <div id="bookBasicInfo"> 표에서 ISBN / 발행(출시)일자를 읽는다.
        isbn = None
        pubdate = None
        rows = root.xpath('//div[@id="bookBasicInfo"]//table//tr')
        for row in rows:
            th = row.xpath('.//th')
            td = row.xpath('.//td')
            if not th or not td:
                continue
            key = th[0].text_content().strip()
            val = re.sub(r'\s{2,}', ' ', td[0].text_content().strip())
            if key == 'ISBN':
                isbn = re.sub(r'[^0-9Xx]', '', val) or val
            elif '발행' in key or '출시' in key:
                pubdate = KyoboBookMetadataProvider._parse_korean_date(val)
        return isbn, pubdate

    @staticmethod
    def _parse_publisher_and_date(root):
        publisher = None
        pub_date = None
        pub_div = root.xpath('//div[@id="publisher-info"]')
        if pub_div:
            pub_link = pub_div[0].xpath('.//a')
            if pub_link:
                publisher = pub_link[0].text_content().strip()
            for span in pub_div[0].xpath('.//span'):
                text = span.text_content().strip()
                if re.search(r'\d{4}년', text):
                    pub_date = KyoboBookMetadataProvider._parse_korean_date(text)
                    break
        return publisher, pub_date

    @staticmethod
    def _parse_korean_date(date_text):
        year_match = re.search(r'(\d{4})년', date_text)
        if not year_match:
            return None
        year = int(year_match.group(1))
        month = 1
        day = 1
        month_match = re.search(r'(\d{1,2})월', date_text)
        if month_match:
            month = int(month_match.group(1))
            day_match = re.search(r'(\d{1,2})일', date_text)
            if day_match:
                day = int(day_match.group(1))
        with contextlib.suppress(Exception):
            return datetime(year, month, day)
        return None

    @staticmethod
    def _parse_comments(root, cfg):
        # #bookSimpleIntro(짧은 홍보문구, 있을 수도/없을 수도) +
        # #bookDescription(본문 소개)을 이어붙인다.
        parts = []
        simple = root.xpath('//div[@id="bookSimpleIntro"]')
        if simple:
            html = tostring(simple[0], method='html', encoding=str)
            if html.strip():
                parts.append(html)

        desc = root.xpath('//div[@id="bookDescription"]')
        if desc:
            html = tostring(desc[0], method='html', encoding=str)
            if html.strip():
                parts.append(html)

        comments = ''.join(parts)
        while '  ' in comments:
            comments = comments.replace('  ', ' ')

        append_toc = bool(cfg.get('APPEND_TOC', DEFAULTS['APPEND_TOC']))
        if append_toc:
            # 목차 섹션(#contentTable)은 대부분 클라이언트 렌더링이라
            # 정적 HTML에는 비어있을 수 있음. 있으면 사용, 없으면 무시.
            toc_node = root.xpath('//*[@id="contentTable"]//ul | //*[@id="contentTable"]//ol')
            if toc_node:
                toc_html = tostring(toc_node[0], method='html', encoding=str)
                comments += '<h3>[목차]</h3><div id="toc">' + toc_html + '</div>'

        if comments:
            comments += '<hr /><div><div style="float:right">[kyobobook]</div></div>'
        return comments

    @staticmethod
    def _parse_cover(root):
        img_url = None
        og_image = root.xpath('//meta[@property="og:image"]/@content')
        if og_image and 'noimage' not in og_image[0]:
            img_url = og_image[0]

        if not img_url:
            return None

        # 깨진 이미지(플레이스홀더) 여부를 Content-Length로 대략 확인.
        with contextlib.suppress(Exception):
            head = requests.head(img_url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
            length = int(head.headers.get('Content-Length', 0) or 0)
            if length and length <= 1000:
                return None

        return img_url

    @staticmethod
    def _parse_tags(root, cfg):
        tags = []
        if not bool(cfg.get('GET_CATEGORY', DEFAULTS['GET_CATEGORY'])):
            return tags

        crumbs = root.xpath('//ol[@aria-label="breadcrumb"]/li/a')
        parts = []
        for a in crumbs:
            text = a.text_content().strip()
            if not text or text in ('국내도서', '외국도서'):
                continue
            # 첫 항목(Home 아이콘 링크)은 텍스트가 없어 위 조건에서 걸러짐
            parts.append(text)

        if parts:
            tags.append('▣' + '.'.join(parts))
        return tags

    @staticmethod
    def _parse_series(root):
        # #bookSeries 섹션은 클라이언트 사이드에서 채워지는 경우가 많아
        # 정적 HTML에서는 대체로 비어있다. 있으면 최선을 다해 읽는다.
        with contextlib.suppress(Exception):
            section = root.xpath('//*[@id="bookSeries"]')
            if section:
                name_node = section[0].xpath('.//h2 | .//a[contains(@href,"series")]')
                if name_node:
                    name = name_node[0].text_content().strip()
                    if name:
                        return name, None
        return None, None

    @staticmethod
    def _parse_rating(root):
        # 평점(klover) 섹션도 클라이언트 렌더링이라 정적 HTML에서는
        # 보통 비어있다. 값이 있는 경우에 한해 대략적으로 시도한다.
        with contextlib.suppress(Exception):
            rating_node = root.xpath(
                '//*[@id="kloverReview"]//*[contains(@class,"rating")]/text()')
            if rating_node:
                match = re.search(r'(\d(\.\d)?)', rating_node[0])
                if match:
                    return float(match.group(1))
        return None

    @staticmethod
    def _parse_language(root):
        # 새 상세페이지에는 별도 "언어" 표기가 보이지 않아 기본값을 한국어로 둔다.
        return 'kor'

    @staticmethod
    def _as_int(value, default):
        try:
            return int(value)
        except (TypeError, ValueError):
            return default
