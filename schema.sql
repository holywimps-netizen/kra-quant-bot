-- ============================================================================
-- KRA 한국 경마 퀀트 사이트 (kra-quant-db) D1 스키마 (v2 완성본)
-- 무료 플랜 방어 설계: 1경주 = 1행 JSON + 마필 백과(horses) + 과거기록(horse_runs)
-- 적용 방법: npx wrangler d1 execute kra-quant-db --remote --file=./schema.sql
-- ============================================================================

-- 1. 주간 경주 테이블 (출마표 + Python 사전 계산 8대 지표·6축 변수 JSON + 확정 결과)
CREATE TABLE IF NOT EXISTS weekly_races (
  race_id      TEXT PRIMARY KEY,          -- 예: '20261219_1_3' (YYYYMMDD_경마장코드_경주번호)
  rc_date      TEXT NOT NULL,             -- 경주일자 'YYYYMMDD'
  meet         INTEGER NOT NULL,          -- 1: 서울, 2: 제주, 3: 부산경남
  rc_no        INTEGER NOT NULL,          -- 경주번호 (1~15)
  dist         INTEGER NOT NULL DEFAULT 0,-- 거리(m), 예: 1700
  grade        TEXT NOT NULL DEFAULT '',  -- 등급, 예: '혼4등급'
  track_cond   TEXT NOT NULL DEFAULT '',  -- 주로상태/함수율, 예: '포화(17%)'
  status       TEXT NOT NULL DEFAULT 'UPCOMING', -- UPCOMING | LIVE | FINISHED | CANCELED
  race_json    TEXT NOT NULL,             -- Python 사전 계산 8대 지표·개별/경주 6축 변수 JSON
  result_json  TEXT,                      -- 경주 종료 후 착순·배당·적중검증 JSON (초기 NULL)
  updated_at   INTEGER NOT NULL           -- Unix timestamp (seconds)
);

CREATE INDEX IF NOT EXISTS idx_weekly_races_date_meet
  ON weekly_races (rc_date DESC, meet ASC, rc_no ASC);

-- 2. 경주마 누적 백과 마스터 테이블 (/api/horses, /api/horse/:hrNo 서빙용)
CREATE TABLE IF NOT EXISTS horses (
  hr_no        TEXT PRIMARY KEY,          -- 마필 고유번호 (KRA hrNo)
  hr_name      TEXT NOT NULL DEFAULT '',  -- 마명
  origin       TEXT NOT NULL DEFAULT '',  -- 산지 (한국/미국 등)
  sex          TEXT NOT NULL DEFAULT '',  -- 성별 (수/암/거)
  age          INTEGER,                   -- 연령
  sire         TEXT NOT NULL DEFAULT '',  -- 부마
  dam          TEXT NOT NULL DEFAULT '',  -- 모마
  trainer      TEXT NOT NULL DEFAULT '',  -- 조교사
  rating       INTEGER,                   -- 최신 레이팅
  best_tasf    REAL,                      -- 생애 최고 보정스피드
  profile_json TEXT,                      -- 거리적성·최근추이 요약 JSON
  updated_at   INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_horses_name
  ON horses (hr_name);

-- 3. 마필 누적 경주 기록 테이블 (보정스피드·전개·막판버팀·직전편성 계산 원천)
CREATE TABLE IF NOT EXISTS horse_runs (
  run_id       TEXT PRIMARY KEY,          -- 예: '20261219_1_3_0045123'
  hr_no        TEXT NOT NULL,             -- 마필 고유번호 (KRA hrNo)
  hr_name      TEXT NOT NULL DEFAULT '',  -- 마명
  rc_date      TEXT NOT NULL,             -- 경주일자 'YYYYMMDD'
  meet         INTEGER NOT NULL,          -- 1: 서울, 2: 제주, 3: 부산경남
  rc_no        INTEGER NOT NULL,          -- 경주번호
  dist         INTEGER NOT NULL DEFAULT 0,-- 경주거리(m)
  ord          INTEGER,                   -- 착순 (출전취소/중지 시 NULL 또는 99)
  rc_time      REAL,                      -- 주파기록(초)
  s1f          REAL,                      -- 초반 200m 구간기록(초)
  g3f          REAL,                      -- 종반 600m 구간기록(초)
  g1f          REAL,                      -- 종반 200m 구간기록(초)
  wg_budam     REAL,                      -- 부담중량(kg)
  wg_hr        REAL,                      -- 마체중(kg)
  track_cond   TEXT NOT NULL DEFAULT '',  -- 주로상태
  jockey       TEXT NOT NULL DEFAULT '',  -- 기수명
  trainer      TEXT NOT NULL DEFAULT '',  -- 조교사명
  speed_rating REAL,                      -- Python 사전 계산 보정스피드 지수
  updated_at   INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_horse_runs_hr_date
  ON horse_runs (hr_no, rc_date DESC);

CREATE INDEX IF NOT EXISTS idx_horse_runs_date
  ON horse_runs (rc_date DESC);
