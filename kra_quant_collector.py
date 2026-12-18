#!/usr/bin/env python3
"""
KRA 한국 경마 퀀트 수집·계산기 (kra_quant_collector.py - v2.1 버그 수정본)

[5대 버그 수정 반영]
1. D1 무료 플랜 'Worker 1회 호출당 50쿼리 제한' 방어: push_sync_to_worker에서 35건씩 HTTP 청킹 전송
2. --mode results: 금·토·일 3일치 성적 일괄 수집 + weekly_races.status='FINISHED' & result_json 동시 갱신
3. 기수 교체 실제 판정: 직전 경주 기수(past[0]['jockey'])와 현재 기수 비교(jockeyChanged)
4. 주파기록(rcTime) '1:13.4'(분:초) / '73.4'(초) 양쪽 자동 파싱 + 산지(prdCty/birthPlace) 필드 보정
5. 공공데이터포털 serviceKey 이중 인코딩 자동 방어(unquote) + 8대 지표·6축 변수 산출
"""

import argparse
import datetime as dt
import math
import os
import sys
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import unquote

import requests

# 공공데이터포털 한국마사회 Open API 엔드포인트
KRA_ENTRY_SHEET_URL = "https://apis.data.go.kr/B551015/API26_2/entrySheet_2"        # 출전표 상세정보(15058677)
KRA_RACE_RESULT_URL = "https://apis.data.go.kr/B551015/API214_1/RaceDetailResult_1"  # 경주별상세성적표(15089492)

KST = dt.timezone(dt.timedelta(hours=9))
MEET_NAMES = {1: "서울", 2: "제주", 3: "부경"}
SYNC_HTTP_CHUNK_SIZE = 35  # Cloudflare D1 무료 플랜(호출당 50쿼리 제한) 안전 청크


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
        return float(val)
    except (TypeError, ValueError):
        return default


def safe_int(val: Any, default: int = 0) -> int:
    try:
        if val is None or str(val).strip() == "":
            return default
        return int(float(val))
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


def parse_horse_weight(val: Any) -> Optional[float]:
    """마체중 '485(+2)' 또는 '485' 문자열에서 순수 마체중(float)만 추출합니다."""
    if val is None:
        return None
    s = str(val).strip()
    if not s:
        return None
    base_str = s.split("(")[0].strip()
    w = safe_float(base_str)
    return w if (w is not None and w >= 250.0) else None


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


_USE_WORKER_PROXY = False

BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Connection": "close",
}


def fetch_kra_api(
    url: str,
    rc_date: str,
    meet: int,
    service_key: str,
    worker_url: str = "",
    admin_key: str = "",
) -> List[Dict[str, Any]]:
    global _USE_WORKER_PROXY
    params = {
        "serviceKey": service_key,
        "rc_date": rc_date,
        "meet": str(meet),
        "pageNo": "1",
        "numOfRows": "300",
        "_type": "json",
    }

    resp = None
    if not _USE_WORKER_PROXY:
        last_err = None
        for attempt in range(2):
            try:
                resp = requests.get(url, params=params, headers=BROWSER_HEADERS, timeout=15)
                break
            except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as exc:
                last_err = exc
                print(f"[WARN] 직접 호출 실패 ({attempt + 1}/2) date={rc_date} meet={meet}: {exc}")
                time.sleep(1.5)
        if resp is None:
            if worker_url and admin_key:
                print("[INFO] GitHub Actions 직접 접속 차단 감지 -> Cloudflare Worker 프록시 경유로 자동 전환합니다.")
                _USE_WORKER_PROXY = True
            else:
                raise last_err

    if _USE_WORKER_PROXY:
        proxy_endpoint = f"{worker_url.rstrip('/')}/api/admin/kra-proxy"
        resp = requests.post(
            proxy_endpoint,
            headers={"X-Admin-Key": admin_key, "Content-Type": "application/json"},
            json={"url": url, "params": params},
            timeout=25,
        )

    if resp.status_code != 200:
        preview = (resp.text or "")[:300].replace("\n", " ")
        raise RuntimeError(f"KRA API HTTP {resp.status_code} (date={rc_date}, meet={meet}): {preview}")

    try:
        data = resp.json()
    except ValueError as exc:
        preview = (resp.text or "")[:300].replace("\n", " ")
        raise RuntimeError(f"KRA API JSON 파싱 실패 (date={rc_date}, meet={meet}): {preview}") from exc

    header = data.get("response", {}).get("header", {})
    result_code = str(header.get("resultCode") or "")
    if result_code and result_code not in ("00", "0"):
        raise RuntimeError(f"KRA API 오류코드 {result_code}: {header.get('resultMsg')}")

    items = data.get("response", {}).get("body", {}).get("items", {})
    if not items:
        return []
    item_list = items.get("item", [])
    if isinstance(item_list, dict):
        return [item_list]
    return item_list if isinstance(item_list, list) else []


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
    """
    Cloudflare D1 무료 플랜의 'Worker 1회 호출당 50쿼리 제한'을 절대 넘지 않도록
    races / horses / horse_runs를 각각 SYNC_HTTP_CHUNK_SIZE(35건)씩 쪼개어 순차 전송합니다.
    """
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
        # 목/금 실행 기준: 당일 + 향후 3일치(금·토·일) 일괄 수집
        return [(today + dt.timedelta(days=offset)).strftime("%Y%m%d") for offset in (0, 1, 2, 3)]
    if mode == "results":
        # 일요일 밤 실행 기준: 금(-2)·토(-1)·일(0) 3일치 성적 누락 없이 일괄 누적
        return [(today - dt.timedelta(days=offset)).strftime("%Y%m%d") for offset in (2, 1, 0)]
    return [today.strftime("%Y%m%d")]


def eval_horse_6axes(runner: Dict[str, Any]) -> Dict[str, Any]:
    """개별 마필 6축 변수 판정 (2축 중첩=주의, 3축 이상=경고)"""
    reasons: List[str] = []
    if runner["pai"] <= -4.0:
        reasons.append(f"전개·경합 손실 ({runner['pai']:+.1f})")
    if runner["fsi"] < 97.5:
        reasons.append(f"막판 방전 위험 ({runner['fsi']:.1f}%)")
    if runner["sos"] <= -2.0:
        reasons.append(f"약편성 거품 ({runner['sos']:+.1f})")
    if runner["gpb"] <= -2.5:
        reasons.append(f"게이트·주로 불리 ({runner['gpb']:+.1f}%)")
    if runner["bfiLevel"] == "warn":
        reasons.append(f"컨디션·피로 변수 ({runner['bfi']})")
    if runner["wis"] < 0 or runner.get("jockeyChanged"):
        reasons.append("조교 감소/기수 교체")

    level = "warning" if len(reasons) >= 3 else ("watch" if len(reasons) >= 2 else "none")
    return {"level": level, "count": len(reasons), "reasons": reasons}


def eval_race_6axes(runners: List[Dict[str, Any]], track_moisture: int) -> Dict[str, Any]:
    """경주 전체 6축 변수 판정 (2~3축 중첩=주의, 4축 이상=경고)"""
    front_loss = sum(1 for r in runners if r["pai"] <= -4.0)
    fatigue_cnt = sum(1 for r in runners if r["bfiLevel"] == "warn")
    jockey_chg = sum(1 for r in runners if r.get("jockeyChanged"))
    top3_tasf = sorted([r["tasf"] for r in runners], reverse=True)[:3]
    tasf_gap = round(top3_tasf[0] - top3_tasf[-1], 1) if len(top3_tasf) == 3 else 9.9

    axes = [
        {"id": "① 선행 경합·전개 붕괴", "active": front_loss >= 3, "desc": f"초반 전개 손실 마필 {front_loss}두"},
        {"id": "② 거리·등급 급변", "active": any(r.get("distChange") for r in runners), "desc": "해당 거리 첫 도전·급연장 마필 포함"},
        {"id": "③ 컨디션·피로 반동", "active": fatigue_cnt >= 2, "desc": f"피로반동·과열 주의 마필 {fatigue_cnt}두"},
        {"id": "④ 기수·장구 교체", "active": jockey_chg >= 2, "desc": f"기수 교체 마필 {jockey_chg}두"},
        {"id": "⑤ 주로·날씨 변수", "active": track_moisture >= 12, "desc": f"주로 함수율 {track_moisture}% (변동 구간)"},
        {"id": "⑥ 상위권 체급 초접전", "active": tasf_gap <= 4.0, "desc": f"1~3위 보정스피드 격차 {tasf_gap}점"},
    ]
    active_cnt = sum(1 for a in axes if a["active"])
    level = "warning" if active_cnt >= 4 else ("watch" if active_cnt >= 2 else "none")
    return {"level": level, "activeCount": active_cnt, "axes": axes}


def build_race_payload(
    rc_date: str,
    meet: int,
    rc_no: int,
    runners: List[Dict[str, Any]],
    history_map: Dict[str, List[Dict[str, Any]]],
    track_moisture: int = 6,
) -> Dict[str, Any]:
    """1경주 분량의 8대 지표 + 개별/경주 6축 변수 + 예상승률/공정배당 JSON을 조립합니다."""
    race_id = f"{rc_date}_{meet}_{rc_no}"
    first = runners[0] if runners else {}
    dist = safe_int(first.get("rcDist"), 0)
    grade = str(first.get("rank") or "")

    scored: List[Dict[str, Any]] = []
    for idx, r in enumerate(runners):
        hr_no = str(r.get("hrNo") or "").strip()
        past = history_map.get(hr_no, [])
        valid_speeds = [safe_float(x.get("speed_rating")) for x in past if safe_float(x.get("speed_rating")) is not None]
        tasf = round(sum(valid_speeds[:3]) / len(valid_speeds[:3]), 1) if valid_speeds else 75.0

        wg_budam = safe_float(r.get("wgBudam"), 54.0) or 54.0
        wg_hr = safe_float(past[0].get("wg_hr"), 480.0) if past else 480.0
        wbr = round((wg_budam / max(wg_hr, 350.0)) * 100.0, 1)
        prev_dist = safe_int(past[0].get("dist"), dist) if past else dist
        dist_change = abs(dist - prev_dist) >= 200

        # 직전 경주 기수와 현재 기수 비교로 실제 기수 교체 판정
        cur_jockey = str(r.get("jkName") or "").strip()
        prev_jockey = str(past[0].get("jockey") or "").strip() if past else ""
        jockey_changed = bool(prev_jockey and cur_jockey and prev_jockey != cur_jockey)

        gate_num = safe_int(r.get("chulNo"), idx + 1)
        s1f_vals = [safe_float(x.get("s1f")) for x in past if safe_float(x.get("s1f")) is not None and (safe_float(x.get("s1f")) or 0) > 5.0]
        g3f_vals = [safe_float(x.get("g3f")) for x in past if safe_float(x.get("g3f")) is not None and (safe_float(x.get("g3f")) or 0) > 20.0]
        avg_s1f = round(sum(s1f_vals) / len(s1f_vals), 1) if s1f_vals else 13.8
        avg_g3f = round(sum(g3f_vals) / len(g3f_vals), 1) if g3f_vals else 38.5
        style = "선행" if avg_s1f <= 13.6 else ("선입" if avg_s1f <= 14.1 else "추입")
        fsi = round((38.5 / max(avg_g3f, 33.0)) * 100.0, 1)

        # ④ 직전편성(SOS): 직전 착순 대비 스피드 괴리 + 레이팅 보정
        sos = 0.0
        if past and valid_speeds:
            last_ord = safe_int(past[0].get("ord"), 5)
            last_spd = valid_speeds[0]
            # 상위 착순인데 스피드가 낮으면 약편성 거품(-), 중하위 착순인데 스피드가 높으면 강편성(+)
            expected_spd = 96.0 - (min(last_ord, 10) - 1) * 1.8
            sos = round(max(-6.0, min(6.5, (last_spd - expected_spd) * 0.45)), 1)

        # ⑤ 게이트·주로(GPB): 거리·게이트·각질 조합 유불리
        if dist <= 1200:
            if gate_num <= 4:
                gpb = 2.4 if style == "선행" else 1.2
            elif gate_num >= 9:
                gpb = -3.2 if style == "선행" else -1.4
            else:
                gpb = 0.2
        else:
            if gate_num <= 4:
                gpb = 1.8 if style in ("선행", "선입") else 0.8
            elif gate_num >= 10:
                gpb = -2.8 if style == "선행" else -0.6
            else:
                gpb = 0.0
        if track_moisture >= 12 and style == "선행" and gate_num <= 5:
            gpb = round(gpb + 1.2, 1)

        # ⑦ 컨디션주기(BFI): 출주 간격 + 최근 스피드 추이 기반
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

        if days_since is not None:
            if days_since >= 65:
                bfi, bfi_level = "휴양복귀", "warn"
            elif days_since <= 21 and valid_speeds and valid_speeds[0] >= max(valid_speeds):
                bfi, bfi_level = "피로반동", "warn"
            elif len(valid_speeds) >= 2 and (valid_speeds[0] - valid_speeds[1]) >= 2.5 and 24 <= days_since <= 56:
                bfi, bfi_level = "상승피크", "good"
            elif len(valid_speeds) >= 2 and (valid_speeds[0] - valid_speeds[1]) >= 1.0:
                bfi, bfi_level = "상승세", "good"
            elif len(valid_speeds) >= 2 and (valid_speeds[0] - valid_speeds[1]) <= -3.0:
                bfi, bfi_level = "피로누적", "warn"
            elif days_since <= 18:
                bfi, bfi_level = "과열주의", "warn"

        # ⑧ 조교·컨디션 모멘텀(WIS): 최근 2전 스피드 상승률 + 출주 리듬 기반
        wis = 0
        if len(valid_speeds) >= 2:
            wis = int(round(max(-25, min(40, (valid_speeds[0] - valid_speeds[1]) * 4.5))))
        elif bfi_level == "warn":
            wis = -10

        runner_obj = {
            "gate": gate_num,
            "hrNo": hr_no,
            "name": str(r.get("hrName") or ""),
            "style": style,
            "rating": safe_int(r.get("rating"), 0),
            "weight": wg_budam,
            "jockey": cur_jockey,
            "prevJockey": prev_jockey,
            "jockeyChanged": jockey_changed,
            "trainer": str(r.get("trName") or ""),
            "tasf": tasf,
            "pai": 0.0,
            "fsi": fsi,
            "sos": sos,
            "gpb": gpb,
            "wbr": wbr,
            "bfi": bfi,
            "bfiLevel": bfi_level,
            "wis": wis,
            "s1f": avg_s1f,
            "g3f": avg_g3f,
            "distChange": dist_change,
            "recent5": [safe_int(x.get("ord"), 9) for x in past[:5]],
        }
        scored.append(runner_obj)

    front_count = sum(1 for x in scored if x["style"] == "선행")
    for x in scored:
        if front_count >= 4:
            x["pai"] = round(-5.5 - (0.5 if x["gate"] >= 8 else 0.0), 1) if x["style"] == "선행" else (5.5 if x["style"] == "추입" else 1.8)
        elif front_count == 3:
            x["pai"] = -4.2 if x["style"] == "선행" else (3.5 if x["style"] == "추입" else 1.0)
        elif front_count <= 1:
            x["pai"] = 5.0 if x["style"] == "선행" else (-2.5 if x["style"] == "추입" else 1.0)
        else:
            x["pai"] = 1.5 if x["style"] == "선행" else (0.5 if x["style"] == "선입" else -0.8)
        x["risk"] = eval_horse_6axes(x)

    raw_odds = [r.get("winOdds") for r in runners]
    if any((safe_float(o, 0.0) or 0.0) > 1.0 for o in raw_odds):
        probs = calc_fair_probs(raw_odds, power=1.15)
        for x, p in zip(scored, probs):
            x["fairWinPct"] = round(p * 100.0, 1)
            x["fairOdds"] = round(100.0 / max(x["fairWinPct"], 0.5), 1)
    else:
        scores = [
            0.45 * x["tasf"] + 0.8 * x["pai"] + 0.35 * (x["fsi"] - 100.0)
            + 0.7 * x["sos"] + 0.6 * x["gpb"] + 0.05 * x["wis"]
            for x in scored
        ]
        m = max(scores) if scores else 0.0
        exps = [math.exp((s - m) / 3.8) for s in scores]
        total = sum(exps) or 1.0
        for x, e in zip(scored, exps):
            pct = round((e / total) * 100.0, 1)
            x["fairWinPct"] = pct
            x["fairOdds"] = round(100.0 / max(pct, 0.5), 1)

    volatility = eval_race_6axes(scored, track_moisture)

    return {
        "race_id": race_id,
        "rc_date": rc_date,
        "meet": meet,
        "rc_no": rc_no,
        "dist": dist,
        "grade": grade,
        "track_cond": f"함수율 {track_moisture}%",
        "status": "UPCOMING",
        "race_json": {
            "race_id": race_id,
            "meetName": MEET_NAMES.get(meet, str(meet)),
            "dist": dist,
            "grade": grade,
            "volatility": volatility,
            "runners": scored,
        },
        "result_json": None,
    }


def collect_results(
    rc_date: str, meet: int, service_key: str, worker_url: str = "", admin_key: str = ""
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    경주별상세성적표(15089492)를 수집해:
    1) weekly_races용 FINISHED + result_json 부분 업데이트 목록
    2) horse_runs 누적 전적 목록
    3) horses 마필 백과 업서트 목록
    을 함께 생성합니다.
    """
    rows = fetch_kra_api(KRA_RACE_RESULT_URL, rc_date, meet, service_key, worker_url, admin_key)
    runs: List[Dict[str, Any]] = []
    horses_map: Dict[str, Dict[str, Any]] = {}
    race_groups: Dict[int, List[Dict[str, Any]]] = {}

    for row in rows:
        rc_no = safe_int(row.get("rcNo"), 0)
        hr_no = str(row.get("hrNo") or "").strip()
        if rc_no <= 0 or not hr_no:
            continue
        dist = safe_int(row.get("rcDist"), 0)
        rc_time = parse_race_time(row.get("rcTime"))
        ord_num = safe_int(row.get("ord"), 99)
        speed_rating = round(100.0 - max(0.0, ((rc_time or 80.0) - (dist / 16.2)) * 2.5), 1) if rc_time and dist else None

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
            "s1f": extract_first_float(row, ["s1f", "seS1fAccTime", "buS1fAccTime", "sjS1fAccTime", "s1fAccTime", "rcTimeS1f"]),
            "g3f": extract_first_float(row, ["g3f", "seG3fAccTime", "buG3fAccTime", "sjG3fAccTime", "g3fAccTime", "rcTimeG3f"]),
            "g1f": extract_first_float(row, ["g1f", "seG1fAccTime", "buG1fAccTime", "sjG1fAccTime", "g1fAccTime", "rcTimeG1f"]),
            "wg_budam": safe_float(row.get("wgBudam")),
            "wg_hr": parse_horse_weight(row.get("wgHr")),
            "track_cond": str(row.get("track") or ""),
            "jockey": str(row.get("jkName") or ""),
            "trainer": str(row.get("trName") or ""),
            "speed_rating": speed_rating,
        }
        runs.append(run_item)

        race_groups.setdefault(rc_no, []).append({
            "ord": ord_num,
            "gate": safe_int(row.get("chulNo"), 0),
            "hrNo": hr_no,
            "name": str(row.get("hrName") or ""),
            "jockey": str(row.get("jkName") or ""),
            "rcTime": rc_time,
            "winOdds": safe_float(row.get("winOdds")),
            "plcOdds": safe_float(row.get("plcOdds")),
            "dist": dist,
            "grade": str(row.get("rank") or ""),
            "track": str(row.get("track") or ""),
        })

        origin_val = str(row.get("prdCty") or row.get("birthPlace") or "").strip()
        horses_map[hr_no] = {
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

    # 경주 종료(FINISHED) 상태 + 착순 요약 result_json 생성 (기존 race_json은 worker가 보존)
    race_updates: List[Dict[str, Any]] = []
    for rc_no, items in sorted(race_groups.items()):
        items_sorted = sorted(items, key=lambda x: (x["ord"] if x["ord"] > 0 else 99))
        top3 = items_sorted[:3]
        first_it = items_sorted[0]
        race_updates.append({
            "race_id": f"{rc_date}_{meet}_{rc_no}",
            "rc_date": rc_date,
            "meet": meet,
            "rc_no": rc_no,
            "dist": first_it["dist"],
            "grade": first_it["grade"],
            "track_cond": first_it["track"],
            "status": "FINISHED",
            "race_json": None,
            "result_json": {
                "top3": [{"ord": x["ord"], "gate": x["gate"], "name": x["name"], "winOdds": x["winOdds"]} for x in top3],
                "finish_order": [
                    {"ord": x["ord"], "gate": x["gate"], "hrNo": x["hrNo"], "name": x["name"], "rcTime": x["rcTime"]}
                    for x in items_sorted
                ],
            },
        })

    return race_updates, runs, list(horses_map.values())



def get_backfill_dates(weeks: int = 8) -> List[str]:
    """오늘 이전 최근 N주간의 금·토·일 경주일 목록(오래된 순)을 반환합니다."""
    now = dt.datetime.now(KST).date()
    start = now - dt.timedelta(days=max(1, weeks) * 7)
    dates: List[str] = []
    cur = start
    while cur < now:
        if cur.weekday() in (4, 5, 6):  # 금(4), 토(5), 일(6)
            dates.append(cur.strftime("%Y%m%d"))
        cur += dt.timedelta(days=1)
    return dates


def run_backfill(weeks: int, service_key: str, worker_url: str, admin_key: str) -> None:
    """최근 N주 과거 성적을 일자별로 horse_runs/horses에 적재합니다 (weekly_races는 건드리지 않음)."""
    dates = get_backfill_dates(weeks)
    total_runs = 0
    total_horses = 0
    print(f"[BACKFILL] 최근 {weeks}주 ({len(dates)}일) 과거 경주 성적 적재 시작: {dates[0]} ~ {dates[-1]}")

    for idx, rc_date in enumerate(dates, start=1):
        day_runs: List[Dict[str, Any]] = []
        day_horses: Dict[str, Dict[str, Any]] = {}
        for meet in (1, 2, 3):
            try:
                _, runs, horses = collect_results(rc_date, meet, service_key, worker_url, admin_key)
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


def main() -> int:
    parser = argparse.ArgumentParser(description="KRA 한국 경마 퀀트 수집·동기화 스크립트")
    parser.add_argument("--mode", choices=["full", "patch", "results", "backfill"], default="patch")
    parser.add_argument("--rc-date", dest="rc_date", default=None, help="YYYYMMDD 수동 지정")
    parser.add_argument("--weeks", type=int, default=8, help="backfill 시 과거 수집 주수 (기본 8주)")
    args = parser.parse_args()

    service_key = get_clean_service_key()
    worker_url = os.environ.get("KRA_WORKER_URL", "").strip()
    admin_key = os.environ.get("KRA_ADMIN_KEY", "").strip()
    if not worker_url or not admin_key:
        raise RuntimeError("환경변수 KRA_WORKER_URL 및 KRA_ADMIN_KEY가 필요합니다.")

    if args.mode == "backfill":
        run_backfill(args.weeks, service_key, worker_url, admin_key)
        print("[BACKFILL] 과거 성적 적재 완료 -> 이번 주말 출마표(full) 8대 지표를 자동 재계산합니다.")
        args.mode = "full"

    target_dates = get_target_dates(args.mode, args.rc_date)
    all_races: List[Dict[str, Any]] = []
    all_horses: List[Dict[str, Any]] = []
    all_horse_runs: List[Dict[str, Any]] = []

    for rc_date in target_dates:
        for meet in (1, 2, 3):
            if args.mode == "results":
                race_updates, runs, horses = collect_results(rc_date, meet, service_key, worker_url, admin_key)
                all_races.extend(race_updates)
                all_horse_runs.extend(runs)
                all_horses.extend(horses)
                continue

            entries = fetch_kra_api(KRA_ENTRY_SHEET_URL, rc_date, meet, service_key, worker_url, admin_key)
            if not entries:
                continue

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
                all_races.append(build_race_payload(rc_date, meet, rc_no, runners, history_map))

    if not all_races and not all_horses and not all_horse_runs:
        print(f"[INFO] 동기화할 데이터가 없습니다. dates={target_dates}, mode={args.mode}")
        return 0

    result = push_sync_to_worker(worker_url, admin_key, all_races, all_horses, all_horse_runs)
    print(f"[OK] Worker sync 완료: {result}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
