#!/usr/bin/env python3
"""
KRA 한국 경마 퀀트 수집·계산기 (kra_quant_collector.py - v3.0 통합 업그레이드)

[v3.0 핵심 업그레이드]
1. 6대 기존 버그/한계 완전 해결:
   - 신마·미출전마 tasf=75.0 왜곡 해소 (주행심사 15056974 + 경주 평균·레이팅 보정)
   - 경마장(서울/부경/제주)×거리별 표준 기준 기록 + 함수율·부담중량 보정 speed_rating
   - 1전마 '피로반동' 오탐 버그 수정 (len(valid_speeds) >= 2 필수)
   - fsi(막판버팀) 상한 포화(116.7%) 해제 및 초반/막판 비율 반영
   - 함수율 6% 하드코딩 해제 (경주로현황자료 15161578 실측 연동)
   - API 페이지네이션(pageNo 루프) 추가 및 35건 D1 안전 청킹 유지
2. 2026 신규 KRA 공공 API 7종 안전 연동 (실패 시 자동 폴백):
   - 15161578 경주로현황자료관리 (함수율·모래두께·모래보충일)
   - 15160316 출전표정보 (장구 +/-, 취소/기수변경, 실제 조교횟수, 출전주기, 중량증감)
   - 15058399 마필·기수·조교사 통산경주기록 (기수·조교사 최근 6개월/1년 승률·복승률)
   - 15056974 주행심사 상세결과 (신마·휴양마 심사 주파기록)
   - 15058559 확정배당율 통합 정보 (일요일 사후 ROI 검증용 전 승식 확정배당)
   - 15159633 경주마 부상예측 변수 목록 (구보·습보·수영훈련·휴양기간 보강)
   - 15173128 경마기수변경정보 (4개 경마장 통합 당일 기수변경)
3. 3계층 역할 자동 판별 + 3~4조합 초압축 전략 탑재:
   - 진짜 축(Core) / 위험 인기마(Fade) / 중배당 가치마(Value 2두) / 조건부 조커(Joker 0~1두)
   - 장거리(1700m+) 55kg↑ 고부중 페널티, 마체중 급변(±12kg↑), 기수 업그레이드, 장구 교체 반영
"""

import argparse
import datetime as dt
import math
import os
import re
import sys
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import unquote

import requests

# ============================================================================
# 공공데이터포털 한국마사회 Open API 엔드포인트 (총 9종)
# ============================================================================
KRA_ENTRY_SHEET_URL = "https://apis.data.go.kr/B551015/API26_2/entrySheet_2"          # 출전표 상세정보 (15058677)
KRA_RACE_RESULT_URL = "https://apis.data.go.kr/B551015/API214_1/RaceDetailResult_1"   # 경주별상세성적표 (15089492)

KRA_TRACK_STATUS_URL = "https://apis.data.go.kr/B551015/API43/trckCrsDat"             # 경주로현황자료관리 (15161578)
KRA_CHULMA_INFO_URL = "https://apis.data.go.kr/B551015/API78/chulmainfo"              # 출전표정보 (15160316)
KRA_TOTAL_RECORD_URL = "https://apis.data.go.kr/B551015/API27_1/totalRecord_1"        # 마필·기수·조교사 통산경주기록 (15058399)
KRA_RIDING_TEST_URL = "https://apis.data.go.kr/B551015/API20_1/ridingTestResult_1"    # 주행심사 상세결과 (15056974)
KRA_DIVIDEND_URL = "https://apis.data.go.kr/B551015/API160_1/integratedInfo_1"        # 확정배당율 통합 정보 (15058559)
KRA_INJURY_FEAT_URL = "https://apis.data.go.kr/B551015/API149/rchrBrkdnPrdc"          # 경주마 부상예측 변수 목록 (15159633)
KRA_JOCKEY_CHG_URL = "https://apis.data.go.kr/B551015/API48/jksubtInfo"               # 경마기수변경정보 (15173128)

KST = dt.timezone(dt.timedelta(hours=9))
MEET_NAMES = {1: "서울", 2: "제주", 3: "부경"}
SYNC_HTTP_CHUNK_SIZE = 35  # Cloudflare D1 무료 플랜(호출당 50쿼리 제한) 안전 청크

# 경마장×거리별 표준 기준 기록(초, 양호 주로 함수율 7% / 부담중량 54kg 기준)
# 서울(1), 부경(3): 더러브렛 기준 / 제주(2): 제주마·한라마 특성 반영
PAR_TIMES: Dict[int, Dict[int, float]] = {
    1: {  # 서울
        1000: 61.2, 1200: 74.0, 1300: 80.6, 1400: 87.3,
        1600: 101.2, 1700: 109.6, 1800: 116.5, 1900: 123.5, 2000: 130.5, 2300: 151.5,
    },
    3: {  # 부경 (서울 대비 평균 0.4~0.8초 빠름)
        1000: 60.6, 1200: 73.4, 1300: 80.0, 1400: 86.6,
        1600: 100.4, 1700: 108.8, 1800: 115.6, 1900: 122.6, 2000: 129.5, 2200: 143.8,
    },
    2: {  # 제주 (v3.6 2026 제주마 실측 기준 현실화: 900m→1000m/1110m 왜곡 해소)
        400: 31.5, 800: 64.5, 900: 72.5, 1000: 84.0,
        1110: 93.5, 1200: 102.0, 1400: 120.5, 1610: 139.5, 1700: 148.0, 1800: 157.5,
    },
}

_USE_WORKER_PROXY = False

BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Connection": "close",
}


# ============================================================================
# 기본 파싱·보정 유틸리티
# ============================================================================

def get_clean_service_key() -> str:
    """Encoding/Decoding 어느 키를 넣어도 이중 인코딩(%252B)을 방지합니다."""
    raw = os.environ.get("DATA_GO_KR_KEY", "").strip()
    if not raw:
        raise RuntimeError("환경변수 DATA_GO_KR_KEY가 설정되지 않았습니다.")
    return unquote(raw)


def safe_float(val: Any, default: Optional[float] = None) -> Optional[float]:
    try:
        if val is None or str(val).strip() == "":
            return default
        return float(str(val).replace(",", "").strip())
    except (TypeError, ValueError):
        return default


def safe_int(val: Any, default: int = 0) -> int:
    try:
        if val is None or str(val).strip() == "":
            return default
        return int(float(str(val).replace(",", "").strip()))
    except (TypeError, ValueError):
        return default


def parse_race_time(val: Any) -> Optional[float]:
    """주파기록이 '73.4'(초) 또는 '1:13.4'(분:초) 어느 형식으로 와도 초(float)로 변환합니다."""
    if val is None:
        return None
    s = str(val).strip()
    if not s:
        return None
    if ":" in s:
        parts = s.split(":")
        try:
            if len(parts) == 2:
                return round(float(parts[0]) * 60.0 + float(parts[1]), 2)
        except ValueError:
            return None
    return safe_float(s)


def extract_first_float(row: Dict[str, Any], keys: List[str]) -> Optional[float]:
    for k in keys:
        val = safe_float(row.get(k))
        if val is not None and val > 0:
            return val
    return None


def parse_horse_weight_with_diff(val: Any) -> Tuple[Optional[float], Optional[float]]:
    """마체중 '485(+12)' 또는 '485(-6)' 문자열에서 (체중, 증감) 튜플을 추출합니다."""
    if val is None:
        return None, None
    s = str(val).strip()
    if not s:
        return None, None
    base_str = s.split("(")[0].strip()
    w = safe_float(base_str)
    weight = w if (w is not None and w >= 200.0) else None
    diff = None
    m = re.search(r"\(([+-]?\d+(?:\.\d+)?)\)", s)
    if m:
        diff = safe_float(m.group(1))
    return weight, diff


def parse_moisture_from_track(track_str: Any) -> Optional[int]:
    """주로 문자열 '다습(12%)' 또는 '포화(16%)'에서 정수 함수율(%)을 추출합니다."""
    if not track_str:
        return None
    s = str(track_str)
    m = re.search(r"(\d{1,2})\s*%", s)
    if m:
        return int(m.group(1))
    if "불량" in s:
        return 20
    if "포화" in s:
        return 16
    if "다습" in s:
        return 12
    if "양호" in s:
        return 7
    if "건조" in s:
        return 4
    return None


def moisture_to_label(moisture: int) -> str:
    if moisture >= 20:
        return f"불량({moisture}%)"
    if moisture >= 15:
        return f"포화({moisture}%)"
    if moisture >= 10:
        return f"다습({moisture}%)"
    if moisture >= 6:
        return f"양호({moisture}%)"
    return f"건조({moisture}%)"


def get_par_time(meet: int, dist: int) -> float:
    """경마장×거리별 표준 기준 기록(초)을 선형 보간으로 반환합니다."""
    table = PAR_TIMES.get(meet, PAR_TIMES[1])
    if dist in table:
        return table[dist]
    dists = sorted(table.keys())
    if dist <= dists[0]:
        return table[dists[0]] * (dist / max(dists[0], 1))
    if dist >= dists[-1]:
        return table[dists[-1]] * (dist / max(dists[-1], 1))
    for i in range(len(dists) - 1):
        d1, d2 = dists[i], dists[i + 1]
        if d1 <= dist <= d2:
            ratio = (dist - d1) / (d2 - d1)
            return table[d1] + (table[d2] - table[d1]) * ratio
    return dist / 16.0


def calc_speed_rating(
    rc_time: Optional[float],
    dist: int,
    meet: int,
    moisture: Optional[int] = None,
    wg_budam: Optional[float] = None,
) -> Optional[float]:
    """
    경마장·거리별 기준 기록 + 함수율(한국 모래주로 특성) + 부담중량 보정 스피드 지수.
    - 기준 기록과 동일하면 90.0점, 0.1초 빠를 때마다 +0.4점 (상한 115.0, 하한 45.0).
    - 한국 모래주로는 함수율이 높을수록 빨라지므로(양호 7% 대비 1%당 약 0.08초 단축),
      함수율 높은 날 기록에는 소폭 시간 가산(+)해 공정 비교.
    - 부담중량 54kg 기준 1kg 증량당 약 0.07초 불리하므로 소폭 보정.
    """
    if not rc_time or rc_time <= 10.0 or dist <= 0:
        return None
    par = get_par_time(meet, dist)
    adj_time = rc_time

    # 1) 주로 함수율 보정 (기준 7%, 거리 비례)
    if moisture is not None:
        dist_scale = dist / 1200.0
        # 함수율이 높으면 빨라지므로 중립(7%) 환산 시 시간을 더해줌
        adj_time += (moisture - 7) * 0.075 * dist_scale

    # 2) 부담중량 보정 (54kg 기준, 무거울수록 유리하게 시간 차감)
    if wg_budam is not None and 45.0 <= wg_budam <= 65.0:
        adj_time -= (wg_budam - 54.0) * 0.065

    raw_score = 90.0 + (par - adj_time) * 4.0
    return round(max(45.0, min(115.0, raw_score)), 1)


def calc_fair_probs(win_odds: List[Optional[float]], power: float = 1.15) -> List[float]:
    """단승 배당률 목록에서 마진 제거 + Favorite-Longshot Bias 보정 공정 승률(합계 1.0)을 산출합니다."""
    raw_implied: List[float] = []
    for odd in win_odds:
        val = safe_float(odd, 0.0) or 0.0
        raw_implied.append((1.0 / val) ** power if val > 1.0 else 0.0)

    total = sum(raw_implied)
    if total <= 0.0:
        return [round(1.0 / len(win_odds), 4) for _ in win_odds] if win_odds else []
    return [round(p / total, 4) for p in raw_implied]


def eb_shrink_rate(wins: int, starts: int, prior_rate: float, prior_weight: float = 25.0) -> float:
    """소표본 노이즈를 줄이는 Empirical Bayes 축소 승률/복승률(%)."""
    return round(((wins + prior_rate * prior_weight) / max(starts + prior_weight, 1.0)) * 100.0, 1)


# ============================================================================
# KRA API 호출 (자동 페이지네이션 + Worker 프록시 자동 전환 + 안전 폴백)
# ============================================================================

def _http_get_kra(
    url: str,
    params: Dict[str, Any],
    worker_url: str = "",
    admin_key: str = "",
) -> Dict[str, Any]:
    global _USE_WORKER_PROXY
    resp = None
    if not _USE_WORKER_PROXY:
        last_err = None
        for attempt in range(2):
            try:
                resp = requests.get(url, params=params, headers=BROWSER_HEADERS, timeout=15)
                break
            except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as exc:
                last_err = exc
                print(f"[WARN] 직접 호출 실패 ({attempt + 1}/2) url={url}: {exc}")
                time.sleep(1.5)
        if resp is None:
            if worker_url and admin_key:
                print("[INFO] GitHub Actions 직접 접속 차단 감지 -> Cloudflare Worker 프록시 경유로 자동 전환합니다.")
                _USE_WORKER_PROXY = True
            else:
                raise last_err

    if _USE_WORKER_PROXY:
        proxy_endpoint = f"{worker_url.rstrip('/')}/api/admin/kra-proxy"
        last_proxy_err = None
        for attempt in range(2):
            try:
                resp = requests.post(
                    proxy_endpoint,
                    headers={"X-Admin-Key": admin_key, "Content-Type": "application/json"},
                    json={"url": url, "params": params},
                    timeout=45,
                )
                if resp.status_code in (502, 503, 504, 522, 524) and attempt == 0:
                    print(f"[WARN] 프록시 일시 오류 HTTP {resp.status_code} -> 2초 후 재시도 ({url})")
                    time.sleep(2.0)
                    continue
                break
            except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as exc:
                last_proxy_err = exc
                if attempt == 0:
                    print(f"[WARN] 프록시 타임아웃/연결 지연 (1/2) -> 2초 후 재시도 ({url}): {exc}")
                    time.sleep(2.0)
                else:
                    raise last_proxy_err

    if resp.status_code != 200:
        preview = (resp.text or "")[:250].replace("\n", " ")
        raise RuntimeError(f"KRA API HTTP {resp.status_code} ({url}): {preview}")

    try:
        return resp.json()
    except ValueError as exc:
        preview = (resp.text or "")[:250].replace("\n", " ")
        raise RuntimeError(f"KRA API JSON 파싱 실패 ({url}): {preview}") from exc


def fetch_kra_api_paginated(
    url: str,
    extra_params: Dict[str, Any],
    service_key: str,
    worker_url: str = "",
    admin_key: str = "",
    num_of_rows: int = 300,
    max_pages: int = 5,
) -> List[Dict[str, Any]]:
    """페이지네이션을 지원하는 범용 KRA Open API 조회 함수."""
    all_items: List[Dict[str, Any]] = []
    for page_no in range(1, max_pages + 1):
        params = {
            "serviceKey": service_key,
            "pageNo": str(page_no),
            "numOfRows": str(num_of_rows),
            "_type": "json",
        }
        params.update(extra_params)

        data = _http_get_kra(url, params, worker_url, admin_key)
        header = data.get("response", {}).get("header", {})
        result_code = str(header.get("resultCode") or "")
        if result_code and result_code not in ("00", "0"):
            raise RuntimeError(f"KRA API 오류코드 {result_code}: {header.get('resultMsg')}")

        body = data.get("response", {}).get("body", {})
        total_count = safe_int(body.get("totalCount"), 0)
        items = body.get("items", {})
        if not items:
            break
        item_list = items.get("item", [])
        if isinstance(item_list, dict):
            batch = [item_list]
        elif isinstance(item_list, list):
            batch = item_list
        else:
            batch = []

        all_items.extend(batch)
        if not batch or len(all_items) >= total_count or len(batch) < num_of_rows:
            break
    return all_items


def fetch_kra_api(
    url: str,
    rc_date: str,
    meet: int,
    service_key: str,
    worker_url: str = "",
    admin_key: str = "",
) -> List[Dict[str, Any]]:
    return fetch_kra_api_paginated(
        url,
        {"rc_date": rc_date, "meet": str(meet)},
        service_key,
        worker_url,
        admin_key,
    )


def fetch_kra_api_safe(
    label: str,
    url: str,
    extra_params: Dict[str, Any],
    service_key: str,
    worker_url: str = "",
    admin_key: str = "",
    num_of_rows: int = 300,
    max_pages: int = 3,
) -> List[Dict[str, Any]]:
    """보조/신규 API 호출용 안전 래퍼 (실패해도 전체 동기화를 중단하지 않음)."""
    try:
        return fetch_kra_api_paginated(
            url, extra_params, service_key, worker_url, admin_key,
            num_of_rows=num_of_rows, max_pages=max_pages,
        )
    except Exception as exc:
        print(f"[WARN] 보조 API({label}) 조회 생략: {exc}")
        return []


# ============================================================================
# 신규 7종 API 보강 데이터 수집기
# ============================================================================

def fetch_track_status(
    rc_date: str, meet: int, service_key: str, worker_url: str, admin_key: str
) -> Dict[str, Any]:
    """15161578 경주로현황자료관리에서 당일 실제 함수율·모래두께를 조회합니다."""
    rows = fetch_kra_api_safe(
        f"경주로현황_{rc_date}_{meet}",
        KRA_TRACK_STATUS_URL,
        {"meet": str(meet), "meas_date": rc_date},
        service_key, worker_url, admin_key,
        num_of_rows=50, max_pages=1,
    )
    if not rows:
        return {"moisture": None, "sandAvg": None, "sandDate": ""}

    # 당일 날짜와 일치하는 가장 최신 측정 시각 행 선택
    matched = [r for r in rows if str(r.get("measDate") or r.get("rcDate") or "").replace("-", "") == rc_date]
    target = sorted(
        matched or rows,
        key=lambda x: (str(x.get("measDate") or ""), str(x.get("measTime") or "")),
        reverse=True,
    )[0]
    moisture = safe_int(target.get("waterPercent"), -1)
    return {
        "moisture": moisture if 0 <= moisture <= 35 else None,
        "sandAvg": safe_float(target.get("sandAvg")),
        "sandDate": str(target.get("sandDate") or ""),
    }


def fetch_chulma_enrichment(
    rc_date: str, meet: int, service_key: str, worker_url: str, admin_key: str
) -> Dict[Tuple[int, str], Dict[str, Any]]:
    """15160316 출전표정보(API78/chulmainfo)에서 장구(+/-), 특이사항(취소/변경), 조교횟수, 출전주기를 수집합니다."""
    rows = fetch_kra_api_safe(
        f"출전표정보_{rc_date}_{meet}",
        KRA_CHULMA_INFO_URL,
        {"rccrs_cd": str(meet), "race_dt": rc_date},
        service_key, worker_url, admin_key,
        num_of_rows=300, max_pages=2,
    )
    enriched: Dict[Tuple[int, str], Dict[str, Any]] = {}
    for row in rows:
        rc_no = safe_int(row.get("raceNo") or row.get("rcNo") or row.get("rc_no"), 0)
        gtno = safe_int(row.get("gtno") or row.get("chulNo"), 0)
        hr_no = str(row.get("hrNo") or row.get("hr_no") or "").strip()
        hr_nm = str(row.get("hrnm") or row.get("hrName") or "").strip()
        if rc_no <= 0:
            continue
        equip = str(row.get("equipCrs") or row.get("hrTool") or "").strip()
        spn = str(row.get("spn") or "").strip()
        note_blob = " ".join([
            spn,
            str(row.get("rcNote") or ""),
            str(row.get("spclMemo") or ""),
            str(row.get("partClr") or ""),
            str(row.get("jkName") or ""),
            str(row.get("hrName") or ""),
        ])
        info = {
            "equip": equip,
            "equipAdded": "+" in equip,
            "equipRemoved": "-" in equip,
            "spn": spn,
            "scratched": any(k in note_blob for k in ("취소", "제외", "출전중지")),
            "wgtIndec": safe_float(row.get("wgtIndec")),
            "trainCount": safe_int(row.get("trngTcnt"), 0),
            "ptinCycl": safe_int(row.get("ptinCycl"), 0),
            "startTime": _extract_start_time_from_row(row),
        }
        if hr_no:
            enriched[(rc_no, hr_no)] = info
        if gtno > 0:
            enriched[(rc_no, f"G:{gtno}")] = info
        if hr_nm:
            enriched[(rc_no, f"N:{hr_nm}")] = info
    return enriched


def fetch_jockey_changes(
    rc_date: str, meet: int, service_key: str, worker_url: str, admin_key: str
) -> Dict[Tuple[int, int], Dict[str, Any]]:
    """15173128 경마기수변경정보에서 당일 기수변경 내역을 (rc_no, gate) 키로 반환합니다."""
    rows = fetch_kra_api_safe(
        f"기수변경_{rc_date}_{meet}",
        KRA_JOCKEY_CHG_URL,
        {"meet": str(meet), "rc_date": rc_date},
        service_key, worker_url, admin_key,
        num_of_rows=100, max_pages=1,
    )
    changes: Dict[Tuple[int, int], Dict[str, Any]] = {}
    for row in rows:
        rc_no = safe_int(row.get("rcNo"), 0)
        gate = safe_int(row.get("chulNo"), 0)
        if rc_no > 0 and gate > 0:
            changes[(rc_no, gate)] = {
                "jkBef": str(row.get("jkBefNm") or "").strip(),
                "jkAft": str(row.get("jkAftNm") or "").strip(),
                "reason": str(row.get("reason") or "").strip(),
            }
    return changes


def fetch_people_stats(
    meet: int, service_key: str, worker_url: str, admin_key: str
) -> Tuple[Dict[str, Dict[str, float]], Dict[str, Dict[str, float]]]:
    """15058399 통산경주기록에서 기수(pr_gubun=3)·조교사(pr_gubun=2) 최근 1년/통산 성적을 로드합니다."""
    jockey_stats: Dict[str, Dict[str, float]] = {}
    trainer_stats: Dict[str, Dict[str, float]] = {}

    for gubun, target_map in (("3", jockey_stats), ("2", trainer_stats)):
        rows = fetch_kra_api_safe(
            f"통산전적_m{meet}_g{gubun}",
            KRA_TOTAL_RECORD_URL,
            {"meet": str(meet), "pr_gubun": gubun},
            service_key, worker_url, admin_key,
            num_of_rows=200, max_pages=2,
        )
        for row in rows:
            name = str(
                row.get("jkName") or row.get("trName") or row.get("prName") or row.get("name") or ""
            ).strip()
            if not name:
                continue
            # 최근 1년 우선, 없으면 통산 사용
            starts_y = safe_int(row.get("rcCntY") or row.get("rcCntT"), 0)
            ord1_y = safe_int(row.get("ord1CntY") or row.get("ord1CntT"), 0)
            ord2_y = safe_int(row.get("ord2CntY") or row.get("ord2CntT"), 0)
            ord3_y = safe_int(row.get("ord3CntY") or row.get("ord3CntT"), 0)
            win_rate = eb_shrink_rate(ord1_y, starts_y, prior_rate=0.095, prior_weight=30.0)
            place_rate = eb_shrink_rate(ord1_y + ord2_y, starts_y, prior_rate=0.19, prior_weight=30.0)
            show_rate = eb_shrink_rate(ord1_y + ord2_y + ord3_y, starts_y, prior_rate=0.285, prior_weight=30.0)
            target_map[name] = {
                "starts": starts_y,
                "winRate": win_rate,
                "placeRate": place_rate,
                "showRate": show_rate,
            }
    return jockey_stats, trainer_stats


def fetch_recent_trials(
    meet: int, rc_date: str, service_key: str, worker_url: str, admin_key: str
) -> Dict[str, Dict[str, Any]]:
    """15056974 주행심사 상세결과에서 최근 주행심사 합격 기록을 마번(hrNo)별로 매핑합니다."""
    rc_month = rc_date[:6]
    # 당월 + 직전월 주행심사 조회 (신마/휴양마 커버)
    cur_dt = dt.datetime.strptime(rc_date, "%Y%m%d").date()
    prev_month = (cur_dt.replace(day=1) - dt.timedelta(days=1)).strftime("%Y%m")

    trial_map: Dict[str, Dict[str, Any]] = {}
    for ym in (prev_month, rc_month):
        rows = fetch_kra_api_safe(
            f"주행심사_m{meet}_{ym}",
            KRA_RIDING_TEST_URL,
            {"meet": str(meet), "rc_month": ym},
            service_key, worker_url, admin_key,
            num_of_rows=300, max_pages=2,
        )
        for row in rows:
            hr_no = str(row.get("hrNo") or "").strip()
            if not hr_no:
                continue
            judge = str(row.get("trJudge") or row.get("judge") or "").strip()
            if "불합격" in judge:
                continue
            rc_time = parse_race_time(row.get("rcTime"))
            default_trial_dist = 800 if meet == 2 else 1000
            raw_dist = safe_int(row.get("rcDist") or row.get("trDist") or row.get("dist"), 0)
            dist = raw_dist if raw_dist >= 600 else default_trial_dist
            t_date = str(row.get("trDate") or row.get("rcDate") or "").strip()
            if not rc_time:
                continue
            moisture = parse_moisture_from_track(row.get("track"))
            t_spd = calc_speed_rating(rc_time, dist, meet, moisture=moisture, wg_budam=54.0)
            prev = trial_map.get(hr_no)
            if not prev or t_date >= prev.get("date", ""):
                trial_map[hr_no] = {
                    "date": t_date,
                    "dist": dist,
                    "rcTime": rc_time,
                    "speed": t_spd,
                    "judge": judge,
                }
    return trial_map


def fetch_dividends(
    rc_date: str, meet: int, service_key: str, worker_url: str, admin_key: str,
    pool_filter: Optional[str] = None,
) -> Dict[int, Dict[str, Any]]:
    """15058559 확정배당율 통합 정보에서 경주별 승식 확정배당을 수집합니다."""
    q_params: Dict[str, Any] = {"meet": str(meet), "rc_date": rc_date}
    if pool_filter:
        q_params["pool"] = pool_filter
    rows = fetch_kra_api_safe(
        f"확정배당_{rc_date}_{meet}",
        KRA_DIVIDEND_URL,
        q_params,
        service_key, worker_url, admin_key,
        num_of_rows=1000, max_pages=3,
    )
    if not rows and pool_filter:
        rows = fetch_kra_api_safe(
            f"확정배당전체_{rc_date}_{meet}",
            KRA_DIVIDEND_URL,
            {"meet": str(meet), "rc_date": rc_date},
            service_key, worker_url, admin_key,
            num_of_rows=1000, max_pages=3,
        )
    div_map: Dict[int, Dict[str, Any]] = {}
    for row in rows:
        rc_no = safe_int(row.get("rcNo"), 0)
        if rc_no <= 0:
            continue
        pool = str(row.get("pool") or row.get("poolNm") or row.get("betType") or "").strip().upper()
        rate = safe_float(row.get("div") or row.get("rate") or row.get("odds") or row.get("dividend") or row.get("winOdds"))
        if not pool or rate is None:
            continue
        bucket = div_map.setdefault(rc_no, {})
        entry = {
            "rate": rate,
            "chulNo1": safe_int(row.get("chulNo1") or row.get("chulNo") or row.get("hrNo1"), 0),
            "chulNo2": safe_int(row.get("chulNo2") or row.get("hrNo2"), 0),
            "chulNo3": safe_int(row.get("chulNo3") or row.get("hrNo3"), 0),
        }
        bucket.setdefault(pool, []).append(entry)
    return div_map


# ============================================================================
# Worker 통신
# ============================================================================

def fetch_batch_history(
    worker_url: str, admin_key: str, hr_nos: List[str], limit_per_horse: int = 6
) -> Dict[str, List[Dict[str, Any]]]:
    if not hr_nos:
        return {}
    endpoint = f"{worker_url.rstrip('/')}/api/admin/batch-history"
    resp = requests.post(
        endpoint,
        headers={"X-Admin-Key": admin_key, "Content-Type": "application/json"},
        json={"hr_nos": hr_nos, "limit_per_horse": limit_per_horse},
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json().get("history", {})


def _post_sync_chunk(
    endpoint: str,
    admin_key: str,
    races: List[Dict[str, Any]],
    horses: List[Dict[str, Any]],
    horse_runs: List[Dict[str, Any]],
) -> Dict[str, Any]:
    resp = requests.post(
        endpoint,
        headers={"X-Admin-Key": admin_key, "Content-Type": "application/json"},
        json={"races": races, "horses": horses, "horse_runs": horse_runs},
        timeout=60,
    )
    resp.raise_for_status()
    return resp.json()


def push_sync_to_worker(
    worker_url: str,
    admin_key: str,
    races: List[Dict[str, Any]],
    horses: List[Dict[str, Any]],
    horse_runs: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """D1 무료 플랜 50쿼리/호출 제한 방어를 위해 35건씩 순차 전송합니다."""
    endpoint = f"{worker_url.rstrip('/')}/api/admin/sync"
    totals = {"ok": True, "calls": 0, "upserted_races": 0, "upserted_horses": 0, "upserted_horse_runs": 0}

    for i in range(0, len(races), SYNC_HTTP_CHUNK_SIZE):
        res = _post_sync_chunk(endpoint, admin_key, races[i:i + SYNC_HTTP_CHUNK_SIZE], [], [])
        totals["calls"] += 1
        totals["upserted_races"] += res.get("upserted_races", 0)

    for i in range(0, len(horses), SYNC_HTTP_CHUNK_SIZE):
        res = _post_sync_chunk(endpoint, admin_key, [], horses[i:i + SYNC_HTTP_CHUNK_SIZE], [])
        totals["calls"] += 1
        totals["upserted_horses"] += res.get("upserted_horses", 0)

    for i in range(0, len(horse_runs), SYNC_HTTP_CHUNK_SIZE):
        res = _post_sync_chunk(endpoint, admin_key, [], [], horse_runs[i:i + SYNC_HTTP_CHUNK_SIZE])
        totals["calls"] += 1
        totals["upserted_horse_runs"] += res.get("upserted_horse_runs", 0)

    return totals


def get_target_dates(mode: str, explicit_date: Optional[str]) -> List[str]:
    if explicit_date:
        return [explicit_date.strip()]
    today = dt.datetime.now(KST).date()
    if mode == "full":
        return [(today + dt.timedelta(days=offset)).strftime("%Y%m%d") for offset in (0, 1, 2, 3)]
    if mode == "results":
        return [(today - dt.timedelta(days=offset)).strftime("%Y%m%d") for offset in (2, 1, 0)]
    return [today.strftime("%Y%m%d")]


# ============================================================================
# 6축 변수 진단 & 3계층 역할 자동 판별 엔진
# ============================================================================

def eval_horse_6axes(runner: Dict[str, Any], dist: int, meet: int = 1) -> Dict[str, Any]:
    """개별 마필 6축 변수 판정 (2축=주의, 3축 이상=경고). 제주(meet=2)는 화면 표시는 유지하되 복승 120%+ 엔진 보존을 위해 PAI/FSI 경고 제외."""
    reasons: List[str] = []
    if meet != 2 and runner["pai"] <= -4.0:
        reasons.append(f"전개·경합 손실 ({runner['pai']:+.1f})")
    if meet != 2 and runner["fsi"] < 97.0:
        reasons.append(f"막판 방전 위험 ({runner['fsi']:.1f}%)")
    if runner["sos"] <= -2.0:
        reasons.append(f"약편성 거품 ({runner['sos']:+.1f})")
    if runner["gpb"] <= -2.5:
        reasons.append(f"게이트·주로 불리 ({runner['gpb']:+.1f}%)")

    # 장거리(1700m+) 55kg↑ 고부중 또는 컨디션 피로 경고
    high_weight_long = (dist >= 1700 and runner["weight"] >= 55.0)
    if runner["bfiLevel"] == "warn" or high_weight_long:
        tags = []
        if runner["bfiLevel"] == "warn":
            tags.append(runner["bfi"])
        if high_weight_long:
            tags.append(f"장거리 고부중({runner['weight']:.1f}kg)")
        reasons.append(f"컨디션·부중 변수 ({', '.join(tags)})")

    if runner["wis"] < 0 or (runner.get("jockeyChanged") and runner.get("jockeyUpgrade", 0.0) <= 0.0):
        reasons.append("조교 감소/기수 약화 교체")

    level = "warning" if len(reasons) >= 3 else ("watch" if len(reasons) >= 2 else "none")
    return {"level": level, "count": len(reasons), "reasons": reasons}


def eval_race_6axes(runners: List[Dict[str, Any]], track_moisture: int) -> Dict[str, Any]:
    """경주 전체 6축 변수 판정 (2~3축=주의, 4축 이상=경고)."""
    active_runners = [r for r in runners if not r.get("scratched")]
    front_loss = sum(1 for r in active_runners if r["pai"] <= -4.0)
    fatigue_cnt = sum(1 for r in active_runners if r["bfiLevel"] == "warn")
    jockey_equip_chg = sum(1 for r in active_runners if r.get("jockeyChanged") or r.get("equipAdded"))
    top3_tasf = sorted([r["tasf"] for r in active_runners], reverse=True)[:3]
    tasf_gap = round(top3_tasf[0] - top3_tasf[-1], 1) if len(top3_tasf) == 3 else 9.9

    axes = [
        {"id": "① 선행 경합·전개 붕괴", "active": front_loss >= 3, "desc": f"초반 전개 손실 마필 {front_loss}두"},
        {"id": "② 거리·등급 급변", "active": any(r.get("distChange") for r in active_runners), "desc": "해당 거리 급변(±200m↑) 마필 포함"},
        {"id": "③ 컨디션·피로 반동", "active": fatigue_cnt >= 2, "desc": f"피로반동·과열·휴양 주의 마필 {fatigue_cnt}두"},
        {"id": "④ 기수·장구 교체", "active": jockey_equip_chg >= 2, "desc": f"기수 교체·신규 장구 마필 {jockey_equip_chg}두"},
        {"id": "⑤ 주로·날씨 변수", "active": track_moisture >= 12 or track_moisture <= 4, "desc": f"주로 함수율 {track_moisture}% ({moisture_to_label(track_moisture)})"},
        {"id": "⑥ 상위권 체급 초접전", "active": tasf_gap <= 3.5, "desc": f"1~3위 보정스피드 격차 {tasf_gap}점"},
    ]
    active_cnt = sum(1 for a in axes if a["active"])
    level = "warning" if active_cnt >= 4 else ("watch" if active_cnt >= 2 else "none")
    return {"level": level, "activeCount": active_cnt, "axes": axes}


def assign_3tier_strategy(runners: List[Dict[str, Any]], dist: int, volatility: Dict[str, Any], meet: int = 0) -> Dict[str, Any]:
    """
    3계층 역할 자동 판별:
    - core (진짜 축 1~2두): 모델 승률 상위 + 6축 경고 없음 + 장거리 고부중 결함 없음
    - fade (위험 인기마 0~2두): 레이팅/스피드 상위권(대중 인기 예상)이나 6축 경고·장거리 고부중·과열 결함 보유
    - value (중배당 가치마 2두): 1순위 축 외 전개·주로·조교·경량·장구·기수 업그레이드 가점이 높은 핵심 복병
    - joker (조건부 조커 0~1두): 하위권 중 명확한 이변 트리거(단독선행·최상위 조교·신규장구·초경량) 보유 시만 배정
    """
    active = [r for r in runners if not r.get("scratched")]
    for r in runners:
        r["tier"] = "normal"
        r["tierLabel"] = ""
        r["tierReason"] = ""

    if len(active) < 4:
        return {
            "mode": "PASS",
            "reason": "출전 두수 부족",
            "coreGates": [],
            "fadeGates": [],
            "valueGates": [],
            "jokerGates": [],
            "recommendedCombos": [],
        }

    # 대중 인기 근사 순위 (레이팅 + 원시 tasf 기준)
    pop_sorted = sorted(active, key=lambda x: (x["rating"], x["tasf"]), reverse=True)
    pop_rank = {r["gate"]: idx + 1 for idx, r in enumerate(pop_sorted)}

    # 모델 승률 순위
    prob_sorted = sorted(active, key=lambda x: (x["fairWinPct"], x["tasf"]), reverse=True)

    # 1) 위험 인기마(Fade) 먼저 식별: 인기 예상 1~3위 중 심각한 약점 보유
    fade_list: List[Dict[str, Any]] = []
    for r in pop_sorted[:3]:
        bad_flags = []
        if r["risk"]["level"] == "warning":
            bad_flags.append(f"경고({r['risk']['count']}축)")
        if dist >= 1700 and r["weight"] >= 55.5:
            bad_flags.append(f"장거리 {r['weight']:.1f}kg 고부중")
        if r["pai"] <= -4.5 and r["gpb"] <= -2.0:
            bad_flags.append("외곽 선행 경합")
        if r["bfi"] in ("피로반동", "피로누적", "과열주의"):
            bad_flags.append(r["bfi"])
        if (len(bad_flags) >= 2 and r["fairWinPct"] < prob_sorted[0]["fairWinPct"] * 0.80) or (r["risk"]["level"] == "warning" and r["fairWinPct"] < prob_sorted[0]["fairWinPct"] * 0.68):
            r["tier"] = "fade"
            r["tierLabel"] = "위험인기"
            r["tierReason"] = " · ".join(bad_flags[:2])
            fade_list.append(r)

    fade_gates = {r["gate"] for r in fade_list}

    # 2) 진짜 축(Core): v3.1 실전/주심 기록(race/trial) 보유마 우선 — prior 추정마는 축마 승격 방지
    core_candidates = [
        r for r in prob_sorted
        if r["gate"] not in fade_gates
        and r["risk"]["level"] != "warning"
        and r.get("tasfSource") != "prior"
    ]
    if not core_candidates:
        core_candidates = [
            r for r in prob_sorted
            if r["gate"] not in fade_gates and r["risk"]["level"] != "warning"
        ]
    if not core_candidates:
        core_candidates = [r for r in prob_sorted if r["gate"] not in fade_gates] or prob_sorted[:1]

    core_list: List[Dict[str, Any]] = [core_candidates[0]]
    core_candidates[0]["tier"] = "core"
    core_candidates[0]["tierLabel"] = "진짜축"
    core_candidates[0]["tierReason"] = f"공정승률 {core_candidates[0]['fairWinPct']:.1f}% · 결함 최소"

    if len(core_candidates) >= 2:
        gap = core_candidates[0]["fairWinPct"] - core_candidates[1]["fairWinPct"]
        if gap <= 2.5 and core_candidates[1]["fairWinPct"] >= 14.0:
            core_list.append(core_candidates[1])
            core_candidates[1]["tier"] = "core"
            core_candidates[1]["tierLabel"] = "보조축"
            core_candidates[1]["tierReason"] = f"1위와 박빙({core_candidates[1]['fairWinPct']:.1f}%)"

    used_gates = {r["gate"] for r in core_list} | fade_gates

    # 3) 중배당 가치마(Value, 최대 2두): Core/Fade 제외 중 가치 점수(복병 요소 + 공정승률) 최상위 2두
    def value_score(r: Dict[str, Any]) -> float:
        s = r["fairWinPct"] * 1.1
        # 인기 예상 순위 대비 모델 순위가 더 높으면(과소평가) 가산
        model_rank = prob_sorted.index(r) + 1
        s += max(0, pop_rank.get(r["gate"], 6) - model_rank) * 2.2
        if r["pai"] >= 2.0:
            s += 3.0
        if r["gpb"] >= 1.5:
            s += 2.0
        if dist >= 1700 and r["weight"] <= 54.0:
            s += 3.0
        if r.get("equipAdded"):
            s += 2.5
        if r.get("jockeyUpgrade", 0.0) >= 3.0:
            s += 2.5
        if r["wis"] >= 10:
            s += 2.0
        if r["risk"]["level"] == "warning":
            s -= 5.0
        return s

    val_pool = [r for r in active if r["gate"] not in used_gates and r["fairWinPct"] >= 4.0]
    val_pool.sort(key=value_score, reverse=True)
    value_list = val_pool[:2]
    for r in value_list:
        reasons = []
        if dist >= 1700 and r["weight"] <= 54.0:
            reasons.append(f"경량 {r['weight']:.1f}kg")
        if r["pai"] >= 2.0:
            reasons.append(f"전개이득({r['pai']:+.1f})")
        if r.get("equipAdded"):
            reasons.append(f"신규장구({r['equip']})")
        if r.get("jockeyUpgrade", 0.0) >= 3.0:
            reasons.append("기수업그레이드")
        if r["wis"] >= 10:
            reasons.append(f"조교상승({r['wis']:+d})")
        if not reasons:
            reasons.append(f"공정승률 {r['fairWinPct']:.1f}% 과소평가")
        r["tier"] = "value"
        r["tierLabel"] = "중배당가치"
        r["tierReason"] = " · ".join(reasons[:2])
        used_gates.add(r["gate"])

    # 4) 조건부 조커(Joker, 0~1두): 명확한 이변 트리거가 있을 때만 배정
    joker_list: List[Dict[str, Any]] = []
    max_train = max((r.get("trainCount", 0) for r in active), default=0)
    joker_candidates: List[Tuple[float, Dict[str, Any], List[str]]] = []
    for r in active:
        if r["gate"] in used_gates:
            continue
        triggers = []
        if r["pai"] >= 4.5:
            triggers.append("단독선행/추입폭발")
        if r.get("equipAdded"):
            triggers.append(f"신규장구({r['equip']})")
        if max_train >= 12 and r.get("trainCount", 0) >= max_train - 2:
            triggers.append(f"조교상위({r['trainCount']}회)")
        if r["weight"] <= 52.5 and r["gpb"] >= 1.2:
            triggers.append(f"초경량({r['weight']:.1f}kg)+안쪽게이트")
        if r.get("jockeyUpgrade", 0.0) >= 4.5:
            triggers.append("강기수교체")
        if triggers and r["fairWinPct"] >= 2.5:
            joker_candidates.append((len(triggers) * 5.0 + r["fairWinPct"], r, triggers))

    if joker_candidates:
        joker_candidates.sort(key=lambda x: x[0], reverse=True)
        _, jk, trgs = joker_candidates[0]
        jk["tier"] = "joker"
        jk["tierLabel"] = "이변조커"
        jk["tierReason"] = " · ".join(trgs[:2])
        joker_list.append(jk)

    # 5) 3~4조합 초압축 마킹표 & Go/Pass 판정
    core_gates = [r["gate"] for r in core_list]
    value_gates = [r["gate"] for r in value_list]
    joker_gates = [r["gate"] for r in joker_list]
    fade_gate_list = [r["gate"] for r in fade_list]

    combos: List[str] = []
    main_core = core_gates[0]
    for g in value_gates:
        combos.append(f"{main_core}-{g}")
    for g in joker_gates:
        combos.append(f"{main_core}-{g}")
    if len(core_gates) >= 2 and len(combos) < 4:
        combos.append(f"{core_gates[0]}-{core_gates[1]}")
    elif len(value_gates) == 2 and fade_gate_list and len(combos) < 4:
        combos.append(f"{value_gates[0]}-{value_gates[1]}")

    # Go / Pass 판정 (v3.2: TASF 상위 일치 + 고확신 경주 정예 압축)
    top_prob = prob_sorted[0]["fairWinPct"]
    core_top_prob = core_list[0]["fairWinPct"] if core_list else 0.0
    core_is_prior = bool(core_list and core_list[0].get("tasfSource") == "prior")
    tasf_top3_gates = {r["gate"] for r in sorted(active, key=lambda x: x["tasf"], reverse=True)[:3]}
    core_in_tasf_top3 = bool(core_list and core_list[0]["gate"] in tasf_top3_gates)
    has_debut_heavy = sum(1 for r in active if not r["recent5"]) >= len(active) * 0.55

    if has_debut_heavy or core_is_prior:
        mode, reason = "PASS", "실전 기록 부족(신마·추정마 비중 과다)"
    elif top_prob >= 44.0 and not fade_gate_list:
        mode, reason = "PASS", "초저배당 압도적 1강(기대가치 부족)"
    elif volatility["level"] == "warning" and core_top_prob < 20.0 and not fade_gate_list:
        mode, reason = "PASS", "초혼전 변수 경고(확실한 축 부재)"
    elif not core_in_tasf_top3 and not fade_gate_list:
        mode, reason = "PASS", "스피드(TASF) 상위 불일치 — 혼전 관망"
    elif core_top_prob < (14.5 if fade_gate_list else 16.5):
        mode, reason = "PASS", "상위권 접전(압축 우위 부족)"
    elif fade_gate_list:
        mode, reason = "GO", f"위험 인기마({','.join(map(str, fade_gate_list))}번) 포착 — 중·고배당 승부"
    else:
        mode, reason = "GO", f"{main_core}번 진짜축(스피드 검증) 중심 {len(combos)}조합 압축 승부"

    # Harville 공정 복승확률·공정 복승배당 산출 헬퍼
    prob_by_gate = {int(r["gate"]): max(float(r.get("fairWinPct") or 0.0) / 100.0, 0.001) for r in active}

    def _build_combo_detail(cb_str: str) -> Optional[Dict[str, Any]]:
        parts = [int(z) for z in str(cb_str).split("-") if z.isdigit()]
        if len(parts) != 2:
            return None
        pa = prob_by_gate.get(parts[0], 0.01)
        pb = prob_by_gate.get(parts[1], 0.01)
        q_prob = (pa * pb / max(1.0 - pa, 0.05)) + (pb * pa / max(1.0 - pb, 0.05))
        q_prob = max(0.001, min(0.95, q_prob))
        fair_q_odds = round(1.0 / q_prob, 1)
        return {
            "combo": cb_str,
            "fairQnlPct": round(q_prob * 100.0, 2),
            "fairQnlOdds": fair_q_odds,
            "ev12Target": round(fair_q_odds * 1.2, 1),
        }

    final_combos = combos[:4]

    # [서울 전용 격리 블록: meet == 1] 부경(meet==3)·제주(meet==2)는 단 한 줄도 영향 없음
    if meet == 1:
        # 1) 서울은 조커(20배+ 14.6%) 배제 -> 상위 3두 삼각박스(Core1 + Core2/V1 + V2)로 전환
        seoul_pool: List[int] = []
        for g in core_gates + value_gates:
            if g not in seoul_pool:
                seoul_pool.append(g)
            if len(seoul_pool) == 3:
                break
        if len(seoul_pool) == 3:
            raw_seoul_combos = [
                f"{seoul_pool[0]}-{seoul_pool[1]}",
                f"{seoul_pool[0]}-{seoul_pool[2]}",
                f"{seoul_pool[1]}-{seoul_pool[2]}",
            ]
        else:
            raw_seoul_combos = [f"{main_core}-{g}" for g in value_gates[:2]]

        # 2) 서울 전용 사전 Harville 공정배당 적정 구간(8.0~20.0배) 필터 (저배당 29%·20배+ 0% 함정 동시 차단)
        filtered_seoul: List[str] = []
        for cb in raw_seoul_combos:
            det = _build_combo_detail(cb)
            if det and 8.0 <= det["fairQnlOdds"] <= 20.0:
                filtered_seoul.append(cb)
        final_combos = filtered_seoul if filtered_seoul else raw_seoul_combos

        # 3) 서울 전용 GO 정예 게이트 강화 (과잉 진입 압축)
        tasf_top2_gates = {r["gate"] for r in sorted(active, key=lambda x: x["tasf"], reverse=True)[:2]}
        core_in_tasf_top2 = bool(core_list and core_list[0]["gate"] in tasf_top2_gates)
        if mode == "GO":
            if not filtered_seoul:
                mode, reason = "PASS", "서울 복승 적정 공정배당대(8~20배) 부재 — 관망"
            elif top_prob >= 36.0 and not fade_gate_list:
                mode, reason = "PASS", "서울 인기 독주 저배당 경주(공정승률 36%+) — 관망"
            elif not fade_gate_list and (not core_in_tasf_top2 or core_top_prob < 18.0):
                mode, reason = "PASS", "서울 스피드(TASF) 상위2·확신도 기준 미달 — 정예 관망"
            else:
                mode = "GO"
                if fade_gate_list:
                    reason = f"서울 위험인기({','.join(map(str, fade_gate_list))}번) 포착 — 삼각박스 {len(final_combos)}조합(8~20배)"
                else:
                    reason = f"서울 {main_core}번 축 삼각박스 {len(final_combos)}조합(8~20배 중배당)"

    # [제주 전용 저배당 컷: meet == 2] 기존 제주 추천 조합 엔진 유지 + 공정 <8.0배 저배당 함정(22~32%)만 제거
    elif meet == 2:
        filtered_jeju: List[str] = []
        for cb in final_combos:
            det = _build_combo_detail(cb)
            if det and det["fairQnlOdds"] >= 8.0:
                filtered_jeju.append(cb)
        if filtered_jeju:
            final_combos = filtered_jeju
        elif mode == "GO":
            mode, reason = "PASS", "제주 저배당(<8배) 함정 경주 — 중·고배당 대기 관망"

    combo_details: List[Dict[str, Any]] = []
    for cb in final_combos:
        det = _build_combo_detail(cb)
        if det:
            combo_details.append(det)

    return {
        "mode": mode,
        "reason": reason,
        "coreGates": core_gates,
        "fadeGates": fade_gate_list,
        "valueGates": value_gates,
        "jokerGates": joker_gates,
        "recommendedCombos": final_combos,
        "comboDetails": combo_details,
    }


# ============================================================================
# 경주 페이로드 조립 (8대 지표 + 6축 변수 + 공정승률 + 3계층)
# ============================================================================


def _format_start_time(raw: Any) -> str:
    """KRA 출발시각(예: '1035', '935', '10:35', '103500')을 'HH:MM' 문자열로 정규화합니다."""
    if raw is None:
        return ""
    s = str(raw).strip()
    if not s or s in ("0", "0000", "00:00", "-"):
        return ""
    m = re.match(r"^(\d{1,2}):(\d{2})", s)
    if m:
        hh, mm = int(m.group(1)), int(m.group(2))
        if 8 <= hh <= 22 and 0 <= mm <= 59:
            return f"{hh:02d}:{mm:02d}"
        return ""
    digits = re.sub(r"\D", "", s)
    if len(digits) == 3:
        digits = "0" + digits
    if len(digits) in (4, 6):
        hh, mm = int(digits[:2]), int(digits[2:4])
        if 8 <= hh <= 22 and 0 <= mm <= 59:
            return f"{hh:02d}:{mm:02d}"
    return ""


def _extract_start_time_from_row(row: Dict[str, Any]) -> str:
    if not isinstance(row, dict):
        return ""
    for k in ("schStTime", "stTime", "startTime", "rcStTime", "raceStTime", "chulbalTime", "rcStartTime"):
        v = _format_start_time(row.get(k))
        if v:
            return v
    return ""


def build_race_payload(
    rc_date: str,
    meet: int,
    rc_no: int,
    runners: List[Dict[str, Any]],
    history_map: Dict[str, List[Dict[str, Any]]],
    track_info: Optional[Dict[str, Any]] = None,
    chulma_map: Optional[Dict[Tuple[int, str], Dict[str, Any]]] = None,
    jockey_chg_map: Optional[Dict[Tuple[int, int], Dict[str, Any]]] = None,
    jockey_stats: Optional[Dict[str, Dict[str, float]]] = None,
    trainer_stats: Optional[Dict[str, Dict[str, float]]] = None,
    trial_map: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """1경주 분량의 8대 지표 + 6축 변수 + 3계층 전략 JSON을 조립합니다."""
    race_id = f"{rc_date}_{meet}_{rc_no}"
    first = runners[0] if runners else {}
    dist = safe_int(first.get("rcDist"), 0)
    grade = str(first.get("rank") or "")
    start_time = _extract_start_time_from_row(first)
    if not start_time and chulma_map:
        for (c_rno, _), c_info in chulma_map.items():
            if c_rno == rc_no and c_info.get("startTime"):
                start_time = str(c_info["startTime"])
                break

    t_info = track_info or {}
    track_moisture = t_info.get("moisture")
    if track_moisture is None:
        track_moisture = parse_moisture_from_track(first.get("track")) or 7
    cond_label = moisture_to_label(track_moisture)

    chulma_map = chulma_map or {}
    jockey_chg_map = jockey_chg_map or {}
    jockey_stats = jockey_stats or {}
    trainer_stats = trainer_stats or {}
    trial_map = trial_map or {}

    # 1차 패스: 과거 기록이 있는 말들의 스피드 중앙값·레이팅 평균 계산 (신마 보정 기준점)
    known_tasfs: List[float] = []
    ratings_all: List[int] = []
    for r in runners:
        hr_no = str(r.get("hrNo") or "").strip()
        rt = safe_int(r.get("rating"), 0)
        if rt > 0:
            ratings_all.append(rt)
        past = [x for x in history_map.get(hr_no, []) if str(x.get("rc_date") or "") < rc_date]
        if meet == 1:
            spds, seoul_t = _compute_seoul_tasf_v48(past, dist)
            if seoul_t is not None:
                known_tasfs.append(seoul_t)
        else:
            spds = _compute_past_speeds(past, meet)
            if spds:
                known_tasfs.append(_recency_weighted_tasf(spds))

    known_tasfs.sort()
    race_median_tasf = known_tasfs[len(known_tasfs) // 2] if known_tasfs else 84.0
    race_avg_rating = (sum(ratings_all) / len(ratings_all)) if ratings_all else 0.0

    # 조교 횟수 경주 평균 (15160316 기반)
    train_counts_race = [
        chulma_map.get((rc_no, str(r.get("hrNo") or "").strip()), {}).get("trainCount", 0)
        for r in runners
    ]
    valid_trains = [t for t in train_counts_race if t > 0]
    avg_train_count = (sum(valid_trains) / len(valid_trains)) if valid_trains else 0.0

    scored: List[Dict[str, Any]] = []
    for idx, r in enumerate(runners):
        hr_no = str(r.get("hrNo") or "").strip()
        gate_num = safe_int(r.get("chulNo"), idx + 1)
        past = [x for x in history_map.get(hr_no, []) if str(x.get("rc_date") or "") < rc_date]
        hr_nm_key = str(r.get("hrName") or "").strip()
        extra = chulma_map.get((rc_no, hr_no)) or chulma_map.get((rc_no, f"G:{gate_num}")) or chulma_map.get((rc_no, f"N:{hr_nm_key}")) or {}
        jk_chg = jockey_chg_map.get((rc_no, gate_num), {})

        # ① 보정스피드(TASF): 경마장·거리·함수율·부중 보정 + 최근성 가중 (서울 meet==1은 v4.8-seoul-test 적용)
        if meet == 1:
            valid_speeds, seoul_raw_tasf = _compute_seoul_tasf_v48(past, dist)
        else:
            valid_speeds = _compute_past_speeds(past, meet)
            seoul_raw_tasf = None
        trial = trial_map.get(hr_no)
        rating_val = safe_int(r.get("rating"), 0)

        if valid_speeds:
            raw_tasf = seoul_raw_tasf if (meet == 1 and seoul_raw_tasf is not None) else _recency_weighted_tasf(valid_speeds)
            # v3.6 소표본(1~2전) 과대평가 수축 보정 (경주 중앙값 방향으로 1전 35% / 2전 15% 수축)
            if len(valid_speeds) == 1:
                tasf = round(raw_tasf * 0.65 + race_median_tasf * 0.35, 1)
            elif len(valid_speeds) == 2:
                tasf = round(raw_tasf * 0.85 + race_median_tasf * 0.15, 1)
            else:
                tasf = raw_tasf
            tasf_source = "race"
        elif trial and trial.get("speed") is not None:
            # 신마·휴양마 주행심사 기록 반영 (실전 대비 보수적 -5.0점 할인 · 상한 86.0으로 신마 과대평가 방지)
            tasf = round(max(55.0, min(86.0, trial["speed"] - 5.0)), 1)
            tasf_source = "trial"
        else:
            # 기록 없는 신마: 경주 중앙값 - 2.2 + 레이팅 편차 보정 (기존 75.0 붕괴 해결)
            rt_adj = (rating_val - race_avg_rating) * 0.12 if (rating_val > 0 and race_avg_rating > 0) else 0.0
            tasf = round(max(68.0, min(94.0, race_median_tasf - 2.2 + rt_adj)), 1)
            tasf_source = "prior"

        # 부담중량 & 마체중 (v3.6 제주마 275kg 기본값 · 하한 220kg 적용으로 실제 체중대비 부중 변별력 복원)
        wg_budam = safe_float(r.get("wgBudam"), 54.0) or 54.0
        default_wg_hr = 275.0 if meet == 2 else 480.0
        min_wg_hr = 220.0 if meet == 2 else 320.0
        wg_hr = safe_float(past[0].get("wg_hr"), default_wg_hr) if past else default_wg_hr
        wbr = round((wg_budam / max(wg_hr, min_wg_hr)) * 100.0, 1)
        prev_wg_budam = safe_float(past[0].get("wg_budam")) if past else None
        wt_diff = round(wg_budam - prev_wg_budam, 1) if (prev_wg_budam and 45.0 <= prev_wg_budam <= 65.0) else 0.0

        prev_dist = safe_int(past[0].get("dist"), dist) if past else dist
        dist_change = abs(dist - prev_dist) >= 200
        # v4.7-final: 단거리만 뛰던 말의 +300m↑ 첫 중장거리(1600m+) 도전 감점 (서울·부경 전용, 제주 제외)
        past_dists = [safe_int(px.get("dist"), 0) for px in past if safe_int(px.get("dist"), 0) > 0]
        dist_stretch_pen = 0.0
        if meet != 2 and dist >= 1600 and past_dists:
            max_past_dist = max(past_dists)
            stretch_m = dist - max_past_dist
            if stretch_m >= 300:
                dist_stretch_pen = -2.4 if stretch_m >= 400 else -1.6
                if len(past_dists) <= 2:
                    dist_stretch_pen = max(-3.0, dist_stretch_pen - 0.6)
        if meet == 1 and past_dists:
            max_past_dist = max(past_dists)
            stretch_m = dist - max_past_dist
            if dist >= 1400 and dist_stretch_pen == 0.0 and 200 <= stretch_m < 300:
                dist_stretch_pen = -1.5 if len(past_dists) <= 2 else -1.1
            same_dist_top3 = any(
                abs(safe_int(px.get("dist"), 0) - dist) <= 100 and 1 <= safe_int(px.get("ord"), 99) <= 3
                for px in past
            )
            if same_dist_top3:
                dist_stretch_pen += 1.0

        # 기수·조교사 성적 및 기수 업그레이드
        cur_jockey = jk_chg.get("jkAft") or str(r.get("jkName") or "").strip()
        prev_jockey = jk_chg.get("jkBef") or (str(past[0].get("jockey") or "").strip() if past else "")
        jockey_changed = bool(jk_chg) or bool(prev_jockey and cur_jockey and prev_jockey != cur_jockey)
        trainer_name = str(r.get("trName") or "").strip()

        cur_jk_st = jockey_stats.get(cur_jockey, {})
        prev_jk_st = jockey_stats.get(prev_jockey, {})
        tr_st = trainer_stats.get(trainer_name, {})
        jk_win = cur_jk_st.get("winRate", 9.5)
        jk_plc = cur_jk_st.get("placeRate", 19.0)
        tr_plc = tr_st.get("placeRate", 19.0)
        prev_jk_plc = prev_jk_st.get("placeRate", 19.0) if prev_jockey else jk_plc
        jockey_upgrade = round(jk_plc - prev_jk_plc, 1) if jockey_changed else 0.0

        # ②③ 초반(S1F) / 막판(G3F) & 막판버팀(FSI) — v3.6 서울·부경 G3F 누적시간→구간기록 변환 + 제주마 실측 기준
        def _normalize_g3f(px: Dict[str, Any], fallback_meet: int) -> Optional[float]:
            raw_g3 = safe_float(px.get("g3f"))
            if not raw_g3 or raw_g3 <= 15.0:
                return None
            p_meet = safe_int(px.get("meet"), fallback_meet) or fallback_meet
            p_rc_time = safe_float(px.get("rc_time"))
            if p_meet != 2 and p_rc_time and p_rc_time > 45.0:
                # KRA API의 seG3fAccTime/buG3fAccTime은 출발~600m전 누적시간 → 실제 막판 600m(rc_time - acc) 변환
                cand = p_rc_time - raw_g3
                if 32.0 <= cand <= 46.0:
                    return round(cand, 1)
                if 32.0 <= raw_g3 <= 46.0:
                    return round(raw_g3, 1)
                return None
            if p_meet == 2 and p_rc_time and p_rc_time > 50.0:
                # KRA API의 jeG3fTime은 출발~600m전 누적시간 → 실제 막판 600m(rc_time - acc) 우선 변환
                cand = p_rc_time - raw_g3
                if 43.0 <= cand <= 62.0:
                    return round(cand, 1)
                if 43.0 <= raw_g3 <= 62.0:
                    return round(raw_g3, 1)
                return None
            return round(raw_g3, 1) if raw_g3 > 20.0 else None

        def _std_s1f_for_busan(r_dist: int, r_moist: int) -> float:
            anchors = [(1000, 13.45), (1200, 13.65), (1300, 13.75), (1400, 13.85), (1600, 14.10), (1700, 14.20), (1800, 14.30), (2000, 14.45)]
            d_val = r_dist if r_dist > 0 else dist
            if d_val <= anchors[0][0]:
                base = anchors[0][1]
            elif d_val >= anchors[-1][0]:
                base = anchors[-1][1]
            else:
                base = anchors[-1][1]
                for idx_a in range(len(anchors) - 1):
                    d0, t0 = anchors[idx_a]
                    d1, t1 = anchors[idx_a + 1]
                    if d0 <= d_val <= d1:
                        base = t0 + (t1 - t0) * ((d_val - d0) / max(d1 - d0, 1))
                        break
            moist_adj = max(-0.25, min(0.15, (6.0 - float(r_moist)) * 0.018))
            return base + moist_adj

        s1f_vals = [safe_float(x.get("s1f")) for x in past if (safe_float(x.get("s1f")) or 0) > 5.0]
        g3f_vals = [g for g in (_normalize_g3f(x, meet) for x in past) if g is not None]
        avg_s1f = round(sum(s1f_vals) / len(s1f_vals), 1) if s1f_vals else (17.6 if meet == 2 else 13.8)
        avg_g3f = round(sum(g3f_vals) / len(g3f_vals), 1) if g3f_vals else (50.4 if meet == 2 else 38.5)
        avg_delta_s1f = 0.0

        if meet in (1, 3):
            # v4.6-final 부경(3) + v4.8-seoul-test 서울(1) 직선 500m 거리·함수율 표준 S-1F 편차(ΔS-1F) 각질 분류
            s1f_offset = 0.10 if meet == 1 else 0.0
            s1f_deltas: List[float] = []
            for px in past:
                sv = safe_float(px.get("s1f"))
                if sv and sv > 5.0:
                    p_dist = safe_int(px.get("dist"), dist)
                    p_moist = parse_moisture_from_track(px.get("track_cond"))
                    s1f_deltas.append(sv - (_std_s1f_for_busan(p_dist, p_moist) + s1f_offset))
            avg_delta_s1f = (sum(s1f_deltas) / len(s1f_deltas)) if s1f_deltas else 0.0
            s1f_fast_cut, s1f_mid_cut = 13.6, 14.1
            style = "선행" if avg_delta_s1f <= -0.15 else ("선입" if avg_delta_s1f <= 0.30 else "추입")
            can_stalk = bool(s1f_deltas and any(d > -0.15 for d in s1f_deltas))
        else:
            # 서울(1)·제주(2): v4.3-final 검증 기준 100% 보존 (제주 152.9% · 서울 69.5%)
            if meet == 2:
                if avg_s1f >= 15.8:
                    s1f_fast_cut, s1f_mid_cut = 17.1, 17.5
                else:
                    s1f_fast_cut, s1f_mid_cut = 14.3, 14.9
            else:
                s1f_fast_cut, s1f_mid_cut = 13.6, 14.1
            style = "선행" if avg_s1f <= s1f_fast_cut else ("선입" if avg_s1f <= s1f_mid_cut else "추입")
            can_stalk = bool(s1f_vals and any(v > s1f_fast_cut for v in s1f_vals))

        def _std_g3f_for_run(r_meet: int, r_dist: int, r_moist: int) -> float:
            if r_meet == 2:
                anchors = [(800, 48.0), (900, 49.2), (1000, 50.4), (1110, 51.4), (1200, 52.2), (1400, 53.5)]
            else:
                anchors = [(1000, 36.8), (1200, 37.8), (1300, 38.2), (1400, 38.6), (1600, 39.2), (1700, 39.5), (1800, 39.8), (2000, 40.3)]
            d_val = r_dist if r_dist > 0 else dist
            if d_val <= anchors[0][0]:
                base = anchors[0][1]
            elif d_val >= anchors[-1][0]:
                base = anchors[-1][1]
            else:
                base = anchors[-1][1]
                for idx_a in range(len(anchors) - 1):
                    d0, t0 = anchors[idx_a]
                    d1, t1 = anchors[idx_a + 1]
                    if d0 <= d_val <= d1:
                        base = t0 + (t1 - t0) * ((d_val - d0) / max(d1 - d0, 1))
                        break
            moist_adj = max(-0.6, min(0.3, (6.0 - float(r_moist)) * 0.04))
            return base + moist_adj

        def _normalize_g1f(px: Dict[str, Any], fallback_meet: int) -> Optional[float]:
            raw_g1 = safe_float(px.get("g1f"))
            if not raw_g1 or raw_g1 <= 5.0:
                return None
            p_meet = safe_int(px.get("meet"), fallback_meet) or fallback_meet
            p_rc_time = safe_float(px.get("rc_time"))
            if p_meet != 2:
                if 11.5 <= raw_g1 <= 16.8:
                    return round(raw_g1, 1)
                if p_rc_time and p_rc_time > 45.0:
                    cand = p_rc_time - raw_g1
                    if 11.5 <= cand <= 16.8:
                        return round(cand, 1)
                return None
            else:
                if 15.5 <= raw_g1 <= 22.0:
                    return round(raw_g1, 1)
                if p_rc_time and p_rc_time > 50.0:
                    cand = p_rc_time - raw_g1
                    if 15.5 <= cand <= 22.0:
                        return round(cand, 1)
                return None

        def _std_g1f_for_run(r_meet: int, r_dist: int, r_moist: int) -> float:
            if r_meet == 2:
                anchors = [(800, 16.5), (900, 16.9), (1000, 17.3), (1110, 17.6), (1200, 17.9), (1400, 18.4)]
            else:
                anchors = [(1000, 12.8), (1200, 13.2), (1300, 13.5), (1400, 13.7), (1600, 13.9), (1700, 14.0), (1800, 14.1), (2000, 14.3)]
            d_val = r_dist if r_dist > 0 else dist
            if d_val <= anchors[0][0]:
                base = anchors[0][1]
            elif d_val >= anchors[-1][0]:
                base = anchors[-1][1]
            else:
                base = anchors[-1][1]
                for idx_a in range(len(anchors) - 1):
                    d0, t0 = anchors[idx_a]
                    d1, t1 = anchors[idx_a + 1]
                    if d0 <= d_val <= d1:
                        base = t0 + (t1 - t0) * ((d_val - d0) / max(d1 - d0, 1))
                        break
            moist_adj = max(-0.2, min(0.1, (6.0 - float(r_moist)) * 0.015))
            return base + moist_adj

        run_fsi_ratios: List[float] = []
        run_g3f_ratios: List[float] = []
        for px in past:
            g3 = _normalize_g3f(px, meet)
            g1 = _normalize_g1f(px, meet)
            p_dist = safe_int(px.get("dist"), dist)
            p_meet = safe_int(px.get("meet"), meet) or meet
            p_moist = parse_moisture_from_track(px.get("track_cond"))
            g3_ratio = None
            g1_ratio = None
            if g3 and g3 > 20.0:
                std_g3 = _std_g3f_for_run(p_meet, p_dist, p_moist)
                g3_ratio = (std_g3 / max(g3, 31.0)) * 100.0
                run_g3f_ratios.append(g3_ratio)
            if g1 and g1 > 10.0:
                std_g1 = _std_g1f_for_run(p_meet, p_dist, p_moist)
                g1_ratio = (std_g1 / max(g1, 11.0)) * 100.0
            if g3_ratio is not None and g1_ratio is not None:
                # v3.6 막판버팀(FSI): 결승선 600m(G-3F) 50% + 결승선 200m(G-1F) 50% 합산
                run_fsi_ratios.append(0.5 * g3_ratio + 0.5 * g1_ratio)
            elif g3_ratio is not None:
                run_fsi_ratios.append(g3_ratio)
            elif g1_ratio is not None:
                run_fsi_ratios.append(g1_ratio)

        if meet == 3:
            # v4.6-final 부경 전용: 추입마 초반 느림에 대한 FSI 이중 감점 제거
            pace_hold_bonus = max(0.0, min(1.2, (-avg_delta_s1f) * 0.8))
        else:
            pace_hold_bonus = max(-1.0, min(1.5, (s1f_mid_cut - avg_s1f) * 0.9))
        if run_fsi_ratios:
            fsi = round((sum(run_fsi_ratios) / len(run_fsi_ratios)) + pace_hold_bonus, 1)
        else:
            fsi = round(98.5 + pace_hold_bonus * 0.5, 1)
        fsi = max(88.0, min(108.0, fsi))
        g3f_ratio_avg = round(sum(run_g3f_ratios) / len(run_g3f_ratios), 2) if run_g3f_ratios else None

        # ④ 직전편성(SOS): 경주 등급·평균 스피드 상대 기준선으로 2차 패스에서 산출 (v4.1)
        sos = 0.0
        _sos_last_ord = safe_int(past[0].get("ord"), 5) if (past and valid_speeds) else None
        _sos_last_spd = valid_speeds[0] if (past and valid_speeds) else None

        # ⑤ 게이트·주로(GPB): 경마장(서울/부경) + 실제 함수율 반영
        gpb = _calc_gpb(meet, dist, gate_num, style, track_moisture)

        # ⑦ 컨디션주기(BFI): 1전마 피로반동 오탐 버그 수정 (len(valid_speeds) >= 2 필수)
        bfi, bfi_level, days_since = _calc_bfi(rc_date, past, valid_speeds, extra.get("ptinCycl", 0))

        # ⑧ 조교강도(WIS): 실제 조교횟수(15160316) 우선 + 최근 스피드 모멘텀 결합
        train_cnt = extra.get("trainCount", 0)
        wis_speed = 0.0
        if len(valid_speeds) >= 2:
            wis_speed = max(-18.0, min(24.0, (valid_speeds[0] - valid_speeds[1]) * 3.5))
        elif bfi_level == "warn":
            wis_speed = -8.0

        wis_train = 0.0
        if train_cnt > 0 and avg_train_count > 0:
            wis_train = max(-15.0, min(20.0, ((train_cnt - avg_train_count) / max(avg_train_count, 1.0)) * 25.0))
        wis = int(round(max(-25.0, min(40.0, wis_train * 0.6 + wis_speed * 0.7 if train_cnt > 0 else wis_speed))))

        runner_obj = {
            "gate": gate_num,
            "hrNo": hr_no,
            "name": str(r.get("hrName") or ""),
            "style": style,
            "rating": rating_val,
            "weight": wg_budam,
            "wtDiff": wt_diff,
            "wgtIndec": extra.get("wgtIndec"),
            "jockey": cur_jockey,
            "prevJockey": prev_jockey,
            "jockeyChanged": jockey_changed,
            "jockeyWinRate": jk_win,
            "jockeyPlaceRate": jk_plc,
            "jockeyUpgrade": jockey_upgrade,
            "trainer": trainer_name,
            "trainerPlaceRate": tr_plc,
            "equip": extra.get("equip", ""),
            "equipAdded": bool(extra.get("equipAdded")),
            "trainCount": train_cnt,
            "scratched": bool(extra.get("scratched")) or any(
                k in " ".join([str(r.get("rcNote") or ""), str(r.get("spclMemo") or ""), str(r.get("jkName") or ""), str(r.get("hrName") or "")])
                for k in ("취소", "제외")
            ),
            "tasf": tasf,
            "tasfSource": tasf_source,
            "trialTime": trial.get("rcTime") if trial else None,
            "pai": 0.0,
            "fsi": fsi,
            "sos": sos,
            "_sos_last_ord": _sos_last_ord,
            "_sos_last_spd": _sos_last_spd,
            "gpb": gpb,
            "wbr": wbr,
            "wgHr": wg_hr,
            "bfi": bfi,
            "bfiLevel": bfi_level,
            "daysSince": days_since,
            "wis": wis,
            "s1f": avg_s1f,
            "canStalk": can_stalk,
            "g3f": avg_g3f,
            "_g3fRatio": g3f_ratio_avg,
            "_distStretchPen": dist_stretch_pen,
            "distChange": dist_change,
            "recent5": [safe_int(x.get("ord"), 9) for x in past[:5]],
        }
        scored.append(runner_obj)

    # ④ 직전편성(SOS) 경마장 분리 기준선 (v4.1-final: 1,043R 실증 기반)
    # - 서울(1)·부경(3): 경주 상대 기준선(평균 TASF + 4.5) -> 부경 143.2%(축1-가치2 192.1%), 서울 72.8%
    # - 제주(2): 기존 절대 기준선(93.0) 유지 -> 제주 120~125% 고배당 엔진 보존
    active_scored = [x for x in scored if not x.get("scratched")]
    real_tasfs = [x["tasf"] for x in active_scored if x.get("tasfSource") == "race" and x.get("tasf")]
    all_tasfs = [x["tasf"] for x in active_scored if x.get("tasf")]
    race_avg_tasf = (sum(real_tasfs) / len(real_tasfs)) if real_tasfs else ((sum(all_tasfs) / len(all_tasfs)) if all_tasfs else 85.0)
    race_top_base = race_avg_tasf + 4.5
    for x in scored:
        lo = x.pop("_sos_last_ord", None)
        ls = x.pop("_sos_last_spd", None)
        if not x.get("scratched") and lo is not None and ls is not None:
            if meet == 2:
                expected_spd = 93.0 - (min(lo, 10) - 1) * 1.6
            else:
                expected_spd = race_top_base - (min(lo, 10) - 1) * 1.4
            x["sos"] = round(max(-6.0, min(6.5, (ls - expected_spd) * 0.45)), 1)

    # 전개 유불리(PAI) & 개별 6축 변수 판정 (v4.6-final: 부경만 선행0두 분리 + 추입 G-3F 가산 / 서울·제주는 v4.3-final 보존)
    front_count = sum(1 for x in active_scored if x["style"] == "선행")
    for x in scored:
        g3_rat = x.pop("_g3fRatio", None)
        if x.get("scratched"):
            x["pai"] = 0.0
            x["risk"] = {"level": "none", "count": 0, "reasons": ["출전취소/제외"]}
            continue

        if meet in (1, 3):
            closer_kick = 0.0
            if x["style"] == "추입":
                kick_base = (g3_rat - 100.0) if g3_rat is not None else (float(x.get("fsi") or 98.5) - 100.0)
                if kick_base > 0.5:
                    closer_kick = round(min(2.8, (kick_base - 0.5) * 0.65), 1)
                elif kick_base < -1.0:
                    closer_kick = round(max(-1.0, (kick_base + 1.0) * 0.3), 1)
            if front_count >= 4:
                if x["style"] == "선행":
                    if x.get("canStalk") and x["gate"] <= 6:
                        x["pai"] = -1.8
                    else:
                        x["pai"] = round(-5.5 - (0.5 if x["gate"] >= 8 else 0.0), 1)
                elif x["style"] == "추입":
                    x["pai"] = round(4.5 + closer_kick * 0.5, 1)
                else:
                    x["pai"] = 3.4 if x["gate"] <= 6 else (2.2 if x["gate"] == 7 else 1.0)
            elif front_count == 3:
                if x["style"] == "선행":
                    if x.get("canStalk") and x["gate"] <= 6:
                        x["pai"] = -1.2
                    else:
                        x["pai"] = round(-4.2 - (0.4 if x["gate"] >= 8 else 0.0), 1)
                elif x["style"] == "추입":
                    x["pai"] = round(3.2 + closer_kick * 0.5, 1)
                else:
                    x["pai"] = 2.6 if x["gate"] <= 6 else (1.6 if x["gate"] == 7 else 0.6)
            elif front_count == 1:
                x["pai"] = 4.5 if x["style"] == "선행" else (round(-2.0 + closer_kick, 1) if x["style"] == "추입" else 1.0)
            elif front_count == 0:
                x["pai"] = round(-0.5 + closer_kick, 1) if x["style"] == "추입" else 0.8
            else:
                x["pai"] = 1.5 if x["style"] == "선행" else (0.5 if x["style"] == "선입" else round(-0.6 + closer_kick, 1))
        else:
            if front_count >= 4:
                if x["style"] == "선행":
                    if x.get("canStalk") and x["gate"] <= 6:
                        x["pai"] = -1.8
                    else:
                        x["pai"] = round(-5.5 - (0.5 if x["gate"] >= 8 else 0.0), 1)
                elif x["style"] == "추입":
                    x["pai"] = 4.5
                else:
                    x["pai"] = 3.4 if x["gate"] <= 6 else (2.2 if x["gate"] == 7 else 1.0)
            elif front_count == 3:
                if x["style"] == "선행":
                    if x.get("canStalk") and x["gate"] <= 6:
                        x["pai"] = -1.2
                    else:
                        x["pai"] = round(-4.2 - (0.4 if x["gate"] >= 8 else 0.0), 1)
                elif x["style"] == "추입":
                    x["pai"] = 3.2
                else:
                    x["pai"] = 2.6 if x["gate"] <= 6 else (1.6 if x["gate"] == 7 else 0.6)
            elif front_count <= 1:
                x["pai"] = 5.0 if x["style"] == "선행" else (-2.5 if x["style"] == "추입" else 1.0)
            else:
                x["pai"] = 1.5 if x["style"] == "선행" else (0.5 if x["style"] == "선입" else -0.8)

        # 건조 주로(<=5%)에서는 추입 +0.8 / 선행 -0.6 추가
        if track_moisture <= 5:
            x["pai"] = round(x["pai"] + (0.8 if x["style"] == "추입" else (-0.6 if x["style"] == "선행" else 0.0)), 1)
        x["risk"] = eval_horse_6axes(x, dist, meet)

    # 공정 승률·배당 산출 (보정된 다변량 스코어 + 현실적 온도 T=6.2)
    raw_odds = [r.get("winOdds") for r in runners]
    has_live_odds = any((safe_float(o, 0.0) or 0.0) > 1.0 for o in raw_odds)

    model_scores: List[float] = []
    for x in scored:
        if x.get("scratched"):
            x.pop("_distStretchPen", None)
            model_scores.append(-999.0)
            continue
        # 장거리 고부중(55kg↑) 페널티 / 경량 보너스
        wt_term = 0.0
        if dist >= 1700:
            if x["weight"] >= 55.5:
                wt_term = -3.2
            elif x["weight"] >= 55.0:
                wt_term = -1.8
            elif x["weight"] <= 53.5:
                wt_term = +1.4
        else:
            wt_term = (54.0 - x["weight"]) * 0.25
        # v3.6 직전 경주 대비 부중 급감량 보너스 / 급증량 페널티 (±2.0kg 이상부터 적용, 상한 ±2.0점)
        raw_wt_diff = float(x.get("wtDiff") or 0.0)
        wt_diff_term = max(-2.0, min(2.0, -raw_wt_diff * 0.45)) if abs(raw_wt_diff) >= 2.0 else 0.0

        # v3.2 382경주 실증 최적화: TASF(109.7%)·WBR(106.7%)·조교사(92.6%) 강화, 기수 인기쏠림(65.7%) 적정화
        people_term = (
            (x["jockeyPlaceRate"] - 19.0) * 0.12
            + (x["trainerPlaceRate"] - 19.0) * 0.16
            + max(-1.8, min(2.4, x["jockeyUpgrade"] * 0.16))
        )
        wbr_base = 20.0 if meet == 2 else 11.2
        wbr_scale = 0.85 if meet == 2 else 1.4
        wbr_term = max(-2.2, min(2.4, (wbr_base - float(x.get("wbr") or wbr_base)) * wbr_scale))
        equip_term = 1.0 if x["equipAdded"] else 0.0
        bfi_term = 1.2 if x["bfiLevel"] == "good" else (-1.8 if x["bfiLevel"] == "warn" else 0.0)
        rating_term = ((x["rating"] - race_avg_rating) * 0.06) if (x["rating"] > 0 and race_avg_rating > 0) else 0.0
        prior_penalty = -2.2 if x.get("tasfSource") == "prior" else 0.0
        dist_stretch_term = float(x.pop("_distStretchPen", 0.0) or 0.0)

        # v4.8-seoul-test: 부경(3)·제주(2) 100% 보존 / 서울(1) 직선 500m pai_w=0.40·fsi_w=0.22 적용
        pai_w = 0.0 if meet == 2 else 0.40
        fsi_w = 0.0 if meet == 2 else (0.24 if meet == 3 else 0.22)

        s = (
            0.62 * x["tasf"]
            + pai_w * x["pai"]
            + fsi_w * (x["fsi"] - 100.0)
            + 0.18 * x["sos"]
            + 0.45 * x["gpb"]
            + 0.08 * x["wis"]
            + wt_term
            + wt_diff_term
            + wbr_term
            + people_term
            + equip_term
            + bfi_term
            + rating_term
            + prior_penalty
            + dist_stretch_term
        )
        model_scores.append(s)

    valid_scores = [s for s in model_scores if s > -900.0]
    m_max = max(valid_scores) if valid_scores else 0.0
    exps = [math.exp((s - m_max) / 5.8) if s > -900.0 else 0.0 for s in model_scores]
    exp_sum = sum(exps) or 1.0
    model_probs = [e / exp_sum for e in exps]

    if has_live_odds:
        # 빌 벤터 2단계 결합 (모델 55% + 시장 FLB 보정확률 45% 로그 선형 결합)
        market_probs = calc_fair_probs(raw_odds, power=1.15)
        blended_raw = []
        for mp, kp, x in zip(model_probs, market_probs, scored):
            if x.get("scratched") or mp <= 0:
                blended_raw.append(0.0)
            else:
                blended_raw.append((max(mp, 1e-4) ** 0.55) * (max(kp, 1e-4) ** 0.45))
        b_sum = sum(blended_raw) or 1.0
        final_probs = [b / b_sum for b in blended_raw]
    else:
        final_probs = model_probs

    for x, p in zip(scored, final_probs):
        if x.get("scratched"):
            x["fairWinPct"] = 0.0
            x["fairOdds"] = 0.0
        else:
            pct = round(p * 100.0, 1)
            x["fairWinPct"] = pct
            x["fairOdds"] = round(100.0 / max(pct, 0.5), 1)

    volatility = eval_race_6axes(scored, track_moisture)
    strategy = assign_3tier_strategy(scored, dist, volatility, meet=meet)

    return {
        "race_id": race_id,
        "rc_date": rc_date,
        "meet": meet,
        "rc_no": rc_no,
        "dist": dist,
        "grade": grade,
        "track_cond": cond_label,
        "status": "UPCOMING",
        "race_json": {
            "race_id": race_id,
            "meetName": MEET_NAMES.get(meet, str(meet)),
            "dist": dist,
            "grade": grade,
            "startTime": start_time,
            "trackInfo": {
                "moisture": track_moisture,
                "condLabel": cond_label,
                "sandAvg": t_info.get("sandAvg"),
                "sandDate": t_info.get("sandDate", ""),
            },
            "volatility": volatility,
            "strategy": strategy,
            "runners": scored,
        },
        "result_json": None,
    }


def _compute_past_speeds(past: List[Dict[str, Any]], default_meet: int) -> List[float]:
    speeds: List[float] = []
    for x in past:
        rc_t = safe_float(x.get("rc_time"))
        d = safe_int(x.get("dist"), 0)
        m = safe_int(x.get("meet"), default_meet) or default_meet
        moist = parse_moisture_from_track(x.get("track_cond"))
        wg = safe_float(x.get("wg_budam"))
        sp = calc_speed_rating(rc_t, d, m, moisture=moist, wg_budam=wg)
        if sp is not None:
            speeds.append(sp)
        elif safe_float(x.get("speed_rating")) is not None:
            speeds.append(safe_float(x.get("speed_rating")))
    return speeds


def _recency_weighted_tasf(valid_speeds: List[float]) -> float:
    top3 = valid_speeds[:3]
    weights = [0.50, 0.32, 0.18][:len(top3)]
    w_sum = sum(weights)
    return round(sum(s * w for s, w in zip(top3, weights)) / w_sum, 1)


def _compute_seoul_tasf_v48(past: List[Dict[str, Any]], target_dist: int) -> Tuple[List[float], Optional[float]]:
    """v4.8-seoul-test 전용(meet==1): 일별 주로편차(daily_var_sec) + 우승마 상대속도(30%) + 동거리(±100m) 가중 TASF."""
    weighted_items: List[Tuple[float, float]] = []
    raw_speeds: List[float] = []
    for x in past:
        rc_t = safe_float(x.get("rc_time"))
        d = safe_int(x.get("dist"), 0)
        m = safe_int(x.get("meet"), 1) or 1
        moist = parse_moisture_from_track(x.get("track_cond"))
        wg = safe_float(x.get("wg_budam"))
        sp = None
        if rc_t and rc_t > 10.0 and d > 0:
            par = get_par_time(m, d)
            adj_t = rc_t
            dist_scale = d / 1200.0
            if moist is not None:
                adj_t += (moist - 7) * 0.075 * dist_scale
            d_var = safe_float(x.get("daily_var_sec"))
            if d_var is not None:
                # daily_var_sec = (당일 실제기록 - 기준기록) 중앙값. 빠른 날(<0)이면 adj_t에 시간을 더해 거품 제거
                adj_t -= d_var * dist_scale
            if wg is not None and 45.0 <= wg <= 65.0:
                adj_t -= (wg - 54.0) * 0.065
            abs_spd = max(45.0, min(115.0, 90.0 + (par - adj_t) * 4.0))
            win_t = safe_float(x.get("win_time"))
            if win_t and win_t > 10.0 and rc_t >= win_t - 0.05:
                rel_gap = max(0.0, rc_t - win_t)
                rel_spd = max(55.0, min(96.0, 93.0 - rel_gap * 5.0))
                sp = round(0.70 * abs_spd + 0.30 * rel_spd, 1)
            else:
                sp = round(abs_spd, 1)
        elif safe_float(x.get("speed_rating")) is not None:
            sp = safe_float(x.get("speed_rating"))
        if sp is not None:
            raw_speeds.append(sp)
            diff_d = abs(d - target_dist) if (d > 0 and target_dist > 0) else 0
            d_mult = 1.25 if diff_d <= 100 else (1.00 if diff_d <= 200 else 0.72)
            weighted_items.append((sp, d_mult))
    if not weighted_items:
        return [], None
    top3 = weighted_items[:3]
    base_w = [0.50, 0.32, 0.18][:len(top3)]
    num = sum(sp * (bw * dm) for (sp, dm), bw in zip(top3, base_w))
    den = sum(bw * dm for (_, dm), bw in zip(top3, base_w)) or 1.0
    return raw_speeds, round(num / den, 1)


def _calc_gpb(meet: int, dist: int, gate_num: int, style: str, track_moisture: int) -> float:
    # 서울(1)은 급커브로 내선 유리 폭이 부경(3)보다 큼
    seoul_boost = 1.15 if meet == 1 else (0.85 if meet == 3 else 1.0)
    if dist <= 1200:
        if gate_num <= 4:
            gpb = (2.4 if style == "선행" else 1.2) * seoul_boost
        elif gate_num >= 9:
            gpb = (-3.2 if style == "선행" else -1.4) * seoul_boost
        else:
            gpb = 0.2
    else:
        if gate_num <= 4:
            gpb = (1.8 if style in ("선행", "선입") else 0.8) * seoul_boost
        elif gate_num >= 10:
            gpb = (-2.8 if style == "선행" else -0.6) * seoul_boost
        else:
            gpb = 0.0

    # 함수율 연동: 다습/포화(12%↑) 내선 선행 보너스, 건조(5%↓) 외곽 추입 소폭 완화
    if track_moisture >= 12 and style == "선행" and gate_num <= 5:
        gpb += 1.4
    elif track_moisture >= 15 and gate_num >= 9 and style == "추입":
        gpb -= 1.0
    elif track_moisture <= 5 and style == "추입":
        gpb += 0.6
    return round(gpb, 1)


def _calc_bfi(
    rc_date: str, past: List[Dict[str, Any]], valid_speeds: List[float], ptin_cycl: int = 0
) -> Tuple[str, str, Optional[int]]:
    bfi = "보합세"
    bfi_level = "mid"
    days_since = None
    if past and past[0].get("rc_date"):
        try:
            cur_d = dt.datetime.strptime(rc_date, "%Y%m%d").date()
            prev_d = dt.datetime.strptime(str(past[0]["rc_date"]), "%Y%m%d").date()
            days_since = (cur_d - prev_d).days
        except ValueError:
            days_since = None
    # v4.7-final: KRA 성적 API 누락으로 days_since가 65일↑ 오탐 시 출마표 실제 출주주기(1~8주) 우선 신뢰
    if ptin_cycl and 1 <= ptin_cycl <= 8:
        cycl_days = ptin_cycl * 7
        if days_since is None or (days_since >= 65 and cycl_days < 65):
            days_since = cycl_days
    elif days_since is None and ptin_cycl > 0:
        days_since = ptin_cycl * 7

    if days_since is not None:
        if days_since >= 65:
            bfi, bfi_level = "휴양복귀", "warn"
        elif len(valid_speeds) >= 2 and days_since <= 21 and valid_speeds[0] >= max(valid_speeds):
            # 1전마 오탐 방지: 최소 2전 이상 기록이 있을 때만 피로반동 판정
            bfi, bfi_level = "피로반동", "warn"
        elif len(valid_speeds) >= 2 and (valid_speeds[0] - valid_speeds[1]) >= 2.5 and 24 <= days_since <= 56:
            bfi, bfi_level = "상승피크", "good"
        elif len(valid_speeds) >= 2 and (valid_speeds[0] - valid_speeds[1]) >= 1.0:
            bfi, bfi_level = "상승세", "good"
        elif len(valid_speeds) >= 2 and (valid_speeds[0] - valid_speeds[1]) <= -3.0 and safe_int(past[0].get("ord"), 9) != 1:
            bfi, bfi_level = "피로누적", "warn"
        elif days_since <= 18:
            bfi, bfi_level = "과열주의", "warn"
    return bfi, bfi_level, days_since


# ============================================================================
# 성적 + 확정배당 수집 (results / backfill)
# ============================================================================

def collect_results(
    rc_date: str,
    meet: int,
    service_key: str,
    worker_url: str = "",
    admin_key: str = "",
    include_dividends: bool = True,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
    rows = fetch_kra_api(KRA_RACE_RESULT_URL, rc_date, meet, service_key, worker_url, admin_key)
    div_map = fetch_dividends(rc_date, meet, service_key, worker_url, admin_key, pool_filter="QNL") if (rows and include_dividends) else {}

    runs_by_rc: Dict[int, List[Dict[str, Any]]] = {}
    horses_by_rc: Dict[int, Dict[str, Dict[str, Any]]] = {}
    race_groups: Dict[int, List[Dict[str, Any]]] = {}

    for row in rows:
        rc_no = safe_int(row.get("rcNo"), 0)
        hr_no = str(row.get("hrNo") or "").strip()
        if rc_no <= 0 or not hr_no:
            continue
        dist = safe_int(row.get("rcDist"), 0)
        rc_time = parse_race_time(row.get("rcTime"))
        ord_num = safe_int(row.get("ord"), 99)
        wg_budam = safe_float(row.get("wgBudam"))
        wg_hr, wg_diff = parse_horse_weight_with_diff(row.get("wgHr"))
        track_str = str(row.get("track") or "")
        moisture = parse_moisture_from_track(track_str)
        speed_rating = calc_speed_rating(rc_time, dist, meet, moisture=moisture, wg_budam=wg_budam)

        run_item = {
            "run_id": f"{rc_date}_{meet}_{rc_no}_{hr_no}",
            "hr_no": hr_no,
            "hr_name": str(row.get("hrName") or ""),
            "rc_date": rc_date,
            "meet": meet,
            "rc_no": rc_no,
            "dist": dist,
            "ord": ord_num,
            "rc_time": rc_time,
            "s1f": extract_first_float(row, ["s1f", "seS1fAccTime", "buS1fTime", "buS1fAccTime", "jeS1fTime", "jeS1fAccTime", "jjS1fAccTime", "sjS1fAccTime", "s1fAccTime", "rcTimeS1f"]),
            "g3f": extract_first_float(row, ["g3f", "seG3fAccTime", "buG3fTime", "buG3fAccTime", "jeG3fTime", "jeG3fAccTime", "jjG3fAccTime", "sjG3fAccTime", "g3fAccTime", "rcTimeG3f"]),
            "g1f": extract_first_float(row, ["g1f", "seG1fAccTime", "buG1fTime", "buG1fAccTime", "jeG1fTime", "jeG1fAccTime", "jjG1fAccTime", "sjG1fAccTime", "g1fAccTime", "rcTimeG1f"]),
            "wg_budam": wg_budam,
            "wg_hr": wg_hr,
            "track_cond": track_str,
            "jockey": str(row.get("jkName") or ""),
            "trainer": str(row.get("trName") or ""),
            "speed_rating": speed_rating,
        }
        runs_by_rc.setdefault(rc_no, []).append(run_item)

        race_groups.setdefault(rc_no, []).append({
            "ord": ord_num,
            "gate": safe_int(row.get("chulNo"), 0),
            "hrNo": hr_no,
            "name": str(row.get("hrName") or ""),
            "jockey": str(row.get("jkName") or ""),
            "rcTime": rc_time,
            "winOdds": safe_float(row.get("winOdds")),
            "plcOdds": safe_float(row.get("plcOdds")),
            "wgHr": wg_hr,
            "wgDiff": wg_diff,
            "dist": dist,
            "grade": str(row.get("rank") or ""),
            "track": track_str,
        })

        origin_val = str(row.get("prdCty") or row.get("birthPlace") or "").strip()
        horses_by_rc.setdefault(rc_no, {})[hr_no] = {
            "hr_no": hr_no,
            "hr_name": str(row.get("hrName") or ""),
            "origin": origin_val,
            "sex": str(row.get("sex") or ""),
            "age": safe_int(row.get("age"), 0) or None,
            "sire": "",
            "dam": "",
            "trainer": str(row.get("trName") or ""),
            "rating": safe_int(row.get("rating"), 0) or None,
            "best_tasf": speed_rating,
            "profile_json": None,
        }

    runs: List[Dict[str, Any]] = []
    horses_map: Dict[str, Dict[str, Any]] = {}
    race_updates: List[Dict[str, Any]] = []
    for rc_no, items in sorted(race_groups.items()):
        # 미진행 경주 방어: KRA 성적 API는 출발 전 경주도 ord=0(출전제외=95) 빈 행을 내려줌
        valid_finishers = [x for x in items if 1 <= x["ord"] <= 20]
        ords_present = {x["ord"] for x in valid_finishers}
        if not (1 in ords_present and 2 in ords_present):
            print(f"[SKIP] {rc_date} meet={meet} {rc_no}R: 미확정/미진행 경주(1·2착 없음) 건너뜀")
            continue

        # 실제 완주마(1~20착) 우선 정렬, 출전제외/중지(0 또는 90+)는 하단으로
        items_sorted = sorted(items, key=lambda x: (x["ord"] if 1 <= x["ord"] <= 20 else 999, x["gate"]))
        top3 = sorted(valid_finishers, key=lambda x: x["ord"])[:3]
        first_it = top3[0]
        race_updates.append({
            "race_id": f"{rc_date}_{meet}_{rc_no}",
            "rc_date": rc_date,
            "meet": meet,
            "rc_no": rc_no,
            "dist": first_it["dist"],
            "grade": first_it["grade"],
            "track_cond": (first_it["track"] if (first_it["track"] and "(0%)" not in first_it["track"]) else ""),
            "status": "FINISHED",
            "race_json": None,
            "result_json": {
                "top3": [{"ord": x["ord"], "gate": x["gate"], "name": x["name"], "winOdds": x["winOdds"]} for x in top3],
                "dividends": div_map.get(rc_no, {}),
                "finish_order": [
                    {"ord": x["ord"], "gate": x["gate"], "hrNo": x["hrNo"], "name": x["name"], "rcTime": x["rcTime"]}
                    for x in items_sorted
                ],
            },
        })
        for ri in runs_by_rc.get(rc_no, []):
            if 1 <= ri["ord"] <= 20:
                runs.append(ri)
        for h_no, h_obj in horses_by_rc.get(rc_no, {}).items():
            horses_map[h_no] = h_obj

    return race_updates, runs, list(horses_map.values())


def get_backfill_dates(weeks: int = 8) -> List[str]:
    now = dt.datetime.now(KST).date()
    start = now - dt.timedelta(days=max(1, weeks) * 7)
    dates: List[str] = []
    cur = start
    while cur < now:
        if cur.weekday() in (4, 5, 6):
            dates.append(cur.strftime("%Y%m%d"))
        cur += dt.timedelta(days=1)
    return dates


def run_backfill(weeks: int, service_key: str, worker_url: str, admin_key: str) -> None:
    dates = get_backfill_dates(weeks)
    total_runs = 0
    total_horses = 0
    print(f"[BACKFILL] 최근 {weeks}주 ({len(dates)}일) 과거 경주 성적 적재 시작: {dates[0]} ~ {dates[-1]}")

    for idx, rc_date in enumerate(dates, start=1):
        day_runs: List[Dict[str, Any]] = []
        day_horses: Dict[str, Dict[str, Any]] = {}
        for meet in (1, 2, 3):
            try:
                _, runs, horses = collect_results(
                    rc_date, meet, service_key, worker_url, admin_key, include_dividends=False
                )
                day_runs.extend(runs)
                for h in horses:
                    day_horses[h["hr_no"]] = h
            except Exception as exc:
                print(f"[BACKFILL WARN] date={rc_date} meet={meet} 건너뜀: {exc}")
            time.sleep(0.15)

        if not day_runs:
            print(f"[BACKFILL {idx}/{len(dates)}] {rc_date}: 경주 기록 없음")
            continue

        res = push_sync_to_worker(worker_url, admin_key, [], list(day_horses.values()), day_runs)
        total_runs += len(day_runs)
        total_horses += len(day_horses)
        print(f"[BACKFILL {idx}/{len(dates)}] {rc_date} 저장 완료: runs={len(day_runs)}, horses={len(day_horses)}, calls={res.get('calls')}")

    print(f"[BACKFILL DONE] 누적 저장 합계: runs={total_runs}, horses_updates={total_horses}")



def _extract_quinella_dividend(div_for_race: Dict[str, Any], g1: int, g2: int) -> float:
    """15058559 확정배당 맵에서 복승식(QNL/복승식) 확정 배당률을 추출합니다."""
    if not div_for_race:
        return 0.0
    target = {int(g1), int(g2)}
    for pool_key, entries in div_for_race.items():
        pk = str(pool_key).upper()
        if "QNL" in pk or "복승" in str(pool_key):
            if "복연" in str(pool_key) or "삼복" in str(pool_key):
                continue
            for e in (entries or []):
                c1 = safe_int(e.get("chulNo1"), 0)
                c2 = safe_int(e.get("chulNo2"), 0)
                if c1 > 0 and c2 > 0 and {c1, c2} == target:
                    return float(safe_float(e.get("rate"), 0.0) or 0.0)
            # 조합 매칭 키가 다르면 첫 번째 복승 배당 반환 (단일 적중 기준)
            if entries:
                return float(safe_float(entries[0].get("rate"), 0.0) or 0.0)
    return 0.0


def run_backtest(weeks: int, service_key: str, worker_url: str, admin_key: str) -> None:
    """
    무료 한도·운영 DB 무영향(Zero D1 Write) 8주 워크포워드 시뮬레이션.
    - 최초 3주는 워밍업(과거 기록 누적 전용), 이후 최근 `weeks`주 경주를 누수 0%(rc_date < 당일) 조건으로 평가.
    - 실제 KRA 확정 성적 + 확정 복승 배당(15058559)으로 역할별 적중률·단승/복승 회수율·단독 지표력 리포트 출력.
    """
    warmup_weeks = 3
    total_weeks = max(1, weeks) + warmup_weeks
    now = dt.datetime.now(KST).date()
    start = now - dt.timedelta(days=total_weeks * 7)
    eval_start_str = (now - dt.timedelta(days=max(1, weeks) * 7)).strftime("%Y%m%d")

    dates: List[str] = []
    cur = start
    while cur <= now:
        if cur.weekday() in (4, 5, 6):
            dates.append(cur.strftime("%Y%m%d"))
        cur += dt.timedelta(days=1)

    print(f"======================================================================")
    print(f"[BACKTEST v4.8-SEOUL-TEST] 부경 v4.6 S-1F + 첫 장거리(+300m↑) 감점 + ptinCycl 휴양오탐 수정 + 제주 v4.3 보존")
    print(f"  워밍업 포함 전체 구간: {dates[0]} ~ {dates[-1]} ({len(dates)}일) | 평가 시작일: {eval_start_str}")
    print(f"  운영 DB 쓰기: 0건 (읽기 전용 시뮬레이션)")
    print(f"======================================================================")

    # 기수·조교사 통산 성적 1회 캐싱 (총 6회 API 호출)
    people_cache: Dict[int, Tuple[Dict[str, Dict[str, float]], Dict[str, Dict[str, float]]]] = {}
    for meet in (1, 2, 3):
        try:
            people_cache[meet] = fetch_people_stats(meet, service_key, worker_url, admin_key)
        except Exception as exc:
            print(f"[BT WARN] 통산전적 meet={meet} 실패: {exc}")
            people_cache[meet] = ({}, {})
        time.sleep(0.15)

    # 메모리 내 과거 기록 누적 (항상 현재 날짜 이전 경주만 들어있음)
    in_mem_history: Dict[str, List[Dict[str, Any]]] = {}

    eval_races = 0
    go_races = 0
    pass_races = 0
    role_stats: Dict[str, Dict[str, Any]] = {
        k: {"total": 0, "win": 0, "top2": 0, "top3": 0, "win_ret": 0.0}
        for k in ("core", "value", "joker", "fade", "normal")
    }
    go_core = {"total": 0, "win": 0, "top2": 0, "top3": 0, "win_ret": 0.0}
    pass_core = {"total": 0, "win": 0, "top2": 0, "top3": 0, "win_ret": 0.0}
    go_combo = {"races": 0, "bets": 0, "hits": 0, "q_ret": 0.0, "q_div_hits": 0}
    meet_stats: Dict[int, Dict[str, Any]] = {
        m: {"races": 0, "go": 0, "core_win": 0, "core_top3": 0, "core_ret": 0.0, "q_hits": 0, "q_bets": 0, "q_ret": 0.0}
        for m in (1, 2, 3)
    }
    feats = [
        ("fairWinPct", True), ("tasf", True), ("jockeyPlaceRate", True),
        ("trainerPlaceRate", True), ("wbr", False), ("fsi", True),
        ("pai", True), ("gpb", True), ("sos", True), ("rating", True),
    ]
    upset_day_records: Dict[str, List[Dict[str, Any]]] = {}
    feat_perf: Dict[str, Dict[str, Any]] = {
        f: {"win": 0, "top2": 0, "top3": 0, "top3_pool": 0, "ret": 0.0} for f, _ in feats
    }
    season_stats: Dict[str, Dict[str, Any]] = {
        s: {"races": 0, "go": 0, "core_win": 0, "core_ret": 0.0, "tasf1_win": 0, "tasf1_ret": 0.0}
        for s in ("winter", "non_winter")
    }
    # [7] 복승(QNL) 심층 검증 통계 (경마장별 × 패턴별 / 사전 Harville 공정배당 구간별 / 적중 배당대 분포)
    qnl_patterns = ("cur_rec", "core_val2", "tri_box3", "tasf_box3")
    qnl_fair_bins = ("low_lt8", "mid_8_20", "high_20p")
    qnl_hit_bins = ("lt6", "6_15", "15_30", "30p")
    qnl_detail: Dict[int, Dict[str, Any]] = {
        m: {
            "pat": {p: {"races": 0, "bets": 0, "hits": 0, "ret": 0.0} for p in qnl_patterns},
            "fair_bin": {b: {"bets": 0, "hits": 0, "ret": 0.0} for b in qnl_fair_bins},
            "hit_bin": {b: {"hits": 0, "ret": 0.0} for b in qnl_hit_bins},
            "ev12_hits": 0,
            "ev12_ret": 0.0,
        }
        for m in (1, 2, 3)
    }
    # [8] 보정스피드(TASF) 1~4위 순위별 입상률(1/2/3/4착) 및 4위-5위 단층 격차 시뮬레이션
    seoul_v48_diag: Dict[str, Any] = {
        "by_grade": {g: {"races": 0, "go": 0, "cur_bets": 0, "cur_hits": 0, "cur_ret": 0.0, "cv2_bets": 0, "cv2_hits": 0, "cv2_ret": 0.0} for g in ("6등급", "5등급", "4등급", "3~1등급", "기타")},
        "by_fade": {k: {"go": 0, "cur_bets": 0, "cur_hits": 0, "cur_ret": 0.0, "cv2_bets": 0, "cv2_hits": 0, "cv2_ret": 0.0} for k in ("fade_yes", "fade_no")},
        "ex6_cur": {"go": 0, "bets": 0, "hits": 0, "ret": 0.0},
        "ex6_cv2": {"go": 0, "bets": 0, "hits": 0, "ret": 0.0},
    }
    tasf_rank_stats: Dict[int, Dict[str, Any]] = {
        m: {
            "races": 0,
            "ranks": {rk: {"win": 0, "top2": 0, "top3": 0, "top4": 0, "win_ret": 0.0} for rk in (1, 2, 3, 4)},
            "box4_qnl_hits": 0,
            "box4_qnl_ret": 0.0,
            "box4_trio_hits": 0,
            "box4_top3_ge2": 0,
            "gap_bins": {
                gb: {"races": 0, "qnl_hits": 0, "qnl_ret": 0.0, "trio_hits": 0}
                for gb in ("lt3", "3_5", "ge5")
            },
        }
        for m in (0, 1, 2, 3)  # 0=전체, 1=서울, 2=제주, 3=부경
    }

    for d_idx, rc_date in enumerate(dates, start=1):
        is_eval_day = rc_date >= eval_start_str
        day_eval_cnt = 0
        for meet in (1, 2, 3):
            try:
                rows = fetch_kra_api(KRA_RACE_RESULT_URL, rc_date, meet, service_key, worker_url, admin_key)
            except Exception as exc:
                print(f"[BT WARN] 성적 조회 실패 {rc_date} meet={meet}: {exc}")
                continue
            time.sleep(0.12)
            if not rows:
                continue

            div_map: Dict[int, Dict[str, Any]] = {}
            if is_eval_day:
                try:
                    div_map = fetch_dividends(rc_date, meet, service_key, worker_url, admin_key)
                except Exception:
                    div_map = {}
                time.sleep(0.10)

            # 경주별 그룹화
            by_rc: Dict[int, List[Dict[str, Any]]] = {}
            for row in rows:
                rc_no = safe_int(row.get("rcNo"), 0)
                hr_no = str(row.get("hrNo") or "").strip()
                if rc_no > 0 and hr_no:
                    by_rc.setdefault(rc_no, []).append(row)

            jockey_stats, trainer_stats = people_cache.get(meet, ({}, {}))
            day_new_runs: List[Tuple[str, Dict[str, Any]]] = []
            seoul_day_vars: List[float] = []

            for rc_no, rc_rows in sorted(by_rc.items()):
                # 실제 완주마(1~20착) 검증
                valid_res = []
                for row in rc_rows:
                    ord_num = safe_int(row.get("ord"), 99)
                    gate_num = safe_int(row.get("chulNo"), 0)
                    if 1 <= ord_num <= 20 and gate_num > 0:
                        valid_res.append((ord_num, gate_num, safe_float(row.get("winOdds"), 0.0) or 0.0, row))
                ords_set = {x[0] for x in valid_res}
                if not (1 in ords_set and 2 in ords_set) or len(valid_res) < 4:
                    continue
                valid_res.sort(key=lambda x: x[0])

                # 1) 평가일이면 미래 정보(ord, rcTime, winOdds) 제거한 사전 출전표로 v3.1 시뮬레이션
                if is_eval_day:
                    track_str = str(valid_res[0][3].get("track") or "")
                    moist = parse_moisture_from_track(track_str)
                    # 동점 정렬 착시 방지: 반드시 착순순이 아닌 게이트 번호(chulNo)순으로 중립 정렬 후 투입
                    pre_entries = []
                    for _, _, _, row in sorted(valid_res, key=lambda x: x[1]):
                        pre_entries.append({
                            "rcNo": rc_no,
                            "chulNo": row.get("chulNo"),
                            "hrNo": row.get("hrNo"),
                            "hrName": row.get("hrName"),
                            "rcDist": row.get("rcDist"),
                            "rank": row.get("rank"),
                            "rating": row.get("rating"),
                            "wgBudam": row.get("wgBudam"),
                            "wgHr": row.get("wgHr"),
                            "jkName": row.get("jkName"),
                            "trName": row.get("trName"),
                        })
                    payload = build_race_payload(
                        rc_date=rc_date,
                        meet=meet,
                        rc_no=rc_no,
                        runners=pre_entries,
                        history_map=in_mem_history,
                        track_info={"moisture": moist, "sandAvg": None, "sandDate": ""},
                        chulma_map={},
                        jockey_chg_map={},
                        jockey_stats=jockey_stats,
                        trainer_stats=trainer_stats,
                        trial_map={},
                    )
                    rec = payload["race_json"]
                    runners_scored = rec["runners"]
                    st = rec["strategy"]
                    mode = st.get("mode", "PASS")
                    core_gates = st.get("coreGates") or []
                    combos = st.get("recommendedCombos") or []

                    top3_gates = [x[1] for x in valid_res[:3]]
                    win_gate = top3_gates[0]
                    top2_set = set(top3_gates[:2])
                    win_odds_map = {x[1]: x[2] for x in valid_res[:3]}

                    eval_races += 1
                    day_eval_cnt += 1
                    ms = meet_stats[meet]
                    ms["races"] += 1

                    if mode == "GO":
                        go_races += 1
                        ms["go"] += 1
                        go_combo["races"] += 1
                        go_combo["bets"] += len(combos)
                        ms["q_bets"] += len(combos)
                        hit_q = False
                        for cb in combos:
                            parts = [int(z) for z in str(cb).split("-") if z.isdigit()]
                            if len(parts) == 2 and parts[0] in top2_set and parts[1] in top2_set:
                                hit_q = True
                                q_div = _extract_quinella_dividend(div_map.get(rc_no, {}), parts[0], parts[1])
                                go_combo["hits"] += 1
                                ms["q_hits"] += 1
                                if q_div > 0:
                                    go_combo["q_ret"] += q_div
                                    go_combo["q_div_hits"] += 1
                                    ms["q_ret"] += q_div
                                break

                        # [7] 복승 심층 비교 집계 (기존 GO 추천 조합은 전혀 변경하지 않고 병렬 비교)
                        qd = qnl_detail[meet]
                        race_div_obj = div_map.get(rc_no, {})
                        val_gates = [int(g) for g in (st.get("valueGates") or [])]
                        core_g_list = [int(g) for g in (st.get("coreGates") or [])]

                        def _eval_qnl_set(pat_key: str, pair_list: List[Tuple[int, int]]) -> None:
                            if not pair_list:
                                return
                            ps = qd["pat"][pat_key]
                            ps["races"] += 1
                            ps["bets"] += len(pair_list)
                            for g1, g2 in pair_list:
                                if g1 in top2_set and g2 in top2_set:
                                    ps["hits"] += 1
                                    d_val = _extract_quinella_dividend(race_div_obj, g1, g2)
                                    if d_val > 0:
                                        ps["ret"] += d_val
                                    break

                        # 패턴 A: 현재 추천 3~4조합
                        cur_pairs: List[Tuple[int, int]] = []
                        for cb in combos:
                            pts = [int(z) for z in str(cb).split("-") if z.isdigit()]
                            if len(pts) == 2:
                                cur_pairs.append((pts[0], pts[1]))
                        _eval_qnl_set("cur_rec", cur_pairs)

                        # 패턴 B: 축1-가치2 (2조합만, 조커 제외)
                        if core_g_list and val_gates:
                            _eval_qnl_set("core_val2", [(core_g_list[0], vg) for vg in val_gates[:2]])

                        # [9] 서울(v4.8-SEOUL-TEST) 등급별·거품필터별 심층 집계
                        if meet == 1:
                            g_str = str(rec.get("grade") or "")
                            if "6등급" in g_str:
                                g_key = "6등급"
                            elif "5등급" in g_str:
                                g_key = "5등급"
                            elif "4등급" in g_str:
                                g_key = "4등급"
                            elif any(k in g_str for k in ("1등급", "2등급", "3등급")):
                                g_key = "3~1등급"
                            else:
                                g_key = "기타"
                            bg = seoul_v48_diag["by_grade"][g_key]
                            bg["go"] += 1
                            bg["cur_bets"] += len(cur_pairs)
                            cur_hit_div = 0.0
                            for g1, g2 in cur_pairs:
                                if g1 in top2_set and g2 in top2_set:
                                    cur_hit_div = _extract_quinella_dividend(race_div_obj, g1, g2)
                                    bg["cur_hits"] += 1
                                    bg["cur_ret"] += cur_hit_div
                                    break
                            cv2_pairs = [(core_g_list[0], vg) for vg in val_gates[:2]] if (core_g_list and val_gates) else []
                            cv2_hit_div = 0.0
                            cv2_hit_flag = 0
                            if cv2_pairs:
                                bg["cv2_bets"] += len(cv2_pairs)
                                for g1, g2 in cv2_pairs:
                                    if g1 in top2_set and g2 in top2_set:
                                        cv2_hit_div = _extract_quinella_dividend(race_div_obj, g1, g2)
                                        cv2_hit_flag = 1
                                        bg["cv2_hits"] += 1
                                        bg["cv2_ret"] += cv2_hit_div
                                        break
                            f_key = "fade_yes" if (st.get("fadeGates") or []) else "fade_no"
                            bf = seoul_v48_diag["by_fade"][f_key]
                            bf["go"] += 1
                            bf["cur_bets"] += len(cur_pairs)
                            if cur_hit_div > 0:
                                bf["cur_hits"] += 1
                                bf["cur_ret"] += cur_hit_div
                            if cv2_pairs:
                                bf["cv2_bets"] += len(cv2_pairs)
                                if cv2_hit_flag:
                                    bf["cv2_hits"] += 1
                                    bf["cv2_ret"] += cv2_hit_div
                            if g_key != "6등급":
                                seoul_v48_diag["ex6_cur"]["go"] += 1
                                seoul_v48_diag["ex6_cur"]["bets"] += len(cur_pairs)
                                if cur_hit_div > 0:
                                    seoul_v48_diag["ex6_cur"]["hits"] += 1
                                    seoul_v48_diag["ex6_cur"]["ret"] += cur_hit_div
                                if cv2_pairs:
                                    seoul_v48_diag["ex6_cv2"]["go"] += 1
                                    seoul_v48_diag["ex6_cv2"]["bets"] += len(cv2_pairs)
                                    if cv2_hit_flag:
                                        seoul_v48_diag["ex6_cv2"]["hits"] += 1
                                        seoul_v48_diag["ex6_cv2"]["ret"] += cv2_hit_div

                        # 패턴 C: 상위 3두 삼각박스 (Core1 + Core2/Value1 + Value2 -> 3조합)
                        tri_pool: List[int] = []
                        for g in core_g_list + val_gates:
                            if g not in tri_pool:
                                tri_pool.append(g)
                            if len(tri_pool) == 3:
                                break
                        if len(tri_pool) == 3:
                            _eval_qnl_set(
                                "tri_box3",
                                [(tri_pool[0], tri_pool[1]), (tri_pool[0], tri_pool[2]), (tri_pool[1], tri_pool[2])],
                            )

                        # 패턴 D: 순수 TASF 상위 3두 삼각박스 (3조합)
                        active_bt = [ru for ru in runners_scored if not ru.get("scratched")]
                        tasf_top3 = [int(x["gate"]) for x in sorted(active_bt, key=lambda x: x["tasf"], reverse=True)[:3]]
                        if len(tasf_top3) == 3:
                            _eval_qnl_set(
                                "tasf_box3",
                                [(tasf_top3[0], tasf_top3[1]), (tasf_top3[0], tasf_top3[2]), (tasf_top3[1], tasf_top3[2])],
                            )

                        # 사전 Harville 공정복승배당 구간별 검증 (누수 0%) + 적중 배당대 분포
                        for cd in (st.get("comboDetails") or []):
                            pts = [int(z) for z in str(cd.get("combo") or "").split("-") if z.isdigit()]
                            if len(pts) != 2:
                                continue
                            fq_odds = float(cd.get("fairQnlOdds") or 10.0)
                            fb_key = "low_lt8" if fq_odds < 8.0 else ("mid_8_20" if fq_odds < 20.0 else "high_20p")
                            qd["fair_bin"][fb_key]["bets"] += 1
                            if pts[0] in top2_set and pts[1] in top2_set:
                                d_val = _extract_quinella_dividend(race_div_obj, pts[0], pts[1])
                                qd["fair_bin"][fb_key]["hits"] += 1
                                if d_val > 0:
                                    qd["fair_bin"][fb_key]["ret"] += d_val
                                    hb_key = "lt6" if d_val < 6.0 else ("6_15" if d_val < 15.0 else ("15_30" if d_val < 30.0 else "30p"))
                                    qd["hit_bin"][hb_key]["hits"] += 1
                                    qd["hit_bin"][hb_key]["ret"] += d_val
                                    if d_val >= fq_odds * 1.2:
                                        qd["ev12_hits"] += 1
                                        qd["ev12_ret"] += d_val
                    else:
                        pass_races += 1

                    # 역할별 집계
                    for ru in runners_scored:
                        g = int(ru["gate"])
                        tier = ru.get("tier") or "normal"
                        rs = role_stats.get(tier, role_stats["normal"])
                        rs["total"] += 1
                        if g == win_gate:
                            rs["win"] += 1
                            rs["win_ret"] += win_odds_map.get(g, 0.0)
                        if g in top2_set:
                            rs["top2"] += 1
                        if g in top3_gates:
                            rs["top3"] += 1

                    # 진짜축(1순위) GO vs PASS
                    if core_gates:
                        cg = int(core_gates[0])
                        bucket = go_core if mode == "GO" else pass_core
                        bucket["total"] += 1
                        if cg == win_gate:
                            bucket["win"] += 1
                            bucket["win_ret"] += win_odds_map.get(cg, 0.0)
                            ms["core_win"] += 1
                            ms["core_ret"] += win_odds_map.get(cg, 0.0)
                        if cg in top2_set:
                            bucket["top2"] += 1
                        if cg in top3_gates:
                            bucket["top3"] += 1
                            ms["core_top3"] += 1

                    # [5] 하루 1~2경주 초고배당 이변 경보(UPSET) 검증용 데이터 적재
                    active_r = [ru for ru in runners_scored if not ru.get("scratched")]
                    debut_ratio = sum(1 for ru in active_r if not ru.get("recent5")) / max(len(active_r), 1)
                    if len(active_r) >= 6 and debut_ratio < 0.55:
                        tasf_sorted = sorted(active_r, key=lambda x: x["tasf"], reverse=True)
                        tasf_gap = (tasf_sorted[0]["tasf"] - tasf_sorted[2]["tasf"]) if len(tasf_sorted) >= 3 else 9.9
                        top_fair = max((x["fairWinPct"] for x in active_r), default=0.0)
                        fade_cnt = len(st.get("fadeGates") or [])
                        vol_cnt = rec.get("volatility", {}).get("activeCount", 0)
                        front_cnt = sum(1 for x in active_r if x.get("style") == "선행")
                        wts = [x.get("weight", 54.0) for x in active_r]
                        wt_spread = (max(wts) - min(wts)) if wts else 0.0

                        chaos = 0.0
                        if tasf_gap <= 2.0:
                            chaos += 4.0
                        elif tasf_gap <= 3.0:
                            chaos += 3.0
                        if top_fair < 15.0:
                            chaos += 4.5
                        elif top_fair < 18.0:
                            chaos += 3.0
                        if fade_cnt >= 2:
                            chaos += 3.0
                        elif fade_cnt == 1:
                            chaos += 1.5
                        if vol_cnt >= 4:
                            chaos += 4.0
                        elif vol_cnt >= 3:
                            chaos += 2.5
                        if front_cnt >= 3:
                            chaos += 2.0
                        if wt_spread >= 4.0:
                            chaos += 1.5
                        if mode == "PASS":
                            chaos += 1.0

                        # 대중 인기 근사 상위 2두(레이팅+tasf) 및 fade 제외 후 초고배당 저격마 점수 산출
                        pop_top2 = {x["gate"] for x in sorted(active_r, key=lambda z: (z["rating"], z["tasf"]), reverse=True)[:2]}
                        tasf_top5 = {x["gate"] for x in tasf_sorted[:5]}
                        fade_set = set(st.get("fadeGates") or [])
                        sniper_scored = []
                        for ru in active_r:
                            if ru["gate"] in pop_top2 or ru["gate"] in fade_set:
                                continue
                            sc = ru["fairWinPct"] * 0.4
                            if ru["gate"] in tasf_top5:
                                sc += 4.0
                            if (dist >= 1700 and ru["weight"] <= 54.0) or (dist < 1700 and ru["weight"] <= 53.0):
                                sc += 2.8
                            if ru["gate"] <= 4:
                                sc += 1.5
                            if ru["pai"] >= 2.0:
                                sc += 2.5
                            if ru["gpb"] >= 1.0:
                                sc += 1.5
                            if ru["wis"] >= 8:
                                sc += 2.0
                            if ru.get("jockeyUpgrade", 0.0) >= 3.0:
                                sc += 2.0
                            if ru.get("risk", {}).get("level") == "warning":
                                sc -= 2.5
                            sniper_scored.append((sc, int(ru["gate"])))
                        sniper_scored.sort(key=lambda z: (z[0], -z[1]), reverse=True)
                        sniper_gates = [g for _, g in sniper_scored[:3]]

                        upset_day_records.setdefault(rc_date, []).append({
                            "rc_date": rc_date,
                            "meet": meet,
                            "rc_no": rc_no,
                            "mode": mode,
                            "chaos": chaos,
                            "win_gate": win_gate,
                            "win_odds": win_odds_map.get(win_gate, 0.0),
                            "top2_set": top2_set,
                            "top3_gates": set(top3_gates),
                            "core_gate": int(core_gates[0]) if core_gates else None,
                            "sniper_gates": sniper_gates,
                            "div_entry": div_map.get(rc_no, {}),
                        })

                    # [8] 보정스피드(TASF) 1~4위 순위별 입상률 & 4위-5위 단층 격차 집계 (실전 기록 4두+ 경주 대상)
                    real_spd_cnt = sum(1 for x in runners_scored if x.get("tasfSource") == "race")
                    if len(runners_scored) >= 5 and real_spd_cnt >= 4:
                        t_sorted = sorted(runners_scored, key=lambda x: (float(x.get("tasf") or 0.0), float(x.get("fairWinPct") or 0.0)), reverse=True)
                        top4_actual = {g for _, g, _, _ in valid_res[:4]}
                        top4_tasf_gates = [int(x["gate"]) for x in t_sorted[:4]]
                        top4_tasf_set = set(top4_tasf_gates)
                        gap45 = float(t_sorted[3].get("tasf") or 0.0) - float(t_sorted[4].get("tasf") or 0.0)
                        gb_key = "ge5" if gap45 >= 5.0 else ("3_5" if gap45 >= 3.0 else "lt3")
                        qnl_hit_box4 = (len(top2_set) == 2 and top2_set.issubset(top4_tasf_set))
                        trio_hit_box4 = (len(top3_gates) == 3 and set(top3_gates).issubset(top4_tasf_set))
                        top3_in_box4_cnt = sum(1 for g in top3_gates if g in top4_tasf_set)
                        t2_list = sorted(top2_set)
                        q_div_val = float(_extract_quinella_dividend(div_map.get(rc_no, {}), t2_list[0], t2_list[1]) or 0.0) if len(t2_list) == 2 else 0.0
                        for m_key in (0, meet):
                            ts = tasf_rank_stats[m_key]
                            ts["races"] += 1
                            for rk_idx, g_rk in enumerate(top4_tasf_gates, start=1):
                                rd = ts["ranks"][rk_idx]
                                if g_rk == win_gate:
                                    rd["win"] += 1
                                    rd["win_ret"] += win_odds_map.get(g_rk, 0.0)
                                if g_rk in top2_set:
                                    rd["top2"] += 1
                                if g_rk in top3_gates:
                                    rd["top3"] += 1
                                if g_rk in top4_actual:
                                    rd["top4"] += 1
                            if qnl_hit_box4:
                                ts["box4_qnl_hits"] += 1
                                ts["box4_qnl_ret"] += q_div_val
                            if trio_hit_box4:
                                ts["box4_trio_hits"] += 1
                            if top3_in_box4_cnt >= 2:
                                ts["box4_top3_ge2"] += 1
                            gb = ts["gap_bins"][gb_key]
                            gb["races"] += 1
                            if qnl_hit_box4:
                                gb["qnl_hits"] += 1
                                gb["qnl_ret"] += q_div_val
                            if trio_hit_box4:
                                gb["trio_hits"] += 1

                    # 단독 지표 예측력 집계
                    for fname, rev in feats:
                        s_list = sorted(
                            runners_scored,
                            key=lambda x: float(x.get(fname) if x.get(fname) is not None else (999 if not rev else -999)),
                            reverse=rev,
                        )
                        t1 = int(s_list[0]["gate"])
                        if t1 == win_gate:
                            feat_perf[fname]["win"] += 1
                            feat_perf[fname]["ret"] += win_odds_map.get(t1, 0.0)
                        if t1 in top2_set:
                            feat_perf[fname]["top2"] += 1
                        if t1 in top3_gates:
                            feat_perf[fname]["top3"] += 1
                        if fname == "tasf":
                            s_key = "winter" if rc_date[4:6] in ("12", "01", "02") else "non_winter"
                            season_stats[s_key]["races"] += 1
                            if mode == "GO":
                                season_stats[s_key]["go"] += 1
                            if core_gates and int(core_gates[0]) == win_gate:
                                season_stats[s_key]["core_win"] += 1
                                season_stats[s_key]["core_ret"] += win_odds_map.get(win_gate, 0.0)
                            if t1 == win_gate:
                                season_stats[s_key]["tasf1_win"] += 1
                                season_stats[s_key]["tasf1_ret"] += win_odds_map.get(t1, 0.0)
                        for x in s_list[:3]:
                            if int(x["gate"]) in top3_gates:
                                feat_perf[fname]["top3_pool"] += 1

                # 2) 평가가 끝난 뒤 해당 경주 기록을 in_mem_history에 누적 (다음 주 경주부터 사용)
                rc_win_time = parse_race_time(valid_res[0][3].get("rcTime")) if valid_res else None
                if meet == 1 and valid_res:
                    top3_vars = []
                    for o_i, _, _, r_i in valid_res[:3]:
                        rt_i = parse_race_time(r_i.get("rcTime"))
                        d_i = safe_int(r_i.get("rcDist"), 0)
                        m_i = parse_moisture_from_track(str(r_i.get("track") or ""))
                        if rt_i and rt_i > 10.0 and d_i > 0:
                            par_i = get_par_time(1, d_i)
                            ds_i = d_i / 1200.0
                            adj_i = rt_i + ((m_i - 7) * 0.075 * ds_i if m_i is not None else 0.0)
                            top3_vars.append((adj_i - par_i) / max(ds_i, 0.5))
                    if top3_vars:
                        seoul_day_vars.append(sum(top3_vars) / len(top3_vars))
                for ord_num, _, _, row in valid_res:
                    hr_no = str(row.get("hrNo") or "").strip()
                    dist = safe_int(row.get("rcDist"), 0)
                    rc_time = parse_race_time(row.get("rcTime"))
                    wg_budam = safe_float(row.get("wgBudam"))
                    wg_hr, _ = parse_horse_weight_with_diff(row.get("wgHr"))
                    track_str = str(row.get("track") or "")
                    moist = parse_moisture_from_track(track_str)
                    spd = calc_speed_rating(rc_time, dist, meet, moisture=moist, wg_budam=wg_budam)
                    day_new_runs.append((hr_no, {
                        "rc_date": rc_date,
                        "meet": meet,
                        "rc_no": rc_no,
                        "dist": dist,
                        "ord": ord_num,
                        "rc_time": rc_time,
                        "s1f": extract_first_float(row, ["s1f", "seS1fAccTime", "buS1fTime", "buS1fAccTime", "jeS1fTime", "jeS1fAccTime", "jjS1fAccTime", "sjS1fAccTime", "s1fAccTime", "rcTimeS1f"]),
                        "g3f": extract_first_float(row, ["g3f", "seG3fAccTime", "buG3fTime", "buG3fAccTime", "jeG3fTime", "jeG3fAccTime", "jjG3fAccTime", "sjG3fAccTime", "g3fAccTime", "rcTimeG3f"]),
                        "g1f": extract_first_float(row, ["g1f", "seG1fAccTime", "buG1fTime", "buG1fAccTime", "jeG1fTime", "jeG1fAccTime", "jjG1fAccTime", "sjG1fAccTime", "g1fAccTime", "rcTimeG1f"]),
                        "wg_budam": wg_budam,
                        "wg_hr": wg_hr,
                        "track_cond": track_str,
                        "jockey": str(row.get("jkName") or ""),
                        "trainer": str(row.get("trName") or ""),
                        "speed_rating": spd,
                        "win_time": rc_win_time,
                    }))

            seoul_daily_var = None
            if meet == 1 and len(seoul_day_vars) >= 4:
                sv_sorted = sorted(seoul_day_vars)
                med_v = sv_sorted[len(sv_sorted) // 2]
                seoul_daily_var = round(max(-1.8, min(1.8, med_v)), 2)
            for hr_no, run_obj in day_new_runs:
                if meet == 1 and seoul_daily_var is not None:
                    run_obj["daily_var_sec"] = seoul_daily_var
                lst = in_mem_history.setdefault(hr_no, [])
                lst.insert(0, run_obj)
                if len(lst) > 8:
                    del lst[8:]

        tag = "EVAL" if is_eval_day else "WARM"
        if day_eval_cnt > 0 or not is_eval_day:
            print(f"  [{tag} {d_idx:2}/{len(dates)}] {rc_date} 처리 완료 (평가 {day_eval_cnt}R, 누적마필 {len(in_mem_history)}두)")

    if eval_races == 0:
        print("[BACKTEST] 평가 가능한 경주가 없습니다.")
        return

    print("")
    print("======================================================================")
    print(f"[BACKTEST v3.5-UPSET 최종 리포트] 총 {eval_races}경주 (GO {go_races}R / PASS {pass_races}R)")
    print("======================================================================")
    print("[1] 3계층 역할별 성적")
    print(f"  {'역할':8} | {'두수':5} | {'1착률':8} | {'2착내':8} | {'3착내':8} | {'단승회수율'}")
    for rk in ("core", "value", "joker", "fade", "normal"):
        s = role_stats[rk]
        t = s["total"] or 1
        print(f"  {rk:8} | {s['total']:5} | {s['win']/t*100:6.1f}%  | {s['top2']/t*100:6.1f}%  | {s['top3']/t*100:6.1f}%  | {s['win_ret']/t*100:6.1f}%")

    print("")
    print("[2] GO vs PASS 진짜축(1순위) 및 GO 압축조합 복승 실전 회수율")
    for lbl, b in (("GO 진짜축", go_core), ("PASS 진짜축", pass_core)):
        t = b["total"] or 1
        print(f"  {lbl:10}: {b['total']:3}R | 1착 {b['win']:3} ({b['win']/t*100:4.1f}%) | 2착내 {b['top2']:3} ({b['top2']/t*100:4.1f}%) | 3착내 {b['top3']:3} ({b['top3']/t*100:4.1f}%) | 단승회수율 {b['win_ret']/t*100:5.1f}%")
    if go_combo["bets"] > 0:
        q_roi = (go_combo["q_ret"] / go_combo["bets"]) * 100.0
        print(f"  GO 압축복승: {go_combo['races']:3}R 총 {go_combo['bets']:4}조합 | 적중 {go_combo['hits']:3}회 (경주적중률 {go_combo['hits']/max(go_combo['races'],1)*100:4.1f}%) | 확정배당기준 복승회수율 {q_roi:5.1f}% (배당매칭 {go_combo['q_div_hits']}/{go_combo['hits']})")

    print("")
    print("[3] 경마장별 성적 (서울 / 제주 / 부경)")
    for m, mname in ((1, "서울"), (3, "부경"), (2, "제주")):
        ms = meet_stats[m]
        if ms["races"] == 0:
            continue
        r_cnt = ms["races"]
        q_b = ms["q_bets"] or 1
        print(f"  {mname}: {r_cnt:3}R (GO {ms['go']:3}R) | 축1착 {ms['core_win']/r_cnt*100:4.1f}% | 축3착내 {ms['core_top3']/r_cnt*100:4.1f}% | 축단승ROI {ms['core_ret']/r_cnt*100:5.1f}% | 복승적중 {ms['q_hits']:2}회 (ROI {ms['q_ret']/q_b*100:5.1f}%)")

    print("")
    print("[4] 개별 지표 단독 1위 예측력 비교 (전체 평가 경주)")
    print(f"  {'지표':17} | {'1위 우승률':10} | {'1위 2착내':10} | {'1위 3착내':10} | {'상위3두 3착내':12} | {'1위 단승ROI'}")
    for fname, _ in feats:
        fp = feat_perf[fname]
        print(f"  {fname:17} | {fp['win']/eval_races*100:8.1f}%  | {fp['top2']/eval_races*100:8.1f}%  | {fp['top3']/eval_races*100:8.1f}%  | {fp['top3_pool']/(eval_races*3)*100:10.1f}%  | {fp['ret']/eval_races*100:7.1f}%")

    print("")
    print("[5] 하루 1~2경주 초고배당 이변 경보(UPSET) & 저격마 검증 (전 경마장 / 서울·제주)")
    upset_all = []
    normal_all = []
    for d_key, recs in sorted(upset_day_records.items()):
        recs_sorted = sorted(recs, key=lambda x: x["chaos"], reverse=True)
        picked = [r for r in recs_sorted if r["chaos"] >= 7.0][:2]
        picked_keys = {(r["meet"], r["rc_no"]) for r in picked}
        for r in recs:
            if (r["meet"], r["rc_no"]) in picked_keys:
                upset_all.append(r)
            else:
                normal_all.append(r)

    def _summarize_upset(label: str, subset: List[Dict[str, Any]], baseline: List[Dict[str, Any]]) -> None:
        if not subset:
            print(f"  {label}: 대상 경주 없음")
            return
        n = len(subset)
        u10 = sum(1 for r in subset if r["win_odds"] >= 10.0)
        u20 = sum(1 for r in subset if r["win_odds"] >= 20.0)
        avg_w = sum(r["win_odds"] for r in subset) / n
        bn = len(baseline) or 1
        b10 = sum(1 for r in baseline if r["win_odds"] >= 10.0)
        b20 = sum(1 for r in baseline if r["win_odds"] >= 20.0)
        b_avg = sum(r["win_odds"] for r in baseline) / bn
        print(f"  [{label}] 이변경보 {n}R (평균우승배당 {avg_w:.1f}배 | 10배+ {u10/n*100:.1f}% | 20배+ {u20/n*100:.1f}%) vs 일반 {len(baseline)}R (평균 {b_avg:.1f}배 | 10배+ {b10/bn*100:.1f}% | 20배+ {b20/bn*100:.1f}%)")

        for k in (1, 2, 3):
            bets = 0
            wins = 0
            w10 = 0
            w20 = 0
            top3_h = 0
            ret = 0.0
            for r in subset:
                picks = r["sniper_gates"][:k]
                bets += len(picks)
                for g in picks:
                    if g == r["win_gate"]:
                        wins += 1
                        ret += r["win_odds"]
                        if r["win_odds"] >= 10.0:
                            w10 += 1
                        if r["win_odds"] >= 20.0:
                            w20 += 1
                    if g in r["top3_gates"]:
                        top3_h += 1
            roi = (ret / max(bets, 1)) * 100.0
            print(f"    - 저격마 Top{k} 단승 ({bets}구멍): 1착 {wins}회(10배+ {w10} / 20배+ {w20}) | 3착내 {top3_h}/{bets}({top3_h/max(bets,1)*100:.1f}%) | 단승ROI {roi:5.1f}%")

        # 저격마 3두 박스 복승(3조합) & 축1-저격3 복승(3조합)
        box_bets, box_hits, box_ret = 0, 0, 0.0
        mix_bets, mix_hits, mix_ret = 0, 0, 0.0
        for r in subset:
            sg = r["sniper_gates"][:3]
            if len(sg) >= 2:
                pairs = [(sg[i], sg[j]) for i in range(len(sg)) for j in range(i + 1, len(sg))]
                box_bets += len(pairs)
                for a, b in pairs:
                    if a in r["top2_set"] and b in r["top2_set"]:
                        box_hits += 1
                        box_ret += _extract_quinella_dividend(r["div_entry"], a, b)
                        break
            if r["core_gate"] is not None:
                cg = r["core_gate"]
                m_pairs = [(cg, g) for g in sg if g != cg]
                mix_bets += len(m_pairs)
                for a, b in m_pairs:
                    if a in r["top2_set"] and b in r["top2_set"]:
                        mix_hits += 1
                        mix_ret += _extract_quinella_dividend(r["div_entry"], a, b)
                        break
        print(f"    - 저격3두 박스복승 ({box_bets}조합): 적중 {box_hits}회 | 복승ROI {box_ret/max(box_bets,1)*100:5.1f}%")
        print(f"    - 축1-저격3 복승  ({mix_bets}조합): 적중 {mix_hits}회 | 복승ROI {mix_ret/max(mix_bets,1)*100:5.1f}%")

    _summarize_upset("전 경마장", upset_all, normal_all)
    _summarize_upset("서울·제주만", [r for r in upset_all if r["meet"] in (1, 2)], [r for r in normal_all if r["meet"] in (1, 2)])

    print("")
    print("[6] 동절기(12~2월) vs 비동절기(3~11월) 구간 분리 검증")
    for sk, slabel in (("winter", "동절기(12~2월)"), ("non_winter", "비동절기(3~11월)")):
        ss = season_stats[sk]
        rn = ss["races"]
        if rn <= 0:
            print(f"  {slabel}: 평가 경주 없음")
        else:
            print(f"  {slabel}: {rn:4d}R (GO {ss['go']:3d}R) | 축1착 {ss['core_win']/rn*100:5.1f}% (단승ROI {ss['core_ret']/rn*100:5.1f}%) | tasf1위 1착 {ss['tasf1_win']/rn*100:5.1f}% (단승ROI {ss['tasf1_ret']/rn*100:5.1f}%)")

    print("")
    print("[7] 복승(QNL) 심층 검증 리포트 (경마장별 패턴 비교 · 사전 Harville 배당구간 · 적중 배당대)")
    pat_labels = [
        ("cur_rec", "현재추천(3~4조합)"),
        ("core_val2", "축1-가치2(2조합)"),
        ("tri_box3", "상위3두 삼각박스(3조합)"),
        ("tasf_box3", "TASF상위3두 박스(3조합)"),
    ]
    fair_labels = [
        ("low_lt8", "공정<8배(저배당)"),
        ("mid_8_20", "공정8~20배(중배당)"),
        ("high_20p", "공정20배+(고배당)"),
    ]
    for m, mname in ((1, "서울"), (3, "부경"), (2, "제주")):
        qd = qnl_detail[m]
        if qd["pat"]["cur_rec"]["races"] == 0:
            continue
        print(f"  [{mname} GO 복승 패턴 비교]")
        for pk, plbl in pat_labels:
            ps = qd["pat"][pk]
            b_cnt = ps["bets"] or 1
            r_cnt = ps["races"] or 1
            print(f"    - {plbl:20}: {ps['races']:3}R {ps['bets']:4}조합 | 적중 {ps['hits']:2}회 ({ps['hits']/r_cnt*100:4.1f}%) | ROI {ps['ret']/b_cnt*100:6.1f}%")
        f_parts = []
        for fk, flbl in fair_labels:
            fb = qd["fair_bin"][fk]
            if fb["bets"] > 0:
                f_parts.append(f"{flbl} {fb['hits']}/{fb['bets']}조합(ROI {fb['ret']/fb['bets']*100:.1f}%)")
        print(f"    * 사전 Harville 공정배당 구간(누수0%): {' | '.join(f_parts)}")
        hb = qd["hit_bin"]
        hb_str = " | ".join(
            f"{lbl} {hb[k]['hits']}회(합 {hb[k]['ret']:.1f}배)"
            for k, lbl in (("lt6", "<6배"), ("6_15", "6~15배"), ("15_30", "15~30배"), ("30p", "30배+"))
        )
        tot_hits = sum(hb[k]["hits"] for k in qnl_hit_bins) or 1
        print(f"    * 실제 적중 배당대 분포: {hb_str} | +EV1.2배+ 적중 {qd['ev12_hits']}/{tot_hits}회(합 {qd['ev12_ret']:.1f}배)")

    print("")
    print("[8] 보정스피드(TASF) 1~4위 순위별 입상률(1/2/3/4착) & 4위-5위 단층 격차 시뮬레이션 (실전기록 4두+ 경주)")
    for m_key, m_lbl in ((0, "전체"), (1, "서울"), (3, "부경"), (2, "제주")):
        ts = tasf_rank_stats[m_key]
        rn = ts["races"]
        if rn <= 0:
            continue
        print(f"  [{m_lbl} · {rn}R]")
        for rk in (1, 2, 3, 4):
            rd = ts["ranks"][rk]
            print(
                f"    - TASF {rk}위: 1착 {rd['win']/rn*100:5.1f}% (단승ROI {rd['win_ret']/rn*100:5.1f}%) | "
                f"2착내(복승권) {rd['top2']/rn*100:5.1f}% | 3착내(연승권) {rd['top3']/rn*100:5.1f}% | 4착내 {rd['top4']/rn*100:5.1f}%"
            )
        box4_roi = (ts["box4_qnl_ret"] / (rn * 6) * 100.0) if rn else 0.0
        print(
            f"    * 상위4두 복승박스(6조합): 적중 {ts['box4_qnl_hits']}/{rn}R ({ts['box4_qnl_hits']/rn*100:4.1f}%, ROI {box4_roi:5.1f}%) | "
            f"1~3착 전원포함 {ts['box4_trio_hits']/rn*100:4.1f}% | 3착내 2두+ {ts['box4_top3_ge2']/rn*100:4.1f}%"
        )
        g_parts = []
        for gk, glbl in (("lt3", "격차<3점"), ("3_5", "격차3~5점"), ("ge5", "격차5점+")):
            gb = ts["gap_bins"][gk]
            if gb["races"] > 0:
                groi = gb["qnl_ret"] / (gb["races"] * 6) * 100.0
                g_parts.append(f"{glbl}({gb['races']}R): 복승박스 {gb['qnl_hits']/gb['races']*100:.1f}%(ROI {groi:.1f}%)/삼복독식 {gb['trio_hits']/gb['races']*100:.1f}%")
        print(f"    * 4위-5위 단층 격차별: {' | '.join(g_parts)}")
    print("")
    print("[9] 서울 전용 v4.8-SEOUL-TEST 심층 분해 (일별주로편차 + 상대속도30% + 동거리/200m+ + 직선500m 3F)")
    print("  * 등급별 서울 GO 복승 성적 (현재 추천 조합 vs 축1-가치2 2조합):")
    for gk in ("6등급", "5등급", "4등급", "3~1등급", "기타"):
        bg = seoul_v48_diag["by_grade"][gk]
        if bg["go"] <= 0:
            continue
        c_roi = bg["cur_ret"] / max(bg["cur_bets"], 1) * 100.0
        v_roi = bg["cv2_ret"] / max(bg["cv2_bets"], 1) * 100.0
        print(f"    - {gk:6s}: GO {bg['go']:3d}R | 추천 {bg['cur_hits']:2d}/{bg['cur_bets']:3d}조합(ROI {c_roi:5.1f}%) | 축1-가치2 {bg['cv2_hits']:2d}/{bg['cv2_bets']:3d}조합(ROI {v_roi:5.1f}%)")
    ex_c = seoul_v48_diag["ex6_cur"]
    ex_v = seoul_v48_diag["ex6_cv2"]
    print(f"  * [국6등급 제외 합계] 추천: {ex_c['go']}R {ex_c['bets']}조합 적중 {ex_c['hits']}회 (ROI {ex_c['ret']/max(ex_c['bets'],1)*100:.1f}%) | 축1-가치2: {ex_v['go']}R {ex_v['bets']}조합 적중 {ex_v['hits']}회 (ROI {ex_v['ret']/max(ex_v['bets'],1)*100:.1f}%)")
    for fk, flbl in (("fade_yes", "거품인기(Fade) 포착"), ("fade_no", "일반 GO 경주")):
        bf = seoul_v48_diag["by_fade"][fk]
        if bf["go"] > 0:
            print(f"  * [{flbl}] {bf['go']}R | 추천 {bf['cur_hits']}/{bf['cur_bets']}조합(ROI {bf['cur_ret']/max(bf['cur_bets'],1)*100:.1f}%) | 축1-가치2 {bf['cv2_hits']}/{bf['cv2_bets']}조합(ROI {bf['cv2_ret']/max(bf['cv2_bets'],1)*100:.1f}%)")
    print("======================================================================")



def compute_upset_metrics(
    runners_scored: List[Dict[str, Any]],
    dist: int,
    volatility: Dict[str, Any],
    strategy: Dict[str, Any],
) -> Tuple[float, List[int], Dict[str, str]]:
    """v3.4 초고배당 이변 경보(UPSET) 난이도 점수 및 저격마 Top 3 추출."""
    active_r = [ru for ru in runners_scored if not ru.get("scratched")]
    debut_ratio = sum(1 for ru in active_r if not ru.get("recent5")) / max(len(active_r), 1)
    if len(active_r) < 6 or debut_ratio >= 0.55:
        return 0.0, [], {}

    tasf_sorted = sorted(active_r, key=lambda x: x["tasf"], reverse=True)
    tasf_gap = (tasf_sorted[0]["tasf"] - tasf_sorted[2]["tasf"]) if len(tasf_sorted) >= 3 else 9.9
    top_fair = max((x["fairWinPct"] for x in active_r), default=0.0)
    fade_cnt = len(strategy.get("fadeGates") or [])
    vol_cnt = volatility.get("activeCount", 0)
    front_cnt = sum(1 for x in active_r if x.get("style") == "선행")
    wts = [x.get("weight", 54.0) for x in active_r]
    wt_spread = (max(wts) - min(wts)) if wts else 0.0
    mode = strategy.get("mode", "PASS")

    chaos = 0.0
    if tasf_gap <= 2.0:
        chaos += 4.0
    elif tasf_gap <= 3.0:
        chaos += 3.0
    if top_fair < 15.0:
        chaos += 4.5
    elif top_fair < 18.0:
        chaos += 3.0
    if fade_cnt >= 2:
        chaos += 3.0
    elif fade_cnt == 1:
        chaos += 1.5
    if vol_cnt >= 4:
        chaos += 4.0
    elif vol_cnt >= 3:
        chaos += 2.5
    if front_cnt >= 3:
        chaos += 2.0
    if wt_spread >= 4.0:
        chaos += 1.5
    if mode == "PASS":
        chaos += 1.0

    pop_top2 = {x["gate"] for x in sorted(active_r, key=lambda z: (z["rating"], z["tasf"]), reverse=True)[:2]}
    tasf_top5 = {x["gate"] for x in tasf_sorted[:5]}
    fade_set = set(strategy.get("fadeGates") or [])
    sniper_scored = []
    sniper_reasons: Dict[str, str] = {}
    for ru in active_r:
        if ru["gate"] in pop_top2 or ru["gate"] in fade_set:
            continue
        sc = ru["fairWinPct"] * 0.4
        rsn = []
        if ru["gate"] in tasf_top5:
            sc += 4.0
            rsn.append("스피드 상위권")
        if (dist >= 1700 and ru["weight"] <= 54.0) or (dist < 1700 and ru["weight"] <= 53.0):
            sc += 2.8
            rsn.append(f"경량 {ru['weight']:.1f}kg")
        if ru["gate"] <= 4:
            sc += 1.5
            rsn.append("안쪽 게이트")
        if ru["pai"] >= 2.0:
            sc += 2.5
            rsn.append(f"전개이득({ru['pai']:+.1f})")
        if ru["gpb"] >= 1.0:
            sc += 1.5
        if ru["wis"] >= 8:
            sc += 2.0
            rsn.append(f"조교상승({ru['wis']:+d})")
        if ru.get("jockeyUpgrade", 0.0) >= 3.0:
            sc += 2.0
            rsn.append("강기수교체")
        if ru.get("risk", {}).get("level") == "warning":
            sc -= 2.5
        sniper_scored.append((sc, int(ru["gate"]), " · ".join(rsn[:2]) or "혼전 저평가"))

    sniper_scored.sort(key=lambda z: (z[0], -z[1]), reverse=True)
    top3 = sniper_scored[:3]
    gates = [g for _, g, _ in top3]
    for _, g, txt in top3:
        sniper_reasons[str(g)] = txt
    return round(chaos, 1), gates, sniper_reasons


def apply_daily_upset_alerts(all_races: List[Dict[str, Any]]) -> None:
    """일자별 서울·제주 경주 중 이변 확률 최상위 1~2경주에 초고배당 이변 경보(upsetAlert) 태깅."""
    by_date: Dict[str, List[Dict[str, Any]]] = {}
    for item in all_races:
        if not isinstance(item.get("race_json"), dict):
            continue
        by_date.setdefault(str(item.get("rc_date") or ""), []).append(item)

    for rc_date, items in by_date.items():
        candidates = []
        for item in items:
            rj = item["race_json"]
            st = rj.get("strategy")
            if not isinstance(st, dict):
                continue
            # 초기화
            st["upsetAlert"] = {"active": False}
            for ru in rj.get("runners", []):
                ru.pop("sniperRank", None)
            # 371경주 실증 기준 서울(1)·제주(2) 우선 공략 (부경 제외)
            if safe_int(item.get("meet"), 0) not in (1, 2):
                continue
            chaos, snipers, reasons = compute_upset_metrics(
                rj.get("runners", []),
                safe_int(item.get("dist"), 1200),
                rj.get("volatility", {}),
                st,
            )
            if chaos >= 7.0 and len(snipers) >= 2:
                candidates.append((chaos, item, snipers, reasons))

        candidates.sort(key=lambda z: (z[0], -safe_int(z[1].get("rc_no"), 99)), reverse=True)
        for rank_idx, (chaos, item, snipers, reasons) in enumerate(candidates[:2], start=1):
            rj = item["race_json"]
            top2 = snipers[:2]
            rj["strategy"]["upsetAlert"] = {
                "active": True,
                "rank": rank_idx,
                "chaosScore": chaos,
                "sniperGates": top2,
                "sniperAll3": snipers[:3],
                "sniperReasons": reasons,
                "tip": "서울·제주 하루 1~2경주 한정 — 저격 1·2순위 소액 단승 추천 (GO 예산과 분리)",
            }
            for ru in rj.get("runners", []):
                g = safe_int(ru.get("gate"), -1)
                if g in top2:
                    ru["sniperRank"] = top2.index(g) + 1


# ============================================================================
# 메인 실행
# ============================================================================

def main() -> int:
    parser = argparse.ArgumentParser(description="KRA 한국 경마 퀀트 수집·동기화 스크립트 (v3.0)")
    parser.add_argument("--mode", choices=["full", "patch", "results", "backfill", "backtest"], default="patch")
    parser.add_argument("--rc-date", dest="rc_date", default=None, help="YYYYMMDD 수동 지정")
    parser.add_argument("--weeks", type=int, default=8, help="backfill 시 과거 수집 주수 (기본 8주)")
    args = parser.parse_args()

    service_key = get_clean_service_key()
    worker_url = os.environ.get("KRA_WORKER_URL", "").strip()
    admin_key = os.environ.get("KRA_ADMIN_KEY", "").strip()
    if not worker_url or not admin_key:
        raise RuntimeError("환경변수 KRA_WORKER_URL 및 KRA_ADMIN_KEY가 필요합니다.")

    if args.mode == "backtest":
        run_backtest(args.weeks, service_key, worker_url, admin_key)
        return 0

    if args.mode == "backfill":
        run_backfill(args.weeks, service_key, worker_url, admin_key)
        print("[BACKFILL] 과거 성적 적재 완료 -> 이번 주말 출마표(full) 8대 지표를 자동 재계산합니다.")
        args.mode = "full"

    target_dates = get_target_dates(args.mode, args.rc_date)
    all_races: List[Dict[str, Any]] = []
    all_horses: List[Dict[str, Any]] = []
    all_horse_runs: List[Dict[str, Any]] = []

    # 기수·조교사 성적 및 주행심사는 경마장별 1회만 캐싱해 API 호출 최소화
    people_cache: Dict[int, Tuple[Dict[str, Dict[str, float]], Dict[str, Dict[str, float]]]] = {}
    trial_cache: Dict[Tuple[int, str], Dict[str, Dict[str, Any]]] = {}

    for rc_date in target_dates:
        for meet in (1, 2, 3):
            if args.mode == "results":
                race_updates, runs, horses = collect_results(
                    rc_date, meet, service_key, worker_url, admin_key, include_dividends=True
                )
                all_races.extend(race_updates)
                all_horse_runs.extend(runs)
                all_horses.extend(horses)
                continue

            entries = fetch_kra_api(KRA_ENTRY_SHEET_URL, rc_date, meet, service_key, worker_url, admin_key)
            if not entries:
                continue

            if meet not in people_cache:
                people_cache[meet] = fetch_people_stats(meet, service_key, worker_url, admin_key)
            jockey_stats, trainer_stats = people_cache[meet]

            ym_key = (meet, rc_date[:6])
            if ym_key not in trial_cache:
                trial_cache[ym_key] = fetch_recent_trials(meet, rc_date, service_key, worker_url, admin_key)
            trial_map = trial_cache[ym_key]

            track_info = fetch_track_status(rc_date, meet, service_key, worker_url, admin_key)
            chulma_map = fetch_chulma_enrichment(rc_date, meet, service_key, worker_url, admin_key)
            jockey_chg_map = fetch_jockey_changes(rc_date, meet, service_key, worker_url, admin_key)

            grouped: Dict[int, List[Dict[str, Any]]] = {}
            hr_nos: List[str] = []
            for row in entries:
                rc_no = safe_int(row.get("rcNo"), 0)
                if rc_no <= 0:
                    continue
                grouped.setdefault(rc_no, []).append(row)
                hr_no = str(row.get("hrNo") or "").strip()
                if hr_no:
                    hr_nos.append(hr_no)

            history_map = fetch_batch_history(worker_url, admin_key, hr_nos, limit_per_horse=6)
            for rc_no, runners in sorted(grouped.items()):
                all_races.append(
                    build_race_payload(
                        rc_date=rc_date,
                        meet=meet,
                        rc_no=rc_no,
                        runners=runners,
                        history_map=history_map,
                        track_info=track_info,
                        chulma_map=chulma_map,
                        jockey_chg_map=jockey_chg_map,
                        jockey_stats=jockey_stats,
                        trainer_stats=trainer_stats,
                        trial_map=trial_map,
                    )
                )

    if args.mode in ("full", "patch") and all_races:
        apply_daily_upset_alerts(all_races)

    if not all_races and not all_horses and not all_horse_runs:
        print(f"[INFO] 동기화할 데이터가 없습니다. dates={target_dates}, mode={args.mode}")
        return 0

    result = push_sync_to_worker(worker_url, admin_key, all_races, all_horses, all_horse_runs)
    print(f"[OK] Worker sync 완료 (v3.0): {result}")
    return 0


if __name__ == "__main__":
    sys.exit(main())