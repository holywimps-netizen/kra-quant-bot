/**
 * KRA 한국 경마 퀀트 API Worker (worker.js - v2.1 버그 수정본)
 *
 * [수정·보완 반영]
 * 1. 순수 URL 기반 Edge Cache 키 + 브라우저 no-store 분리 + sync 시 능동 cache.delete
 * 2. /api/admin/sync:
 *    - weekly_races: results 모드 부분 업데이트 시 기존 race_json/dist/grade 보존 + status/result_json 갱신
 *    - horses: 빈 {}로 기존 profile_json 덮어쓰기 방지 + origin/sex/age/sire/dam 업데이트 추가
 *    - D1 무료 플랜 요청당 50쿼리 제한 방어 (수집기에서 35건씩 HTTP 청킹 전송)
 * 3. /api/admin/batch-history: 80두 IN 청킹 일괄 조회
 * 4. /api/horses & /api/horse/:hrNo: 경주마 누적 백과 API
 * 5. Cloudflare Pages 정적 프론트엔드 연동용 CORS 완비
 */

const D1_BATCH_CHUNK_SIZE = 40;
const SQL_IN_CHUNK_SIZE = 80;

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    const method = request.method.toUpperCase();
    const allowedOrigin = env.ALLOWED_ORIGIN || "*";

    if (method === "OPTIONS") {
      return new Response(null, { status: 204, headers: buildCorsHeaders(allowedOrigin) });
    }

    try {
      if (method === "GET") {
        if (url.pathname === "/api/health") {
          return jsonResponse({ ok: true, service: "kra-quant-api", ts: Date.now() }, 200, allowedOrigin);
        }
        if (url.pathname === "/api/races") {
          return handleGetRaces(url, env, ctx, allowedOrigin);
        }
        if (url.pathname.startsWith("/api/race/")) {
          const raceId = decodeURIComponent(url.pathname.slice("/api/race/".length)).trim();
          if (!raceId) return jsonResponse({ error: "race_id is required" }, 400, allowedOrigin);
          return handleGetRaceDetail(url, raceId, env, ctx, allowedOrigin);
        }
        if (url.pathname === "/api/horses") {
          return handleSearchHorses(url, env, ctx, allowedOrigin);
        }
        if (url.pathname.startsWith("/api/horse/")) {
          const hrNo = decodeURIComponent(url.pathname.slice("/api/horse/".length)).trim();
          if (!hrNo) return jsonResponse({ error: "hr_no is required" }, 400, allowedOrigin);
          return handleGetHorseDetail(url, hrNo, env, ctx, allowedOrigin);
        }
        return jsonResponse({ error: "Not Found" }, 404, allowedOrigin);
      }

      if (method === "POST") {
        const authErr = verifyAdminKey(request, env, allowedOrigin);
        if (authErr) return authErr;

        if (url.pathname === "/api/admin/sync") {
          return handleAdminSync(request, url, env, ctx, allowedOrigin);
        }
        if (url.pathname === "/api/admin/batch-history") {
          return handleAdminBatchHistory(request, env, allowedOrigin);
        }
        if (url.pathname === "/api/admin/kra-proxy") {
          return handleAdminKraProxy(request, allowedOrigin);
        }
        return jsonResponse({ error: "Not Found" }, 404, allowedOrigin);
      }

      return jsonResponse({ error: "Method Not Allowed" }, 405, allowedOrigin);
    } catch (err) {
      return jsonResponse(
        { error: "Internal Server Error", detail: String(err?.message || err) },
        500,
        allowedOrigin
      );
    }
  },
};

// ============================================================================
// 공개 API 핸들러
// ============================================================================

async function handleGetRaces(url, env, ctx, allowedOrigin) {
  const dateParam = (url.searchParams.get("date") || "").trim();
  const meetParam = (url.searchParams.get("meet") || "").trim();

  const cacheKeyUrl = new URL(url.origin + "/api/races");
  if (dateParam) cacheKeyUrl.searchParams.set("date", dateParam);
  if (meetParam) cacheKeyUrl.searchParams.set("meet", meetParam);
  const cacheKey = new Request(cacheKeyUrl.toString(), { method: "GET" });

  const cache = caches.default;
  const cached = await cache.match(cacheKey);
  if (cached) return toBrowserFreshResponse(cached, allowedOrigin, "HIT");

  const datesRes = await env.DB.prepare(
    `SELECT DISTINCT rc_date FROM weekly_races ORDER BY rc_date DESC LIMIT 12`
  ).all();
  const availableDates = (datesRes.results || []).map((r) => r.rc_date);
  const targetDate = dateParam || availableDates[0] || "";

  if (!targetDate) {
    return respondAndEdgeCache(cache, cacheKey, { rc_date: null, available_dates: [], races: [] }, env, ctx, allowedOrigin, 60);
  }

  let stmt;
  if (meetParam && ["1", "2", "3"].includes(meetParam)) {
    stmt = env.DB.prepare(
      `SELECT race_id, rc_date, meet, rc_no, dist, grade, track_cond, status, race_json, result_json, updated_at
         FROM weekly_races
        WHERE rc_date = ? AND meet = ?
        ORDER BY meet ASC, rc_no ASC`
    ).bind(targetDate, Number(meetParam));
  } else {
    stmt = env.DB.prepare(
      `SELECT race_id, rc_date, meet, rc_no, dist, grade, track_cond, status, race_json, result_json, updated_at
         FROM weekly_races
        WHERE rc_date = ?
        ORDER BY meet ASC, rc_no ASC`
    ).bind(targetDate);
  }

  const rowsRes = await stmt.all();
  const races = (rowsRes.results || []).map(formatRaceRow);

  return respondAndEdgeCache(cache, cacheKey, {
    rc_date: targetDate,
    meet: meetParam ? Number(meetParam) : null,
    available_dates: availableDates,
    count: races.length,
    races,
  }, env, ctx, allowedOrigin);
}

async function handleGetRaceDetail(url, raceId, env, ctx, allowedOrigin) {
  const cacheKey = new Request(`${url.origin}/api/race/${encodeURIComponent(raceId)}`, { method: "GET" });
  const cache = caches.default;
  const cached = await cache.match(cacheKey);
  if (cached) return toBrowserFreshResponse(cached, allowedOrigin, "HIT");

  const row = await env.DB.prepare(
    `SELECT race_id, rc_date, meet, rc_no, dist, grade, track_cond, status, race_json, result_json, updated_at
       FROM weekly_races WHERE race_id = ?`
  ).bind(raceId).first();

  if (!row) return jsonResponse({ error: "Race not found", race_id: raceId }, 404, allowedOrigin);
  return respondAndEdgeCache(cache, cacheKey, formatRaceRow(row), env, ctx, allowedOrigin);
}

async function handleSearchHorses(url, env, ctx, allowedOrigin) {
  const q = (url.searchParams.get("q") || "").trim();
  const cacheKeyUrl = new URL(url.origin + "/api/horses");
  if (q) cacheKeyUrl.searchParams.set("q", q);
  const cacheKey = new Request(cacheKeyUrl.toString(), { method: "GET" });

  const cache = caches.default;
  const cached = await cache.match(cacheKey);
  if (cached) return toBrowserFreshResponse(cached, allowedOrigin, "HIT");

  let rowsRes;
  if (q) {
    const like = `%${q}%`;
    rowsRes = await env.DB.prepare(
      `SELECT hr_no, hr_name, origin, sex, age, sire, dam, trainer, rating, best_tasf, updated_at
         FROM horses
        WHERE hr_name LIKE ? OR hr_no LIKE ? OR trainer LIKE ?
        ORDER BY COALESCE(best_tasf, 0) DESC
        LIMIT 50`
    ).bind(like, like, like).all();
  } else {
    rowsRes = await env.DB.prepare(
      `SELECT hr_no, hr_name, origin, sex, age, sire, dam, trainer, rating, best_tasf, updated_at
         FROM horses
        ORDER BY COALESCE(best_tasf, 0) DESC
        LIMIT 50`
    ).all();
  }

  return respondAndEdgeCache(cache, cacheKey, { count: (rowsRes.results || []).length, horses: rowsRes.results || [] }, env, ctx, allowedOrigin, 300);
}

async function handleGetHorseDetail(url, hrNo, env, ctx, allowedOrigin) {
  const cacheKey = new Request(`${url.origin}/api/horse/${encodeURIComponent(hrNo)}`, { method: "GET" });
  const cache = caches.default;
  const cached = await cache.match(cacheKey);
  if (cached) return toBrowserFreshResponse(cached, allowedOrigin, "HIT");

  const horse = await env.DB.prepare(`SELECT * FROM horses WHERE hr_no = ?`).bind(hrNo).first();
  const runsRes = await env.DB.prepare(
    `SELECT * FROM horse_runs WHERE hr_no = ? ORDER BY rc_date DESC, rc_no DESC LIMIT 20`
  ).bind(hrNo).all();

  if (!horse && (!runsRes.results || runsRes.results.length === 0)) {
    return jsonResponse({ error: "Horse not found", hr_no: hrNo }, 404, allowedOrigin);
  }

  const payload = {
    horse: horse ? { ...horse, profile: safeJsonParse(horse.profile_json, {}) } : { hr_no: hrNo },
    runs: runsRes.results || [],
  };
  return respondAndEdgeCache(cache, cacheKey, payload, env, ctx, allowedOrigin, 300);
}

// ============================================================================
// 관리자 API 핸들러
// ============================================================================

async function handleAdminSync(request, url, env, ctx, allowedOrigin) {
  const body = await request.json();
  const races = Array.isArray(body?.races) ? body.races : [];
  const horses = Array.isArray(body?.horses) ? body.horses : [];
  const horseRuns = Array.isArray(body?.horse_runs) ? body.horse_runs : [];
  const nowSec = Math.floor(Date.now() / 1000);

  const raceStmts = [];
  const horseStmts = [];
  const runStmts = [];
  const purgeUrls = new Set();

  if (races.length > 0) purgeUrls.add(`${url.origin}/api/races`);
  if (horses.length > 0) purgeUrls.add(`${url.origin}/api/horses`);

  for (const r of races) {
    if (!r.race_id || !r.rc_date || !r.meet || !r.rc_no) continue;

    // results 모드에서 race_json을 생략한 경우 '{}'로 넘겨 기존 race_json/dist/grade 보존
    const hasRaceJson =
      r.race_json !== undefined &&
      r.race_json !== null &&
      (typeof r.race_json === "string" ? r.race_json.trim() !== "" && r.race_json.trim() !== "{}" : Object.keys(r.race_json).length > 0);
    const raceJsonStr = hasRaceJson
      ? (typeof r.race_json === "string" ? r.race_json : JSON.stringify(r.race_json))
      : "{}";

    const resultJsonStr =
      r.result_json === undefined || r.result_json === null
        ? null
        : typeof r.result_json === "string" ? r.result_json : JSON.stringify(r.result_json);

    raceStmts.push(
      env.DB.prepare(
        `INSERT INTO weekly_races
           (race_id, rc_date, meet, rc_no, dist, grade, track_cond, status, race_json, result_json, updated_at)
         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
         ON CONFLICT(race_id) DO UPDATE SET
           dist        = CASE WHEN excluded.dist > 0 THEN excluded.dist ELSE weekly_races.dist END,
           grade       = CASE WHEN excluded.grade != '' THEN excluded.grade ELSE weekly_races.grade END,
           track_cond  = CASE WHEN excluded.track_cond != '' THEN excluded.track_cond ELSE weekly_races.track_cond END,
           status      = CASE WHEN excluded.status != '' THEN excluded.status ELSE weekly_races.status END,
           race_json   = CASE WHEN excluded.race_json != '{}' THEN excluded.race_json ELSE weekly_races.race_json END,
           result_json = COALESCE(excluded.result_json, weekly_races.result_json),
           updated_at  = excluded.updated_at`
      ).bind(
        String(r.race_id), String(r.rc_date), Number(r.meet), Number(r.rc_no),
        Number(r.dist || 0), String(r.grade || ""), String(r.track_cond || ""),
        String(r.status || "UPCOMING"), raceJsonStr, resultJsonStr, nowSec
      )
    );

    purgeUrls.add(`${url.origin}/api/race/${encodeURIComponent(String(r.race_id))}`);
    purgeUrls.add(`${url.origin}/api/races?date=${encodeURIComponent(String(r.rc_date))}`);
    purgeUrls.add(`${url.origin}/api/races?date=${encodeURIComponent(String(r.rc_date))}&meet=${Number(r.meet)}`);
  }

  for (const h of horses) {
    if (!h.hr_no) continue;
    // 빈 객체 {}일 때는 null로 넘겨 기존 profile_json을 덮어쓰지 않도록 방어
    const hasProfile =
      h.profile_json !== undefined &&
      h.profile_json !== null &&
      (typeof h.profile_json === "string"
        ? h.profile_json.trim() !== "" && h.profile_json.trim() !== "{}"
        : Object.keys(h.profile_json).length > 0);
    const profileStr = hasProfile
      ? (typeof h.profile_json === "string" ? h.profile_json : JSON.stringify(h.profile_json))
      : null;

    horseStmts.push(
      env.DB.prepare(
        `INSERT INTO horses
           (hr_no, hr_name, origin, sex, age, sire, dam, trainer, rating, best_tasf, profile_json, updated_at)
         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
         ON CONFLICT(hr_no) DO UPDATE SET
           hr_name      = CASE WHEN excluded.hr_name != '' THEN excluded.hr_name ELSE horses.hr_name END,
           origin       = CASE WHEN excluded.origin != '' THEN excluded.origin ELSE horses.origin END,
           sex          = CASE WHEN excluded.sex != '' THEN excluded.sex ELSE horses.sex END,
           age          = COALESCE(excluded.age, horses.age),
           sire         = CASE WHEN excluded.sire != '' THEN excluded.sire ELSE horses.sire END,
           dam          = CASE WHEN excluded.dam != '' THEN excluded.dam ELSE horses.dam END,
           trainer      = CASE WHEN excluded.trainer != '' THEN excluded.trainer ELSE horses.trainer END,
           rating       = COALESCE(excluded.rating, horses.rating),
           best_tasf    = MAX(COALESCE(horses.best_tasf, 0), COALESCE(excluded.best_tasf, 0)),
           profile_json = COALESCE(excluded.profile_json, horses.profile_json),
           updated_at   = excluded.updated_at`
      ).bind(
        String(h.hr_no), String(h.hr_name || ""), String(h.origin || ""), String(h.sex || ""),
        h.age ?? null, String(h.sire || ""), String(h.dam || ""), String(h.trainer || ""),
        h.rating ?? null, h.best_tasf ?? null, profileStr, nowSec
      )
    );
    purgeUrls.add(`${url.origin}/api/horse/${encodeURIComponent(String(h.hr_no))}`);
  }

  for (const hr of horseRuns) {
    if (!hr.run_id || !hr.hr_no || !hr.rc_date) continue;
    runStmts.push(
      env.DB.prepare(
        `INSERT INTO horse_runs
           (run_id, hr_no, hr_name, rc_date, meet, rc_no, dist, ord, rc_time, s1f, g3f, g1f,
            wg_budam, wg_hr, track_cond, jockey, trainer, speed_rating, updated_at)
         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
         ON CONFLICT(run_id) DO UPDATE SET
           hr_name      = excluded.hr_name,
           dist         = excluded.dist,
           ord          = excluded.ord,
           rc_time      = excluded.rc_time,
           s1f          = COALESCE(excluded.s1f, horse_runs.s1f),
           g3f          = COALESCE(excluded.g3f, horse_runs.g3f),
           g1f          = COALESCE(excluded.g1f, horse_runs.g1f),
           wg_budam     = COALESCE(excluded.wg_budam, horse_runs.wg_budam),
           wg_hr        = COALESCE(excluded.wg_hr, horse_runs.wg_hr),
           track_cond   = CASE WHEN excluded.track_cond != '' THEN excluded.track_cond ELSE horse_runs.track_cond END,
           jockey       = CASE WHEN excluded.jockey != '' THEN excluded.jockey ELSE horse_runs.jockey END,
           trainer      = CASE WHEN excluded.trainer != '' THEN excluded.trainer ELSE horse_runs.trainer END,
           speed_rating = COALESCE(excluded.speed_rating, horse_runs.speed_rating),
           updated_at   = excluded.updated_at`
      ).bind(
        String(hr.run_id), String(hr.hr_no), String(hr.hr_name || ""), String(hr.rc_date),
        Number(hr.meet || 0), Number(hr.rc_no || 0), Number(hr.dist || 0),
        hr.ord ?? null, hr.rc_time ?? null, hr.s1f ?? null, hr.g3f ?? null, hr.g1f ?? null,
        hr.wg_budam ?? null, hr.wg_hr ?? null, String(hr.track_cond || ""),
        String(hr.jockey || ""), String(hr.trainer || ""), hr.speed_rating ?? null, nowSec
      )
    );
  }

  await executeInBatches(env.DB, raceStmts, D1_BATCH_CHUNK_SIZE);
  await executeInBatches(env.DB, horseStmts, D1_BATCH_CHUNK_SIZE);
  await executeInBatches(env.DB, runStmts, D1_BATCH_CHUNK_SIZE);

  const cache = caches.default;
  const purgeTask = Promise.all(
    Array.from(purgeUrls).map((u) => cache.delete(new Request(u, { method: "GET" })))
  );
  if (ctx && typeof ctx.waitUntil === "function") ctx.waitUntil(purgeTask);
  else await purgeTask;

  return jsonResponse({
    ok: true,
    upserted_races: raceStmts.length,
    upserted_horses: horseStmts.length,
    upserted_horse_runs: runStmts.length,
    purged_cache_keys: purgeUrls.size,
    updated_at: nowSec,
  }, 200, allowedOrigin);
}

async function handleAdminBatchHistory(request, env, allowedOrigin) {
  const body = await request.json();
  const rawList = Array.isArray(body?.hr_nos) ? body.hr_nos : [];
  const limitPerHorse = Math.min(Math.max(Number(body?.limit_per_horse || 6), 1), 20);
  const uniqueHrNos = Array.from(new Set(rawList.map((v) => String(v || "").trim()).filter(Boolean)));

  if (uniqueHrNos.length === 0) {
    return jsonResponse({ history: {}, requested: 0, matched: 0 }, 200, allowedOrigin);
  }

  const history = {};
  for (const hrNo of uniqueHrNos) history[hrNo] = [];

  for (let i = 0; i < uniqueHrNos.length; i += SQL_IN_CHUNK_SIZE) {
    const chunk = uniqueHrNos.slice(i, i + SQL_IN_CHUNK_SIZE);
    const placeholders = chunk.map(() => "?").join(",");
    const res = await env.DB.prepare(
      `SELECT run_id, hr_no, hr_name, rc_date, meet, rc_no, dist, ord, rc_time,
              s1f, g3f, g1f, wg_budam, wg_hr, track_cond, jockey, trainer, speed_rating
         FROM horse_runs
        WHERE hr_no IN (${placeholders})
        ORDER BY hr_no ASC, rc_date DESC, rc_no DESC`
    ).bind(...chunk).all();

    for (const row of res.results || []) {
      const bucket = history[row.hr_no];
      if (bucket && bucket.length < limitPerHorse) bucket.push(row);
    }
  }

  const matched = Object.values(history).filter((arr) => arr.length > 0).length;
  return jsonResponse({ history, requested: uniqueHrNos.length, matched, limit_per_horse: limitPerHorse }, 200, allowedOrigin);
}

// ============================================================================
// 유틸리티
// ============================================================================

async function executeInBatches(db, statements, chunkSize) {
  for (let i = 0; i < statements.length; i += chunkSize) {
    const slice = statements.slice(i, i + chunkSize);
    if (slice.length > 0) await db.batch(slice);
  }
}

function formatRaceRow(row) {
  return {
    race_id: row.race_id,
    rc_date: row.rc_date,
    meet: row.meet,
    rc_no: row.rc_no,
    dist: row.dist,
    grade: row.grade,
    track_cond: row.track_cond,
    status: row.status,
    data: safeJsonParse(row.race_json, {}),
    result: row.result_json ? safeJsonParse(row.result_json, null) : null,
    updated_at: row.updated_at,
  };
}

function safeJsonParse(str, fallback) {
  try { return JSON.parse(str); } catch { return fallback; }
}


async function handleAdminKraProxy(request, allowedOrigin) {
  let body;
  try {
    body = await request.json();
  } catch {
    return jsonResponse({ error: "Invalid JSON body" }, 400, allowedOrigin);
  }
  const rawUrl = String(body?.url || "").trim();
  if (!rawUrl.startsWith("https://apis.data.go.kr/B551015/")) {
    return jsonResponse({ error: "Only KRA OpenAPI URLs (B551015) are allowed" }, 400, allowedOrigin);
  }
  const targetUrl = new URL(rawUrl);
  const params = body?.params && typeof body.params === "object" ? body.params : {};
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null) targetUrl.searchParams.set(k, String(v));
  }
  const upstream = await fetch(targetUrl.toString(), {
    method: "GET",
    headers: {
      "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
      "Accept": "application/json, text/plain, */*",
    },
  });
  const text = await upstream.text();
  return new Response(text, {
    status: upstream.status,
    headers: {
      "Content-Type": upstream.headers.get("Content-Type") || "application/json; charset=utf-8",
      "Cache-Control": "no-store",
      ...buildCorsHeaders(allowedOrigin),
    },
  });
}

function verifyAdminKey(request, env, allowedOrigin) {
  const expected = env.ADMIN_API_KEY;
  if (!expected) return jsonResponse({ error: "ADMIN_API_KEY is not configured" }, 500, allowedOrigin);
  if ((request.headers.get("X-Admin-Key") || "") !== expected) {
    return jsonResponse({ error: "Unauthorized" }, 401, allowedOrigin);
  }
  return null;
}

async function respondAndEdgeCache(cache, cacheKey, payload, env, ctx, allowedOrigin, ttlOverride) {
  const edgeTtl = Number(ttlOverride ?? env.EDGE_CACHE_TTL ?? 180);
  const bodyText = JSON.stringify(payload);
  const edgeResponse = new Response(bodyText, {
    status: 200,
    headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": `public, max-age=${edgeTtl}` },
  });
  if (ctx && typeof ctx.waitUntil === "function") ctx.waitUntil(cache.put(cacheKey, edgeResponse));
  else await cache.put(cacheKey, edgeResponse);

  return new Response(bodyText, {
    status: 200,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store, no-cache, must-revalidate",
      "X-Edge-Cache": "MISS",
      ...buildCorsHeaders(allowedOrigin),
    },
  });
}

function toBrowserFreshResponse(cachedResponse, allowedOrigin, cacheStatus) {
  const headers = new Headers(cachedResponse.headers);
  headers.set("Cache-Control", "no-store, no-cache, must-revalidate");
  headers.set("X-Edge-Cache", cacheStatus);
  for (const [k, v] of Object.entries(buildCorsHeaders(allowedOrigin))) headers.set(k, v);
  return new Response(cachedResponse.body, { status: cachedResponse.status, headers });
}

function buildCorsHeaders(allowedOrigin) {
  return {
    "Access-Control-Allow-Origin": allowedOrigin,
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type, X-Admin-Key",
  };
}

function jsonResponse(data, status, allowedOrigin) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store", ...buildCorsHeaders(allowedOrigin) },
  });
}
