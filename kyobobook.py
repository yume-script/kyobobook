# -*- coding: utf-8 -*-
"""
BookOasis Metadata Plugin: KyoboBook (교보문고)

원작: Calibre-KyoboBook-Metadata-Source-Plugin
      2014, YongSeok Choi <sseeookk@gmail.com>
      (Grant Drake의 Goodreads 플러그인을 기반으로 제작)
라이선스: GPL v3

이 파일은 위 Calibre 플러그인(교보문고 검색/식별/표지 다운로드 로직)을
BookOasis 미디어 서버의 "plugins/metadata/{plugin_id}/" 규격에 맞춰
포팅한 것입니다. Calibre 전용 API(Source, Metadata, browser 등)는
모두 제거하고 requests + lxml 조합으로 재작성했습니다.

BookOasis 필수 계약:
    - search(self, db_type, query)
    - apply(self, db_type, book_id, item_data)
"""
import re
import logging
import datetime
import concurrent.futures
from collections import OrderedDict
from urllib.parse import quote, urljoin

import requests
from lxml.html import fromstring, tostring

from plugins.metadata.base import BaseMetadataProvider

logger = logging.getLogger("bookoasis.plugin.kyobobook")

BASE_URL = "http://www.kyobobook.co.kr"
SEARCH_URL = "https://search.kyobobook.co.kr/web/search?vPstrKeyWord={}"
DETAIL_URL_BARCODE_RE = re.compile(r"barcode=([^&]+)")

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

# 원본 __init__.py / worker.py 의 언어 매핑 표를 그대로 이식
_LANG_TABLE = {
    'eng': ('English', 'Englisch', 'ENG'),
    'zho': ('Chinese', 'chinois', 'chi'),
    'fra': ('French', 'Francais', 'FRA'),
    'ita': ('Italian', 'Italiano', 'ITA'),
    'dut': ('Dutch', 'DUT'),
    'deu': ('German', 'Deutsch', 'GER'),
    'spa': ('Spanish', 'Espa\xf1ol', 'Espaniol', 'SPA'),
    'jpn': ('Japanese', '日本語', 'JAP'),
    'por': ('Portuguese', 'Portugues', 'POR'),
    'kor': ('Korean', '한국어', 'KOR'),
}
LANG_MAP = {name: code for code, names in _LANG_TABLE.items() for name in names}

# apply() 에서 books 테이블 실제 컬럼명과 매칭을 시도할 후보 목록.
# 실제 BookOasis 설치본의 books 스키마와 다르면 아래 후보 리스트를
# 프로젝트 상황에 맞게 조정하십시오.
FIELD_CANDIDATES = {
    "title": ["title"],
    "author": ["author", "authors", "author_name"],
    "publisher": ["publisher"],
    "pubdate": ["pubdate", "pub_date", "published_date", "publish_date"],
    "isbn": ["isbn", "isbn13"],
    "comments": ["comments", "description", "summary"],
    "tags": ["tags", "genre", "category"],
    "series": ["series"],
    "series_index": ["series_index", "series_no"],
    "language": ["language", "lang"],
    "cover_url": ["cover_url", "cover"],
}


class KyoboBookMetadataProvider(BaseMetadataProvider):
    """교보문고(kyobobook.co.kr) 메타데이터 검색 플러그인."""

    id = "kyobobook"
    name = "교보문고 (KyoboBook)"
    is_searchable = True

    config_schema = [
        {"key": "MAX_RESULTS", "label": "최대 검색 결과 수 (1=가장 빠름)",
         "type": "number", "default": 5},
        {"key": "GET_CATEGORY_TAGS", "label": "카테고리를 태그로 가져오기",
         "type": "checkbox", "default": True},
        {"key": "GET_ALL_AUTHORS", "label": "모든 참여자(삽화가/편저자 등) 포함",
         "type": "checkbox", "default": False},
        {"key": "APPEND_TOC", "label": "목차가 있으면 책소개에 덧붙이기",
         "type": "checkbox", "default": True},
        {"key": "ENABLE_LOGGING", "label": "로그 남기기",
         "type": "checkbox", "default": False},
    ]

    # 자동 업데이트를 사용하려면 raw_base_url을 실제 저장소 경로로 바꾸십시오.
    update_manifest = {
        "enabled": True,
        "provider": "github-raw",
        "raw_base_url": "https://raw.githubusercontent.com/<org>/<repo>/<branch>/plugins/metadata/kyobobook",
        "files": ["kyobobook.py", "__init__.py", "VERSION"],
        "version_file": "VERSION",
        "version_key": "plugin version",
        "show_sample_update_button": True,
    }

    # ------------------------------------------------------------------
    # 로깅 헬퍼: "로그 남기기" 설정이 켜져 있을 때만 기록
    # ------------------------------------------------------------------

    @staticmethod
    def _log(cfg, level, msg, *args):
        if not bool((cfg or {}).get("ENABLE_LOGGING", False)):
            return
        logger.log(level, "[kyobobook] " + msg, *args)

    # ------------------------------------------------------------------
    # 코어 필수 계약: search / apply
    # ------------------------------------------------------------------

    def search(self, db_type, query):
        q = str(query or "").strip()
        cfg = self.get_plugin_config(db_type, default={})

        if not q:
            self._log(cfg, logging.DEBUG, "빈 검색어로 호출됨 - 즉시 빈 결과 반환")
            return {"success": True, "items": []}

        try:
            max_results = int(cfg.get("MAX_RESULTS", 5) or 5)
        except (TypeError, ValueError):
            max_results = 5
        max_results = max(1, min(max_results, 20))

        session = self._new_session()
        isbn = self._extract_isbn(q)

        self._log(cfg, logging.INFO, "검색 시작: query=%r isbn=%r max_results=%s",
                   q, isbn, max_results)

        try:
            search_url = SEARCH_URL.format(quote(isbn if isbn else q))
            resp = session.get(search_url, timeout=15)
            resp.encoding = "utf-8"
            root = fromstring(resp.text)
        except Exception as e:
            self._log(cfg, logging.ERROR, "검색 요청 실패: %s", e)
            return {"success": False, "error": f"교보문고 검색 요청 실패: {e}"}

        try:
            candidate_urls = self._parse_search_results(root, q, isbn, max_results)
        except Exception as e:
            self._log(cfg, logging.ERROR, "검색 결과 파싱 실패: %s", e)
            return {"success": False, "error": f"검색 결과 파싱 실패: {e}"}

        self._log(cfg, logging.DEBUG, "검색 결과 후보 %d건: %s",
                   len(candidate_urls), candidate_urls)

        if not candidate_urls:
            self._log(cfg, logging.INFO, "검색 결과 없음: query=%r", q)
            return {"success": True, "items": []}

        items = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(candidate_urls))) as pool:
            futures = {
                pool.submit(self._fetch_detail, session, url, cfg): url
                for url in candidate_urls
            }
            for future in concurrent.futures.as_completed(futures):
                url = futures[future]
                try:
                    item = future.result()
                except Exception as e:
                    item = None
                    self._log(cfg, logging.WARNING, "상세 페이지 조회 실패: url=%s error=%s", url, e)
                if item:
                    items.append(item)
                else:
                    self._log(cfg, logging.DEBUG, "상세 페이지에서 아이템을 만들지 못함: url=%s", url)

        # 검색 관련도(원래 목록 순서) 기준으로 재정렬
        order = {url: i for i, url in enumerate(candidate_urls)}
        items.sort(key=lambda it: order.get(it.get("source_url"), 999))

        self._log(cfg, logging.INFO, "검색 완료: query=%r 결과 %d건", q, len(items))
        return {"success": True, "items": items}

    def apply(self, db_type, book_id, item_data):
        cfg = self.get_plugin_config(db_type, default={})

        if not item_data:
            self._log(cfg, logging.WARNING, "apply() 호출되었으나 item_data가 비어있음: book_id=%s", book_id)
            return False, "적용할 메타데이터가 없습니다."

        gateway = self.get_db_gateway(db_type)

        columns = None
        try:
            rows = gateway.fetch_all("PRAGMA table_info(books)")
            columns = {row["name"] for row in rows}
        except Exception as e:
            # 스키마 조회에 실패하면(SQLite가 아니거나 접근 불가) 후보의
            # 첫 번째 이름을 그대로 사용해 최선을 다해 시도합니다.
            columns = None
            self._log(cfg, logging.DEBUG, "books 테이블 스키마 조회 실패, 기본 후보 컬럼 사용: %s", e)

        updates = {}
        for key, candidates in FIELD_CANDIDATES.items():
            value = item_data.get(key)
            if value in (None, "", []):
                continue
            if isinstance(value, list):
                value = ", ".join(str(v) for v in value if v)
                if not value:
                    continue

            target_col = None
            if columns is not None:
                for col in candidates:
                    if col in columns:
                        target_col = col
                        break
            else:
                target_col = candidates[0]

            if target_col:
                updates[target_col] = value

        if not updates:
            self._log(cfg, logging.ERROR,
                       "books 테이블에서 매핑 가능한 컬럼을 찾지 못함: book_id=%s item_keys=%s",
                       book_id, list(item_data.keys()))
            return False, (
                "books 테이블에서 매핑 가능한 컬럼을 찾지 못했습니다. "
                "kyobobook.py 상단의 FIELD_CANDIDATES를 실제 스키마에 맞게 조정하세요."
            )

        set_clause = ", ".join(f"{col} = ?" for col in updates.keys())
        params = list(updates.values()) + [book_id]

        try:
            gateway.execute(f"UPDATE books SET {set_clause} WHERE id = ?", params)
        except Exception as e:
            self._log(cfg, logging.ERROR, "메타데이터 저장 실패: book_id=%s error=%s", book_id, e)
            return False, f"메타데이터 저장 실패: {e}"

        self._log(cfg, logging.INFO, "메타데이터 적용 완료: book_id=%s columns=%s",
                   book_id, list(updates.keys()))
        return True, "교보문고 메타데이터를 적용했습니다."

    # ------------------------------------------------------------------
    # 선택 계약: 도서 컨텍스트 메뉴 (원본 가이드의 naver_book 샘플과 동일한 패턴)
    # ------------------------------------------------------------------

    def get_context_menu_items(self, db_type, context):
        return [
            {
                "id": "open_kyobobook_search",
                "label": "교보문고에서 제목 검색",
                "icon": "fa-solid fa-up-right-from-square",
            }
        ]

    def run_context_menu_action(self, db_type, action_id, context):
        if action_id != "open_kyobobook_search":
            return {"success": False, "error": "지원하지 않는 액션입니다."}

        title = (context or {}).get("book_title") or ""
        book_id = (context or {}).get("book_id")

        if not title and book_id:
            try:
                gateway = self.get_db_gateway(db_type)
                row = gateway.fetch_one("SELECT title FROM books WHERE id = ?", (book_id,))
                if row:
                    title = row["title"] if "title" in row.keys() else row.get("title", "")
            except Exception:
                pass

        if not title:
            return {"success": False, "error": "책 제목을 확인할 수 없습니다."}

        url = SEARCH_URL.format(quote(title))
        return {
            "success": True,
            "message": "교보문고 검색 페이지를 새 탭으로 엽니다.",
            "open_url": url,
        }

    # ------------------------------------------------------------------
    # 내부 헬퍼: HTTP
    # ------------------------------------------------------------------

    @staticmethod
    def _new_session():
        session = requests.Session()
        session.headers.update({
            "User-Agent": USER_AGENT,
            "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8",
        })
        return session

    @staticmethod
    def _extract_isbn(q):
        candidate = re.sub(r"[-\s]", "", q)
        if re.fullmatch(r"\d{13}", candidate):
            return candidate
        if re.fullmatch(r"\d{9}[\dXx]", candidate):
            return candidate.upper()
        return None

    @staticmethod
    def _tokenize(text):
        return [t.lower() for t in re.split(r"\s+", text.strip()) if len(t) > 1]

    # ------------------------------------------------------------------
    # 내부 헬퍼: 검색 결과 목록 파싱 (원본 _parse_search_isbn_results /
    # _parse_search_results 를 통합)
    # ------------------------------------------------------------------

    def _parse_search_results(self, root, orig_query, isbn, max_results):
        results = root.xpath('//div[@class="list_search_result"]//div[@class="title"]/ancestor::tr')
        if not results:
            return []

        query_tokens = [] if isbn else self._tokenize(orig_query)
        urls = OrderedDict()

        for result in results:
            title_nodes = result.xpath('.//div[@class="title"]//a[contains(@href,"/product/detailView")]')
            if not title_nodes:
                continue

            title = re.sub(r"\s{2,}", " ", title_nodes[0].text_content().strip())
            if not title:
                continue
            plain_title = title.rpartition('(')[0].strip() if '(' in title else title

            if not isbn and query_tokens:
                haystack = plain_title.lower()
                author_nodes = result.xpath('.//div[@class="author"]//a')
                authors_text = " ".join(a.text_content().strip() for a in author_nodes).lower()
                if not any(tok in haystack or tok in authors_text for tok in query_tokens):
                    continue

            href = title_nodes[0].get("href")
            if not href:
                continue

            url = urljoin(BASE_URL, href)
            if url not in urls:
                urls[url] = True
            if len(urls) >= max_results:
                break

        return list(urls.keys())

    # ------------------------------------------------------------------
    # 내부 헬퍼: 상세 페이지 파싱 (원본 worker.py 이식)
    # ------------------------------------------------------------------

    def _fetch_detail(self, session, url, cfg):
        try:
            resp = session.get(url, timeout=15)
            resp.encoding = "euc-kr"  # 교보문고 상세 페이지는 EUC-KR
            html_text = resp.text
        except Exception:
            return None

        try:
            root = fromstring(html_text)
        except Exception:
            return None

        title_node = root.xpath("//title")
        if title_node:
            page_title = title_node[0].text_content().strip()
            if not page_title or page_title == "- 인터넷교보문고":
                return None

        if root.xpath('//*[@id="errorMessage"]'):
            return None

        book_id = self._parse_book_id(url)
        title, series, series_index = self._parse_title_series(root)
        authors = self._parse_authors(root, url, cfg)

        if not title or not authors or not book_id:
            return None

        publisher, pub_date = self._parse_publisher_and_date(root)

        return {
            "title": title,
            "author": ", ".join(authors),
            "authors": authors,
            "series": series,
            "series_index": series_index,
            "isbn": self._parse_isbn(root),
            "rating": self._parse_rating(root),
            "comments": self._parse_comments(root, cfg),
            "cover_url": self._parse_cover(session, root),
            "tags": self._parse_tags(root, cfg),
            "language": self._parse_language(root),
            "publisher": publisher,
            "pubdate": pub_date.isoformat() if isinstance(pub_date, datetime.date) else pub_date,
            "source_id": book_id,
            "source_url": url,
        }

    @staticmethod
    def _remove_tags(element, tags):
        if element is None:
            return
        for node in list(element):
            if node.tag in tags:
                element.remove(node)
            else:
                KyoboBookMetadataProvider._remove_tags(node, tags)

    @staticmethod
    def _parse_book_id(url):
        m = DETAIL_URL_BARCODE_RE.search(url)
        return m.group(1) if m else None

    def _parse_title_series(self, root):
        title_node = root.xpath('//div[@class="box_detail_point"]/h1[@class="title"]')
        if not title_node:
            return None, None, None

        self._remove_tags(title_node[0], ["script", "style"])
        title_text = title_node[0].text_content().strip()

        series_node = root.xpath('//div[@class="box_detail_point"]/div[@class="info"]')
        if not series_node:
            return title_text, None, None

        series_info = series_node[0].text_content()
        series_name = None
        series_index = None
        if series_info:
            try:
                parts = series_info.split("|")
                if len(parts) > 1:
                    m = re.search(r"^(.*?)\s+(\d+)$", parts[0].strip())
                    if m:
                        series_name = m.group(1)
                        series_index = m.group(2)
            except Exception:
                pass

        return title_text, series_name, series_index

    def _parse_authors(self, root, url, cfg):
        # "출판사" 라벨 앞에 나오는 노드들을 거꾸로 훑으며 역할(지음/옮김 등)을 배정
        authors_elements = root.xpath("//span[@title='출판사']/preceding-sibling::node()")
        if not authors_elements:
            return []

        authors_type_map = OrderedDict()
        authors_elements = list(reversed(authors_elements))
        contrib = ""

        for el in authors_elements:
            if hasattr(el, "tag"):
                self._remove_tags(el, ["div", "script", "style"])
                if contrib:
                    if el.get("class") != "name":
                        continue
                    splitter = "/" if "detailViewEng" in url else ","
                    splits = re.sub(r"\s{2,}", " ", el.text_content().strip()) \
                        .replace("／", "/").split(splitter)
                    splits.reverse()
                    for s in splits:
                        if "(" in s:
                            s = s.rpartition("(")[0]
                        s = re.sub(r"(\s외|\s편|著 |\[著\]|編 )", "", s).strip()
                        if not s:
                            continue
                        if s in authors_type_map:
                            del authors_type_map[s]
                        authors_type_map[s] = contrib
            else:
                text = str(el).strip()
                if text:
                    contrib = text

        authors_type_map = OrderedDict(reversed(list(authors_type_map.items())))

        get_all_authors = bool(cfg.get("GET_ALL_AUTHORS", False))
        authors = []
        valid_contrib = None
        for a, c in authors_type_map.items():
            if get_all_authors:
                authors.append(a)
            else:
                if not c or c in ("지음", "저자"):
                    authors.append(a)
                elif not authors:
                    authors.append(a)
                    valid_contrib = c
                elif c == valid_contrib:
                    authors.append(a)
                else:
                    break
        return authors

    @staticmethod
    def _parse_isbn(root):
        node = root.xpath('//span[@title="ISBN-13"]')
        if node:
            return node[0].text_content().strip()
        return None

    @staticmethod
    def _parse_rating(root):
        node = root.xpath('//a[@href="#review"]/img')
        if node:
            alt = node[0].get("alt") or ""
            m = re.search(r"5점 만점에 (\d)점", alt)
            if m:
                return int(m.group(1))
        return None

    def _parse_comments(self, root, cfg):
        description_nodes = root.xpath(
            "//*[preceding-sibling::comment()[. = ' *** s:책소개 *** '] "
            "and following-sibling::comment()[. = ' *** //e:책소개 *** ']]"
        )

        comments = ""
        if description_nodes:
            for node in description_nodes:
                comments += tostring(node, method="html", encoding="unicode").strip()
            while "  " in comments:
                comments = comments.replace("  ", " ")

        append_toc = bool(cfg.get("APPEND_TOC", True))
        if append_toc:
            toc_node = root.xpath(
                '//div[@class="box_detail_content"]'
                '/h2[@class="title_detail_basic" and contains(text(),"목차")]'
                "/following-sibling::div"
            )
            if toc_node:
                toc_html = tostring(toc_node[0], method="html", encoding="unicode")
                comments += "<h3>[목차]</h3><div id=\"toc\">" + toc_html + "</div>"

        if comments:
            comments += '<hr /><div><div style="float:right">[kyobobook]</div></div>'
        return comments

    @staticmethod
    def _parse_cover(session, root):
        img_url = None
        node = root.xpath('//meta[@property="og:image"]/@content')
        if node and "noimage" not in node[0]:
            img_url = node[0]

        if not img_url:
            node = root.xpath('//div[@class="cover"]//img/@src')
            if node and "noimage" not in node[0]:
                img_url = node[0]

        if not img_url:
            return None

        # 교보문고는 이미지 링크가 깨져 있는 경우가 있어 존재 여부를 한 번 확인
        try:
            head = session.head(img_url, timeout=10, allow_redirects=True)
            length = int(head.headers.get("Content-Length", 0) or 0)
            if length and length < 1000:
                return None
        except Exception:
            pass

        return img_url

    @staticmethod
    def _parse_tags(root, cfg):
        if not bool(cfg.get("GET_CATEGORY_TAGS", True)):
            return []

        tags = []
        nodes = root.xpath('//div[@class="location_zone pathGroup"]/p[@class="location"]')
        for node in nodes:
            genre = re.sub(r"\s{2,}", " ", node.text_content().strip())
            genre = re.sub(r"^\s*(국내도서|외국도서)\s*>\s*", "", genre)
            tags.append("▣" + ".".join(re.split(r"\s*>\s*", genre)))
        return tags

    def _parse_publisher_and_date(self, root):
        publisher = None
        pub_date = None
        node = root.xpath("//span[@title='출판사']")
        if node:
            link = node[0].xpath(".//a")
            if link:
                publisher = link[0].text_content().strip()

            parent = node[0].getparent()
            if parent is not None:
                date_node = parent.xpath(".//span[@class='date']")
                if date_node:
                    text = date_node[0].text_content().strip()
                    m = re.search(r"(\d{4}년\s*\d{1,2}월\s*\d{1,2}일)", text)
                    if m:
                        pub_date = self._parse_korean_date(m.group(1))
        return publisher, pub_date

    @staticmethod
    def _parse_korean_date(text):
        y = re.search(r"(\d{4})년", text)
        if not y:
            return None
        year = int(y.group(1))
        month = 1
        day = 1
        m = re.search(r"(\d{1,2})월", text)
        if m:
            month = int(m.group(1))
        d = re.search(r"(\d{1,2})일", text)
        if d:
            day = int(d.group(1))
        try:
            return datetime.date(year, month, day)
        except ValueError:
            return None

    @staticmethod
    def _parse_language(root):
        raw = "Korean"
        node = root.xpath('//div[@class="book_info_basic2"]')
        if node:
            m = re.search(r"언어\s?:\s?([^\s]*)", node[0].text_content(), re.I)
            if m:
                raw = m.group(1)
        return LANG_MAP.get(raw, "kor")
