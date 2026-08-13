# 교보문고(KyoboBook) 메타데이터 플러그인 — BookOasis 버전

원본 Calibre 플러그인(`Calibre-KyoboBook-Metadata-Source-Plugin`, 2014,
YongSeok Choi)을 [BookOasis 플러그인 가이드](guide_plugins.md) 3장의
폴더 기반 규격(`search`/`apply` 필수 계약)에 맞춰 이식했습니다.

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

**(아래 URL은 2026-08 사이트 개편 이후 구조로 갱신되었습니다 — 자세한 내용은
바로 아래 "2026-08 갱신" 절 참고)**

- 검색 페이지: `https://search.kyobobook.co.kr/search?keyword=...&gbCode=TOT&target=total`
  (사용자가 확인해 준 실제 진입 URL. UTF-8 응답, 결과목록 파싱은 아직 추정 구현 — 아래
  "아직 확인하지 못한 부분" 절 참고)
- 상세 페이지: `https://product.kyobobook.co.kr/detail/<상품코드>` (UTF-8 응답)
- `config_schema`의 `MAX_DOWNLOADS`만큼만 검색결과를 상세 조회 (원본의 `maxDownloads`와 동일)
- 저자/역할 파싱, 발행일 파싱(`YYYY년 M월 D일`), 분류→태그(`▣` 접두사) 변환,
  목차(TOC) 첨부 옵션의 기본 취지는 원본 플러그인과 동일하게 유지했지만,
  실제 xpath는 새 상세페이지 구조에 맞춰 다시 작성했습니다.

## 적용(`apply`)에 대한 가정

원본 플러그인은 Calibre GUI가 `Metadata` 객체를 받아 내부적으로 필드를 반영했기 때문에
"DB에 어떻게 쓰는지"에 대한 코드가 없었습니다. 이 버전에서는 `apply()`가
`item_data`에 담긴 `title`/`author`/`publisher`/`summary`/`isbn`/`pubdate`/`language` 값을
`self.get_db_gateway(db_type)`를 통해 `books` 테이블에 직접 `UPDATE`하도록 최소 구현해두었습니다.
실제 `books` 테이블의 컬럼명(특히 저자를 문자열로 저장하는지, 별도 테이블로 관리하는지 등)이
가이드 문서에 명시되어 있지 않으므로, BookOasis 코어의 실제 스키마에 맞춰
`apply()` 내부의 `fields` 매핑을 조정해야 할 수 있습니다.

## 설치 및 등록

1. `kyobobook/` 폴더를 BookOasis 서버의 `plugins/metadata/` 아래에 복사합니다.
2. 서버를 재시작합니다.
3. 환경설정 > 플러그인 설정에서 "교보문고 (KyoboBook)"을 활성화하고,
   최대 조회 수 / 분류 태그 / 전체 저자 / 목차 첨부 옵션을 저장합니다.
4. `is_searchable = True`이므로 수동 메타데이터 검색 모달에 자동 노출됩니다.

## 자동 업데이트 설정

`kyobobook.py`의 `update_manifest['raw_base_url']`에 있는
`<org>/<repo>/<branch>`를 실제 배포할 GitHub 저장소 경로로 교체하세요.

```python
"raw_base_url": "https://raw.githubusercontent.com/<org>/<repo>/<branch>/plugins/metadata/kyobobook",
```

새 버전을 배포할 때는 `VERSION` 파일의 `"plugin version"` 값을 올리고,
`raw_base_url`의 파일이 실제로 열리는지(404 아닌지) 확인한 뒤 배포하세요.

## 2026-08 갱신: 교보문고 상품 상세페이지 구조 변경 반영

교보문고 상세페이지가 예전 EUC-KR 정적 페이지(`detailViewKor.laf?barcode=...`)에서
`https://product.kyobobook.co.kr/detail/<상품코드>` 형태의 Next.js(React)
렌더링 페이지로 완전히 바뀐 것을 실제 페이지 HTML로 확인하고 파싱 로직을
다시 작성했습니다.

주요 차이점:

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

실제로 사용자가 제공한 `세네카, 오늘을 빼앗기고 있는 당신에게` 상세페이지
HTML을 기반으로 제목/저자/출판사/발행일/ISBN/표지/분류/책소개 xpath가
정상 동작함을 확인했습니다.

### 아직 확인하지 못한 부분: 검색 결과 목록 마크업

검색 URL은 사용자가 확인해 준 실제 진입 URL로 확정했습니다:

```
https://search.kyobobook.co.kr/search?keyword=<검색어>&gbCode=TOT&target=total
```

- `gbCode=TOT`: 통합검색(교보문고 도서 전체). eBook만 검색하려면 `EBK`,
  sam은 `SAM`, 핫트랙스는 `HTS` (검색창 `<select id="gbCode">` 옵션값과 동일)
- `target=total`: 페이지 내부 hidden input `#targetHidden`과 동일한 통합검색 표시

받아본 검색결과 페이지 HTML에서 다음까지는 확인했습니다:

- 실제 페이지는 `<main class="container_wrapper">` 안에
  `<section id="contents" class="contents_wrap search_v2">` 형태로 결과
  영역을 감싸고 있고, 카테고리 필터 트리(`filter_area`)가 먼저 나옵니다.
- 상단 헤더(GNB)/배너에도 `event.kyobobook.co.kr/detail/247513`처럼
  "…/detail/…" 형태의 링크가 섞여 있어, 도메인 없이 `/detail/`만으로
  링크를 찾으면 오탐이 납니다. 그래서 `_parse_search_results()`는
  **`<main>` 안쪽만, `product.kyobobook.co.kr/detail/`로 시작하는
  링크만** 상품 상세로 인정하도록 좁혀 두었습니다(헤더 이벤트 링크가
  섞여 있어도 제외됨을 단위 테스트로 확인).

다만 정작 **책 목록(썸네일/제목/저자/가격이 들어있는 개별 상품 카드)의
실제 마크업은 아직 받지 못했습니다** — 보내주신 HTML이 카테고리
필터 트리 중간에서 끊겨 있어 목록 부분이 포함되지 않았습니다.
`_parse_search_results()`는 지금은 `<main>` 안에서 위 조건에 맞는
링크를 폭넓게 모으는 방식이라, 실제로 몇 건이 잡히는지/제목이
정확히 추출되는지는 목록 HTML을 봐야 확정할 수 있습니다.
검색결과 페이지 HTML을 필터 영역 아래(예상되는 `id="result_contents"`
또는 그 부근)까지 포함해서 다시 보내주시면, 정확한 컨테이너·제목·
저자·가격 xpath로 다시 좁혀드리겠습니다.

## 참고 / 한계

- 이 컨테이너는 `kyobobook.co.kr`로 나가는 네트워크가 허용되어 있지 않아
  실제 사이트를 상대로 한 라이브 요청 테스트는 하지 못했습니다. 대신
  사용자가 제공한 실제 상세페이지 HTML을 저장해두고 그 안에서 발췌한
  대표 조각들로 xpath 단위 테스트(제목/저자/역할/ISBN/발행일/출판사/
  표지/분류/책소개)를 돌려 통과를 확인했습니다.
- 목차/시리즈/평점은 위에서 설명한 클라이언트 렌더링 특성상 정적 요청만으로는
  대부분 비어 있을 수 있습니다.
- 표지 이미지 유효성 검사는 `HEAD` 요청의 `Content-Length`로 1000바이트
  이하인 이미지(깨진 이미지/기본 noimage)를 걸러냅니다.
- 검색 결과 파싱은 위 "아직 확인하지 못한 부분"을 참고하세요.
