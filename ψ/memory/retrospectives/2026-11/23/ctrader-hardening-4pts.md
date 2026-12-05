# Retro — cTrader hardening 4 จุด (GOTCHA จากวันเปิดฟาร์ม)

**Date**: 2026-11-23 · **Dispatch**: Hermes (invest scope) 23/11 — คุณหมอสั่ง "แก้ตามคำแนะนำ"
**Branch**: mr-bet-bcd · **Scope**: `ctrader/` (additive) + fetcher hook + `farm_watchdog.py` + tests

## อะไรทำ — ทำไปแล้ว (สรุป 4 ข้อ)

1. **`--discover`** — `CTraderConfig.is_discoverable` (แยกจาก is_configured: ไม่ต้องมี account_id) + `CTraderBridge.discover_accounts()` (app-auth ชั้นเดียว + GET_ACCOUNTS_BY_ACCESS_TOKEN 2149 — ไม่มี account auth / symbol load / spot) + CLI `scripts/ctrader_discover.py` (โหลด host .env, ไม่พิมพ์ token เด็ดขาด)
2. **Token auto-refresh** — `ctrader/tokens.py` (refresh via `apps/token` grant_type=refresh_token, cache 0600 atomic, HTTP injectable) + fetcher hook (cache ใช้ก่อน env ตอน boot, CH_ACCESS_TOKEN_EXPIRED → refresh 1 ครั้ง → retry, ล้ม = freeze fail-loud) + compose ส่ง `CTRADER_REFRESH_TOKEN` เข้า paper-fetcher 1 บรรทัด
3. **Watchdog IC calendar** — `_calendar_feed()` era-aware (`.era` authoritative + `feed-era.json` fallback ตาม semantics ของ fetcher) + ปฏิทิน IC provisional (Sun 23:00 / Fri 22:00 / break 22:00-23:00 UTC ฤดูหนาว) + **self-verify** เมื่อแท่งครบ 1 สัปดาห์ (bars ในหน้าต่างปิด ≥3 / unmodeled break ทับ predicted-open ซ้ำ ≥3 วัน → ALERT) + ธง PROVISIONAL ใน log
4. **certifi soft-fallback** — `TcpNewlineTransport._open_streams` retry ด้วย certifi CA เฉพาะ `ssl.SSLCertVerificationError` (guarded import, ไม่มี certifi = fail-loud เหมือนเดิม)

## หลักฐานจาก artifact จริง (ไม่ใช่ self-report)

- **Wire จริงสดจาก host นี้**: `python3 scripts/ctrader_discover.py` กับ token ปัจจุบัน → **เจอบช. 4 ตัวเป๊ะ** (49596566 live / 49609239 feed demo / 49633450 IC2 / 49633503 IC1 = เลขเดียวกับ Hermes probe) — และ log แสดง **certifi fallback ทำงานจริง** (`default trust store failed cert verification — retrying with the certifi CA bundle`) คือ macOS probe disease เกิดจริงบนเครื่องนี้เองแล้วหายด้วยข้อ 4 — RED→GREEN จาก wire ไม่ใช่แค่ mock
- RED proof ทุกข้อด้วย stash/mv: ข้อ 4 stash→แดง 4/เขียว 1 (control) · ข้อ 1 stash→แดง 7/เขียว 2 (control) · ข้อ 2 mv tokens.py+stash fetcher/config→collection error ทั้งไฟล์ · ข้อ 3 stash watchdog→collection error
- Tests ใหม่ 59 ตัว: discover 10 · certifi 5 · token refresh 15 · IC calendar 29
- ruff สะอาดทุกไฟล์ที่แก้/เพิ่ม (รวม E741 เดิม 2 จุดใน farm_watchdog ที่แตะแล้วเก็บให้สะอาด)
- IRON: ไม่แตะ metty/ broky/ shared/ docker/ Dockerfile docker-compose.vps.yml farm_variants.yml แม้บรรทัด — ยกเว้น `docker-compose.paper-farm.yml` 1 บรรทัด (hook ข้อ 2 ตาม dispatch) พร้อม update manifest ตาม procedure ของ `test_core_integrity` เอง
- grep 49596566/6194964 บนสิ่งที่งานนี้เพิ่ม = 0 matches · ไม่มี secret ใน diff · ไม่มี network ใน tests (FakeTransport/mock HTTP ล้วน)

## บทเรียน (เจอระหว่างทำ — น่าจะเกิดซ้ำ)

1. **Test ของ exception ต้อง instantiate แบบที่ runtime จริงเกิด** — `ssl.create_default_context(cafile=...)` parse PEM ทันที ไฟล์ว่าง/comment-only = `SSLError 136 NO_CERTIFICATE_OR_CRL_FOUND` ไม่ใช่ "โหลดไม่ได้" → mock cert verify ต้อง mint cert จริงด้วย openssl (หรือใช้ PEM จริง) ไม่ใช่ไฟล์เปล่า
2. **FakeTransport ต้อง match วิธีเรียกจริง** — transport เรียก `asyncio.open_connection(host, port, ssl=True)` โดย ssl เป็น KEYWORD; fake ที่ประกาศ `ssl_arg` รับค่า None เงียบๆ แล้ว test เขียว/แดงด้วยเหตุผลผิด — ก่อนด่าโค้ดหลัก ตรวจ signature ของ fake ก่อน
3. **Generator ข้อมูล test ต้อง derive จาก spec ไม่ใช่จากฟังก์ชันที่ถูกทดสอบ** — clean-week generator ที่เรียก `_ic_market_open` คือ tautology; เขียน spec (Sat ปิด/Fri ถึง 21:55 ฯลฯ) ลง generator ตรงๆ
4. **"Gap ที่ปฏิทิน model ไว้" กับ "gap ที่ไม่มีในปฏิทิน" ต้องแยกด้วย overlap กับ predicted-open** — โดยไม่มี filter นี้ self-verify จะ ALERT ตัวเองทุกวันเพราะ break 22:00-23:00 ที่ model ไว้ดันเป็น gap ซ้ำ ≥3 วัน (จับได้เพราะ test control "modeled break is not a mismatch" แดง — control ทำงาน)
5. **เสริมจากข้อ 3 ของงาน sync-loop เดิม**: `bars[-1]` อ่านจาก row order ของ CSV ไม่ใช่เวลา — append แท่งวันเก่าท้ายไฟล์ทำให้ span คำนวณผิด → sort ก่อนใช้ (จุดพวกนี้มักพังเงียบ)
6. **Untracked file + `git stash push <path>` ไม่ทำงาน** — RED proof ต้อง `mv` untracked ออกเอง + stash ไฟล์ tracked (ครั้งหน้าทำ flip proof ให้ถูกตั้งแต่แรก)

## ค้าง / ธงให้คุณหมอ-Hermes

- **paper_farm_apply.py generator drift**: `docker-compose.paper-farm.yml` มีบล็อก CTRADER_* (commit 0827310) ที่ generator ไม่รู้จัก — regenerate ครั้งถัดไปจะเหลือเฉพาะ `FEED_SOURCE=ctrader` แล้ว fetcher ไม่มี credentials ตาย fail-loud — งานถัดไปควร sync generator (อยู่นอก IRON งานนี้)
- **CTRADER_REFRESH_TOKEN มีจริงใน host .env แล้ว** — Hermes recreate fetcher แล้วเท่านั้นที่จะเห็น key นี้ (compose interpolate จาก host .env)
- ปฏิทิน IC provisional ยังไม่เคยเห็น daily break จริง (แท่งเริ่มไหล 01:25 วันจันทร์) — watchdog จะ self-verify เองเมื่อครบ 1 สัปดาห์ (28-29/11) ถ้าเลขผิดจะ ALERT พร้อมชั่วโมงที่ data เห็น
- IC2 min-lot floor ≈1.2%/ไม้ — ธงเดิมค้าง
