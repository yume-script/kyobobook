# KyoboBook 메타데이터 플러그인 (BookOasis)

교보문고(kyobobook.co.kr)에서 책 제목/저자/ISBN으로 검색해 제목, 저자, 출판사,
출간일, ISBN, 평점, 책소개(+목차), 표지, 장르 태그를 가져오는 BookOasis
메타데이터 플러그인입니다.

원작: [Calibre-KyoboBook-Metadata-Source-Plugin](https://github.com/sseeookk/Calibre-KyoboBook-Metadata-Source-Plugin)
(2014, YongSeok Choi, GPL v3, Grant Drake의 Goodreads 플러그인 기반) 을
BookOasis 플러그인 규격(`plugins/metadata/{plugin_id}/`)에 맞춰 이식했습니다.

## 설치

1. 이 폴더 전체를 서버의 `plugins/metadata/kyobobook/` 아래에 복사합니다.
   ```text
   plugins/metadata/
     kyobobook/
       __init__.py
       kyobobook.py
       VERSION
       requirements.txt
       README.md
   ```
2. 서버를 재시작합니다. (`requirements.txt`의 `requests`, `lxml`이 플러그인
   전용 `libs/` 폴더에 자동 설치됩니다.)
3. 환경설정 > 플러그인 설정에서 "교보문고 (KyoboBook)"를 활성화합니다.
4. 필요하면 옵션을 조정합니다.
   - 최대 검색 결과 수 (기본 5)
   - 카테고리를 태그로 가져오기 (기본 켜짐)
   - 모든 참여자(삽화가/편저자 등) 포함 (기본 꺼짐 — 주 저자만 가져옴)
   - 목차가 있으면 책소개에 덧붙이기 (기본 켜짐)
   - 로그 남기기 (기본 꺼짐) — 켜면 검색/적용 과정을 파이썬 표준 `logging`
     (`bookoasis.plugin.kyobobook` 로거)으로 기록합니다. 꺼져 있으면 아무것도
     기록하지 않습니다.
5. 도서의 "메타데이터 검색" 모달에서 KyoboBook을 선택해 검색/적용합니다.

## 원본 대비 변경 사항

- Calibre 전용 API(`Source`, `Metadata`, `browser`, `calibre_plugins.*` 설정
  저장소, PyQt 설정 화면)를 모두 제거하고, `requests` + `lxml`만으로
  동작하도록 재작성했습니다.
- Calibre의 `identify()`/`download_cover()`(비동기 Worker 스레드 다중 요청)
  구조는 `search()` 안에서 `ThreadPoolExecutor`로 대체했습니다.
- 검색 결과 매칭(제목/저자 토큰 비교), 상세 페이지의 제목/시리즈/저자/ISBN/
  평점/책소개(+목차)/표지/장르 태그/출판사·출간일/언어 파싱 로직은 원본
  `worker.py`, `__init__.py`의 XPath 규칙을 그대로 이식했습니다.
- Calibre의 `plugin_prefs`(JSONConfig) 설정 저장 방식은 BookOasis의
  `config_schema` + `self.get_plugin_config()`로 교체했습니다.
- `apply()`는 `books` 테이블의 실제 컬럼을 `PRAGMA table_info(books)`로
  조회해 아래 표의 후보 컬럼명과 매칭되는 것만 UPDATE합니다. **실제 설치본의
  `books` 스키마가 다르면 `kyobobook.py` 상단의 `FIELD_CANDIDATES`를
  프로젝트 상황에 맞게 수정하세요.**
- 표지는 파일로 내려받아 저장하는 대신 `cover_url`(원격 이미지 URL)만
  반환합니다. 실제 표지 다운로드/저장 파이프라인은 BookOasis 코어의 방식에
  맞춰 별도로 연결해야 합니다.
- 컨텍스트 메뉴에 "교보문고에서 제목 검색"(새 탭으로 검색 페이지 열기)
  항목을 추가했습니다. (가이드의 `naver_book` 샘플과 동일한 패턴)

## search() 결과 아이템 스키마

```json
{
  "title": "나의 문화유산답사기 1",
  "author": "유홍준",
  "authors": ["유홍준"],
  "series": "나의 문화유산답사기",
  "series_index": "1",
  "isbn": "9788936470111",
  "rating": 4,
  "comments": "<p>...책소개 HTML...</p><h3>[목차]</h3>...",
  "cover_url": "http://image.kyobobook.co.kr/images/book/xlarge/....jpg",
  "tags": ["▣국내도서.역사"],
  "language": "kor",
  "publisher": "창비",
  "pubdate": "2011-05-25",
  "source_id": "9788936470111",
  "source_url": "http://www.kyobobook.co.kr/product/detailViewKor.laf?barcode=..."
}
```

## FIELD_CANDIDATES (apply 매핑 대상)

| 내부 키 | 후보 컬럼명 |
| --- | --- |
| title | title |
| author | author, authors, author_name |
| publisher | publisher |
| pubdate | pubdate, pub_date, published_date, publish_date |
| isbn | isbn, isbn13 |
| comments | comments, description, summary |
| tags | tags, genre, category |
| series | series |
| series_index | series_index, series_no |
| language | language, lang |
| cover_url | cover_url, cover |

## 라이선스

GPL v3 (원작 라이선스 유지)
