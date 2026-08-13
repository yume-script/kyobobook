# 교보문고(KyoboBook) 메타데이터 플러그인 — BookOasis 버전

원본 Calibre 플러그인(`Calibre-KyoboBook-Metadata-Source-Plugin`, 2014,
YongSeok Choi)을 [BookOasis 플러그인 가이드](guide_plugins.md) 3장의
폴더 기반 규격(`search`/`apply` 필수 계약)에 맞춰 이식했습니다.

## ⚠️ 2026-08 결정적 수정: 검색이 안 뜨던 원인

실제로 화면에 결과가 뜨는 다른 BookOasis 플러그인(`unified_book`)의 소스를
대조해본 결과, **`search()`는 `{'success': True, 'items': [...]}` 형태가
아니라 아이템 딕셔너리로 이루어진 평범한 `list`를 그대로 반환해야** 한다는
것을 확인했습니다. 이전 버전은 딕셔너리로 감싸서 반환하고 있었고, 코어는
이를 리스트로 인식하지 못해 **요청/파싱은 전부 정상 동작했는데도 화면에는
항상 결과가 0건으로 보였습니다.**

같은 대조 과정에서 각 아이템의 필드 이름과 `books` 테이블의 실제 컬럼명도
확인해 전부 맞춰 고쳤습니다:

| 이전(잘못된 키) | 수정 후(확인된 실제 키) |
| :--- | :--- |
| `cover_url` | `cover` |
| `summary` | `description` (검색결과 아이템 키) / DB 컬럼은 `summary` |
| `pubdate` | `pubDate` (검색결과 아이템 키) / DB 컬럼은 `release_date` |
| `source_url` | `link` (DB 컬럼명도 `link`) |
| (없음) | `source` (예: `"교보문고"`) — 신설 |
| `{'success':bool,'items':list}` | 그냥 `list` — `search()` 반환 형식 자체 수정 |

`apply()`도 `unified_book`의 실제 `UPDATE` 문을 참고해
`title`/`author`/`publisher`/`summary`/`link`/`release_date`/`isbn`/
`cover_image` 컬럼에 맞게 다시 작성했고, `PRAGMA table_info` /
`SHOW COLUMNS`로 실제 존재하는 컬럼만 동적으로 골라 쓰도록 했습니다.
표지 이미지는 URL을 그대로 저장하지 않고 Pillow로 내려받아 webp로 변환한
뒤 `covers/<library_id>/` 아래에 저장하고 그 상대경로를 `cover_image`에
넣습니다(Pillow가 없으면 표지만 건너뛰고 나머지 필드는 정상 적용됩니다 —
`requirements.txt`에 `Pillow`를 추가해 두었으니 플러그인 재설치 시 함께
설치됩니다).

## 무엇이 바뀌었나

| 항목 | Calibre 원본 | BookOasis 버전 |
| :--- | :--- | :--- |
| 베이스 클래스 | `calibre.ebooks.metadata.sources.base.Source` | `plugins.metadata.base.BaseMetadataProvider` |
| 네트워크 | `self.browser`(mechanize) + `Worker(Thread)` 병렬 조회 | `requests`로 검색결과를 순차적으로 상세 조회 |
| 설정 화면 | `config.py`의 Qt(`QGroupBox`, `QCheckBox`, `QSpinBox` 등) | `config_schema` 선언 (number/checkbox 필드) |
| 설정 저장 | `calibre.utils.config.JSONConfig` | 코어가 `settings.PLUGIN_CONFIG_kyobobook`에 저장, `self.get_plugin_config()`로 조회 |
| 메타데이터 반환 | `calibre.ebooks.metadata.book.base.Metadata` 객체를 `result_queue`에 push | `search()`가 `{'success': True, 'items': [...]}` 형태의 dict 반환 |
| DB 반영 | Calibre GUI가 `Metadata` 객체를 직접 적용 | `apply()`에서 `self.get_db_gateway(db_type)`로 `books` 테이블 UPDATE |
| `common_utils.py` | Qt 위젯 모음(설정 다이얼로그용) | 불필요 — BookOasis는 선언적 `config_schema`만 사용하므로 이식하지 않음 |

포함하지 않은 것:

- `config.py`의 Qt `ConfigWidget` — `config_schema`가 동일 역할을 대체합니다.
- `common_utils.py` 전체 — Calibre GUI 전용 위젯 모음이라 BookOasis에서는 쓰이지 않습니다.

## 파일 구성

```text
kyobobook/
  __init__.py     # Provider 클래스를 패키지 이름공간에 노출
  kyobobook.py     # search()/apply() 및 상세페이지 파싱 로직 (원본 __init__.py + worker.py 이식)
  VERSION          # 자동 업데이트용 버전 파일 ("plugin version" 키)
  README.md        # 이 문서
```

## 디버그 로그 (검색이 안 될 때 원인 확인용)

설정 화면에 **"디버그 로그 남기기"** 체크박스(`ENABLE_LOGGING`)가 추가되었습니다.
기본값은 꺼짐(False)이며, 켜두면 다음 정보가 플러그인 폴더의
`plugins/metadata/kyobobook/kyobobook_debug.log`에 기록됩니다.

- `search()`/`apply()` 호출 시각, 검색어, 현재 설정값
- 실제로 호출한 검색 URL과 HTTP 응답 상태코드·최종 URL·본문 길이
- 검색결과 페이지에서 찾은 후보(제목/링크) 개수와 목록
- 후보가 0건일 때: "검색결과 페이지 마크업이 바뀌었거나 차단(403/캡차 등)되었을
  수 있습니다" 같은 원인 힌트
- 상세페이지별 요청 상태코드·본문 길이·파싱된 title/book_id/저자/ISBN/
  출판사/발행일/표지/분류/시리즈/평점 값
- 예외 발생 시 전체 스택 트레이스
- `apply()`가 실제로 실행한 UPDATE 문과 파라미터, 성공/실패 여부

로그 파일은 500KB씩 최대 3개까지 자동 순환(rotate) 보관되므로 무한정
커지지 않습니다. 문제를 재현한 뒤 이 로그 파일을 열어보면 검색이 안 되는
지점(검색 URL 자체가 잘못됐는지, 응답은 왔는데 후보를 못 찾는지, 상세페이지
파싱에서 막히는지)을 바로 확인할 수 있습니다. 로그를 공유해 주시면 그에 맞춰
`_parse_search_results()`(검색 결과 파싱)를 다시 조정하겠습니다.

## 검색/조회 로직

**(2026-08 사이트 개편 이후 구조로 갱신되었습니다 — 자세한 내용은 "2026-08 갱신" 절 참고)**

- 검색 페이지: `https://search.kyobobook.co.kr/search?keyword=<검색어>&gbCode=TOT&target=total`
  (UTF-8 응답. `gbCode=TOT`=통합검색, eBook만 검색하려면 `EBK`/sam은 `SAM`/핫트랙스는 `HTS`)
- 상세 페이지: `https://product.kyobobook.co.kr/detail/<상품코드>` (UTF-8 응답)
- 검색결과 페이지는 `<main>` 안 `<ul class="prod_list"><li class="prod_item">` 목록으로
  서버에서 직접 렌더링되어 있어, 페이지당 제목/ISBN(`data-bid`)/상품코드(`data-pid`)/
  저자(대표저자는 `class="author rep"`)/출판사/발행일을 곧바로 읽을 수 있습니다.
  이 버전은 그중 종이책(`product.kyobobook.co.kr/detail/…`)만 대상으로 하며,
  eBook(`ebook-product.kyobobook.co.kr/…`) 항목은 건너뜁니다.
- `config_schema`의 `MAX_DOWNLOADS`만큼만 상세페이지를 추가로 조회해 책소개/표지/분류
  등을 보완합니다 (원본의 `maxDownloads`와 동일한 역할).
- **이중 안전장치**: 상세페이지 조회가 실패하거나 일부 필드를 못 읽어도, 검색결과
  목록에서 이미 확보한 제목/ISBN/저자/출판사/발행일로 채워 넣거나(`_fill_from_search_hint`)
  아예 그 값만으로 최소 항목을 구성합니다(`_item_from_search_hint`). 즉 상세페이지
  구조가 나중에 또 바뀌어도 검색 자체(제목/저자/ISBN 정도)는 계속 동작합니다.
- 저자/역할 파싱, 발행일 파싱(`YYYY년 M월 D일`), 분류→태그(`▣` 접두사) 변환,
  목차(TOC) 첨부 옵션의 기본 취지는 원본 플러그인과 동일하게 유지했지만,
  실제 xpath는 새 상세페이지/검색결과 구조에 맞춰 다시 작성했습니다.

## `apply()` 동작 (확인된 실제 `books` 테이블 컬럼 기준)

다른 실제 동작하는 플러그인(`unified_book`)의 `apply()` 구현을 참고해
`books` 테이블의 실제 컬럼명을 확인했습니다: `title`, `author`,
`publisher`, `summary`, `link`, `release_date`, `isbn`, `cover_image`,
`cover_updated_at`. `apply()`는 `PRAGMA table_info(books)`(SQLite) 또는
`SHOW COLUMNS FROM books`(MariaDB)로 실제 존재하는 컬럼만 골라 그 컬럼에만
값을 씁니다 — 스키마가 라이브러리마다 조금 달라도 안전하게 동작합니다.

검색결과 아이템의 키(`title`/`author`/`publisher`/`description`/`isbn`/
`cover`/`link`/`pubDate`)는 DB 컬럼명과 이름이 다른 것들이 있습니다
(`description`→`summary`, `pubDate`→`release_date`, `cover`→다운로드 후
`cover_image`). `apply()`가 이 매핑을 처리합니다.

표지(`cover_image`)는 URL을 그대로 저장하지 않고, Pillow로 이미지를
내려받아 webp로 변환한 뒤 `covers/<library_id>/book_<해시>.webp`에 저장하고
그 상대경로(`<library_id>/book_<해시>.webp`)를 DB에 넣습니다 — 다른
플러그인과 동일한 저장 관례입니다. Pillow가 설치되어 있지 않으면 표지만
건너뛰고 나머지 필드(제목/저자/출판사/책소개/링크/발행일/ISBN)는 정상
적용됩니다.

## 설치 및 등록

1. `kyobobook/` 폴더를 BookOasis 서버의 `plugins/metadata/` 아래에 복사합니다.
2. 서버를 재시작합니다.
3. 환경설정 > 플러그인 설정에서 "교보문고 (KyoboBook)"을 활성화하고,
   최대 조회 수 / 분류 태그 / 전체 저자 / 목차 첨부 / 디버그 로그 옵션을 저장합니다.
4. `is_searchable = True`이므로 수동 메타데이터 검색 모달에 자동 노출됩니다.

## 자동 업데이트 설정

`kyobobook.py`의 `update_manifest['raw_base_url']`에 있는
`<org>/<repo>/<branch>`를 실제 배포할 GitHub 저장소 경로로 교체하세요.

```python
"raw_base_url": "https://raw.githubusercontent.com/<org>/<repo>/<branch>/plugins/metadata/kyobobook",
```

새 버전을 배포할 때는 `VERSION` 파일의 `"plugin version"` 값을 올리고,
`raw_base_url`의 파일이 실제로 열리는지(404 아닌지) 확인한 뒤 배포하세요.

## 2026-08 갱신: 교보문고 사이트 개편 대응 (상세페이지 + 검색결과)

교보문고 상세페이지가 예전 EUC-KR 정적 페이지(`detailViewKor.laf?barcode=...`)에서
`https://product.kyobobook.co.kr/detail/<상품코드>` 형태의 Next.js(React)
렌더링 페이지로, 검색결과 페이지도 새 UI(`search.kyobobook.co.kr/search?...`)로
바뀐 것을 실제 페이지 HTML로 확인하고 상세/검색 파싱 로직을 모두 다시 작성했습니다.

### 상세페이지 주요 차이점

- **상품 식별자가 ISBN이 아님**: URL의 `<상품코드>`(예: `S000220308313`)는
  ISBN과 무관한 내부 코드입니다. ISBN은 "기본정보" 표에서 별도로 읽습니다.
- **인코딩이 UTF-8로 통일**: 예전처럼 상세페이지만 EUC-KR로 디코딩하던
  분기 처리가 필요 없어졌습니다.
- **일부 섹션은 클라이언트 렌더링**: 목차(`#contentTable`), 시리즈
  (`#bookSeries`), 평점(`#kloverReview`), 추천 등 다수 섹션이 최초 응답에는
  로딩 스켈레톤만 있고 실제 값은 페이지가 열린 뒤 브라우저가 별도 API를
  호출해 채웁니다. 즉 `requests.get()`으로 받은 정적 HTML에는 값이 없을
  수 있습니다. `_parse_series`/`_parse_rating`/목차 첨부 로직은 있으면
  사용하도록 시도하지만, 대부분의 경우 비어 있을 가능성이 높습니다.
  완전한 지원이 필요하면 Playwright 등 브라우저 렌더링이나 실제 내부
  API 엔드포인트를 알아내 사용해야 합니다.
- **책소개**: HTML 주석 마커 대신 `#bookSimpleIntro`(짧은 홍보문구,
  선택) + `#bookDescription`(본문) div를 그대로 가져옵니다.
- **분류(카테고리)**: 상단 breadcrumb(`ol[aria-label="breadcrumb"]`)에서
  "국내도서/외국도서"를 제외한 나머지 계층을 `▣`로 시작하는 태그로
  변환합니다.
- **저자/역할**: `#author-info`의 각 이름-역할 쌍(예: "세네카 — 저자(글)",
  "하와이 대저택 — 번역")을 읽어, `GET_ALL_AUTHORS`가 꺼져 있으면
  "저자/지음/글/원작" 계열 역할만 주 저자로 채택합니다.

### 검색결과 페이지 주요 차이점

- URL이 `https://search.kyobobook.co.kr/search?keyword=...&gbCode=TOT&target=total`로
  확정되었습니다(과거 `web/search?vPstrKeyWord=...`와 다름).
- 실제 책 목록은 `<main>` 안 `id="result_contents"` → `ul.prod_list` →
  `li.prod_item` 반복 구조로, 검색결과가 서버에서 곧바로 렌더링되어
  있습니다(클라이언트 렌더링 아님). 항목마다:
  - 제목: `a.prod_info` 안 `span[id^="cmdtName_"]`
  - 링크: 같은 `a.prod_info`의 `href` — 종이책은
    `product.kyobobook.co.kr/detail/<코드>`, eBook은 완전히 다른 도메인
    (`ebook-product.kyobobook.co.kr/...`)이라 이 값만으로 종이책 여부가
    명확히 갈립니다. 이 플러그인은 종이책만 대상으로 합니다.
  - ISBN/상품코드: `input.result_checkbox`의 `data-bid`(ISBN) /
    `data-pid`(상품코드, 상세 URL과 동일)
  - 저자: `div.prod_author_info` 안 `a[class*="author"]`. 대표 저자
    (썸네일에 노출되는 1인)는 `class="author rep"`로 표시됨 — 상세페이지의
    "저자(글)/번역" 같은 역할 라벨이 없어도 이 클래스로 주 저자를 가른다.
  - 출판사/발행일: `div.prod_publish` 안 `a` 텍스트 / `span.date` 텍스트
- 상단 헤더(GNB)/배너에도 `event.kyobobook.co.kr/detail/247513`처럼
  "…/detail/…" 형태의 링크가 섞여 있어, 도메인 없이 `/detail/`만으로
  링크를 찾으면 오탐이 났습니다. `<main>` 범위 + `product.kyobobook.co.kr/detail/`
  전체 URL 일치로 좁혀 헤더 이벤트 링크가 섞여도 제외되는 것을 단위
  테스트로 확인했습니다.

실제로 사용자가 제공한 `세네카, 오늘을 빼앗기고 있는 당신에게` 상세페이지와
`사랑하여` 검색결과 페이지(2건의 종이책 + 1건의 eBook 항목 포함) HTML을
기반으로, 검색 → 후보 추출 → 상세조회 → (실패 시 검색결과 값으로 대체)
전체 흐름을 모킹(mock) 테스트로 확인했습니다: 상세조회가 성공하면 상세
필드가 쓰이고, 상세조회가 완전히 실패해도 검색결과의 제목/ISBN/저자/
출판사/발행일만으로 항목이 만들어져 반환됩니다.

## 참고 / 한계

- 이 컨테이너는 `kyobobook.co.kr`로 나가는 네트워크가 허용되어 있지 않아
  실제 사이트를 상대로 한 라이브 요청 테스트는 하지 못했습니다. 대신
  사용자가 제공한 실제 상세페이지·검색결과 페이지 HTML을 저장해두고
  그 안에서 발췌한 대표 조각들로 xpath 단위 테스트 및 `search()` 전체
  흐름의 모킹 테스트를 돌려 통과를 확인했습니다.
- 목차/시리즈/평점은 상세페이지 클라이언트 렌더링 특성상 정적 요청만으로는
  대부분 비어 있을 수 있습니다.
- 표지 이미지는 상세페이지의 `og:image`에서만 가져오며(검색결과 목록의
  썸네일은 JS로 지연 로딩되어 정적 HTML에는 URL이 없음), `HEAD` 요청의
  `Content-Length`로 1000바이트 이하인 이미지(깨진 이미지/기본 noimage)를
  걸러냅니다.
- eBook/sam/핫트랙스 검색결과는 현재 건너뜁니다(종이책 서지정보만 대상).
