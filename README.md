# KRA 한국 경마 퀀트 플랫폼 스타터 킷 (월 0원 초경량 구조)

ApexJudge(경기판단 챌린지) · 얼마케어(AlmaCare)와 같은 Cloudflare·GitHub 무료 계정을 공유해도 한도 충돌 없이 운영하도록 설계된 완성 뼈대입니다.

## 폴더 구조
- `public/index.html` — Cloudflare Pages 정적 배포용 프론트엔드 (정적 요청 무제한 무료)
- `worker.js` & `wrangler.toml` — Cloudflare Workers 순수 JSON API (Edge Cache 180초 + 브라우저 `no-store` + 능동 캐시 무효화)
- `schema.sql` — Cloudflare D1 스키마 (`weekly_races`, `horses`, `horse_runs`)
- `kra_quant_collector.py` — GitHub Actions용 Python 수집·8대 지표·6축 변수 계산기 (`unquote` 인증키 방어 + `batch-history` 일괄 조회)
- `.github/workflows/kra_sync.yml` — 목·금 19시 확정 출마표 / 금~일 10~17시 매시간 당일 패치 / 일 21시 확정 성적 누적

## 5단계 빠른 배포
1. **GitHub Public 저장소 생성** 후 이 폴더 전체를 푸시합니다(Public 저장소는 GitHub Actions 무제한 0원).
2. **Cloudflare D1 생성 및 스키마 적용**:
   ```bash
   npx wrangler d1 create kra-quant-db
   # 출력된 database_id를 wrangler.toml에 기입 후:
   npx wrangler d1 execute kra-quant-db --remote --file=./schema.sql
   ```
3. **Worker 시크릿 등록 및 배포**:
   ```bash
   npx wrangler secret put ADMIN_API_KEY
   npx wrangler deploy
   ```
4. **Cloudflare Pages 배포**: Cloudflare 대시보드에서 이 GitHub 저장소를 연결하고 출력 디렉터리를 `public`으로 지정합니다.
5. **GitHub Secrets 3개 등록** (`Settings → Secrets and variables → Actions`):
   - `DATA_GO_KR_KEY`: 공공데이터포털 인증키 (Encoding/Decoding 무관, 코드에서 자동 정규화)
   - `KRA_WORKER_URL`: 배포된 Worker URL (예: `https://kra-quant-api.xxx.workers.dev`)
   - `KRA_ADMIN_KEY`: 3단계에서 등록한 `ADMIN_API_KEY`와 동일한 값
