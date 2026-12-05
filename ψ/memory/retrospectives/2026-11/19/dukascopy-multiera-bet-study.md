---
date: 2026-11-19
task: Dukascopy XAUUSD 20 ปี — ทดสอบสูตร bet ข้ามยุค แยก entry edge จาก era drift
origin: คุณหมอสั่ง "go dukascopy" ผ่าน Hermes 18/11 (invest scope, Telegram)
status: จบงาน 20/11 กลางดึก — ข้อมูลครบ 23.5 ปี (2003-05→2026-11) + ตารางตัดสินครบ
---

# Retro: Dukascopy multi-era bet study

## อะไรเปลี่ยน

- `broky/research/` (ใหม่ additive): `dukascopy.py` decode .bi5 → M5 bars
  (stdlib+numpy) + `eras.py` era windows (ตรวจ overlap ด้วย validate_eras)
- `scripts/dukascopy/` (ใหม่ additive): `download_ticks.py` (resume +
  rate-adaptive + host-block gate + flock single-instance + idempotent
  append guard), `repair_gaps.py` (completed vs CSV per-day ตรวจเชิงลึก +
  sorted-merge), `validate_cross_venue.py`, `analyze_eras.py` (มิเรอร์ MC
  18/11 + random baseline รายยุคแบบเฉลี่ย 10 draws)
- `tests/test_dukascopy_research_causal.py` — 34 ตัว
- ข้อมูล: `data/research/dukascopy/m5/` 24 ไฟล์รายปี 2003-2026 ·
  7,330 วัน · 1,675,734 แท่ง M5 · แยกจาก farm feed สิ้นเชิง

## บทเรียนใหม่ที่จับได้เอง (นอก brief)

1. **Daily files มีบน HTTP feed** — brief สอน pattern hourly (24 req/วัน)
   แต่ probe เจอ `{Y}/{M-1}/{D}_ticks.bi5` รายวัน = 1/24 ของ request
   count, stream เดียวกันเป๊ะ (จุดไฟแช็ค: ticks ชั่วโมง 12 = 12,914
   ตรงทั้งสองไฟล์) — ประหยัดเวลาจาก ~19 ชม. เหลือ ~10 ชม. รวม
2. **urllib บนเครื่องนี้ช้า 80 เท่า** — ไม่มี connection reuse: 16-32s/ไฟล์
   vs `requests.Session` 0.2-0.4s (requests = dep เดิมของ repo)
3. **โรคของ host ที่ brief เตือนมา จริง และร้ายกว่าที่คิด**: burst ~10
   requests → 429 → TCP-level block ~20-30 นาที · **503 ไม่ใช่ "ไม่มี
   ข้อมูล"** — ครึ่งปี 2008 ตอบ 503 เวลา burst แต่ตอบ 200 เวลาเงียบ
4. **feed เริ่ม 2003-05-05 ไม่ใช่ 2005** — ได้ 23.5 ปี เกินโจทย์
5. **ps มองไม่เห็น background process ของ sandbox** — ตรวจ liveness
   ด้วย progress.json เท่านั้น; เหตุการณ์จริง 2 ครั้ง: nohup instance
   แทรกแล้ว double-append 2026 ทั้งปี (จับได้ด้วย bars/day > 288) และ
   relaunch ผิดจังหวะโดน REFUSED (flock กันไว้ได้) — flock +
   idempotent append guard + `repair_gaps` สามชั้นคือคำตอบ
6. **kill ของ harness ทำวันหลุด progress.json ได้** (วันที่เพิ่ง append
   แต่ยังไม่ทัน save progress) — relaunch ครั้งถัดไป re-fetch เจอ
   APPEND-GUARD ปฏิเสธ duplicate → เติมคืน progress เอง = ระบบ
   self-healing ได้เพราะ guard เขียนตรงจุด
7. **append guard มี blind spot**: ดูแค่ "ท้ายไฟล์ >= วันนี้" — วันคั่น
   กลางที่หาย (out-of-order retry) จะถูกเข้าใจว่ามีแล้วเงียบๆ · รวม
   สองรอบพบ 100 วัน (10 + 90) — `repair_gaps` เทียบ completed vs
   CSV รายวันจึงจับได้ และ merge แบบเรียงเวลา ไม่มีชั้นนี้ = ช่อง
   ข้อมูลเงียบ 100 วัน = verdict ผิดทั้งตาราง
8. **pacer reward ต้องนับ empty day เป็น clean ด้วย** — ไม่งั้น weekend
   (~28% ของวัน) รีเซ็ต streak ทุกที แล้ว penalty 429 หนึ่งครั้ง
   ทำ spacing ติดค้างถาวร (จริง: ค้าง 15s = 250 วัน/ชม. แทนที่จะ
   ~1,000) — แก้แล้วได้ 4 เท่าทันที
9. **envelope ค่าจากความจำต้องตรวจกับประวัติศาสตร์จริงก่อนใช้** —
   3 จุดพลาดจริง: 2003/2004 ไม่มีในตารางเลย (fill years โดน
   fail-closed ทั้งปี), 2021 ตั้ง 1680-1830 ทั้งที่ ม.ค. 2021 ทองพุ่ง
   $1,954 จริง, 2014 ตั้ง low 1150 ทั้งที่ 7 พ.ย. 2014 ย่อ $1,131 จริง
   — fail-closed ทำงานถูก (ไม่เดา) แต่คนตั้งค่าต้องยืนยันกับไฟล์จริง
10. **กับดัก dtype ใน live machinery**: `stochastic.py`
    `.replace(0, pd.NA)` — ทันทีที่ข้อมูลมี zero-range window จริง
    (14 แท่ง high==low เป๊ะ — 45 หน้าต่างใน 24 ปี) series กลายเป็น
    object dtype → rolling พัง · พิสูจน์เป็นเหตุเป็นผล: ชุด 11 ปี = 0
    หน้าต่าง = ผ่าน / ชุด 24 ปี = 45 = พังพอดี · แก้ฝั่ง research
    (float64-safe np.nan patch ใน analyze_eras process — ความหมายเหมือน
    เดิม: undefined = ไม่มี event) ไม่แตะ broky/ ต้นฉบับ + test ล็อกกับดัก
11. **random baseline 1 seed ต่อ era = ตัวเลขที่พลิกความเห็นได้** —
    BET-RF ยุค 2011_top: +$9.57 กับ seed หนึ่ง → -$10.09 เมื่อสุ่มใหม่
    (ข้อมูลเปลี่ยนแค่ 14 ไม้) → ตารางสุดท้ายใช้ mean±σ ของ 10 draws
    ทุกจุด

## Verification

- Cross-venue (ช่วง overlap 2025-10-21→2026-11-11): matched 74,997 แท่ง ·
  median |close diff| **$0.116** (เกณฑ์ <$2) · p95 $0.344 · keep-raw week
  2026-03-09→15 median $0.165 — decode/scale/timezone/aggregation ถูกทั้งสาย
- Dukascopy มีแท่งใน window มากกว่า Exness ~0.04% (75027 vs 75000 — Exness
  halt hour) · Exness มี 3 แท่งที่ Dukascopy ไม่มี
- Calendar ที่เห็นจริง: 2008 เทรด 288 แท่ง/วัน (ไม่มี halt) vs 2026 มี 276
  (halt 21h) — ปฏิทินเปลี่ยนตามยุค รายงานตามที่เห็น
- Mirror วิเคราะห์ vs MC 18/11 บน Exness ปีเดียวกัน: CHAMP 69.2% WR ·
  BET-RF E $19.92 · BET-SF $17.95 — ตรงเป๊ะกับเลข MC ต้นแบบ → ตัว
  analyze_eras เชื่อถือได้ก่อนแตะข้อมูลใหม่
- Reproduction ข้าม venue (ตารางสุดท้าย): CHAMP fixed-$ T10:S20 บน
  Exness overlap: WR 69.2% vs Dukascopy 69.0% (±3pp เกณฑ์) — ผ่านทั้ง 2 รอบ
- Era price sanity ยืนยันข้ามยุค: 2008-09-15 (Lehman) mid $771-777 ·
  2008 ทั้งปีตรงประวัติศาสตร์ (peak มี.ค. $1,031 / GFC low ต.ค. $685)
  · 2026-03-10 ตรง Exness เป๊ะ · ม.ค. 2021 $1,954 / พ.ย. 2014 $1,131
  ยืนยันกับ history หลังแก้ envelope
- **ความสมบูรณ์ตรวจสนิท 5 ชั้น**: (1) duplicate census ทุกปี = 0
  (2) repair_gaps รอบแรกซ่อม 100 วัน (10+90) (3) รอบสอง "no gaps"
  (4) cross-venue PASS (5) suspect_days เคลียร์หลังยืนยันทุกวัน
  completed — progress.json จบสะอาด: 7,330 วัน · failed 0 · suspect 0

## ค้าง/ต่อไป — ผลตัดสิน (จบ 20/11 02:50)

**คำตอบคำถามหลัก (MC 18/11: edge จริงหรือของยุค?):**

1. **ไม่มีสูตรไหนมี entry edge > 2σ แม้ยุคเดียวใน 10 ยุค** — CHAMP
   WR ห่าง random-anywhere ≤0.5pp ทุกยุค · BET-RF สูงสุด +1.5σ · BET-SF 0
2. ยุคเดียวที่ E สัมบูรณ์บวก = 2012-15_bear และ random ยุคนั้นก็บวกแทบ
   เท่ากัน → **กำไร = drift ลง+ฝั่ง SELL (era rent) ไม่ใช่จังหวะเข้า**
3. **BET-RF มี edge จริงเฉพาะหน้าต่างที่จูนสูตร** (MC window:
   +$19.92 Exness / +$22.00 Dukascopy vs random +$3.9/+$6.1 ≈ 2-4σ)
   แต่จางเป็น 1.5σ ทั้งยุคที่มันอยู่ข้างใน และ ≈0 ใน 9 ยุคที่เหลือ =
   **in-sample luck / overfitting** — MC +$19.92 ตอบแล้ว: ของยุคและของช่วงจูน
4. ข้อเสนอต่อ live: (i) อย่าคาดตามเลข MC (ii) live paper = test ตัดสิน
   เทียบ null "ไม่มี edge" (iii) SELL เข้าเฉพาะ regime ลง (iv) กำไร P22
   ที่เห็น = era rent ของ regime ปัจจุบัน — regime พลิกอย่ารอ drawdown สอน

รายงานเต็ม: `ψ/outbox/bet_dukascopy_multiera_2026-11-19.md` (pct+verdict) ·
`bet_dukascopy_multiera_fixedusd_2026-11-19.md` (fixed อ้างอิง) ·
insight สรุป `ψ/writing/bet_era_insights_2026-11-19.md` (แก้ไขร่าง 1-seed
เดิมที่เชื่อ "BET-RF ชนะ 7/8 ยุค" — ผล 10-draw ล้มข้อสรุปนั้น)

ค้างถาวร: งานวิจัยออฟไลน์ ไม่แตะระบบสด — การตัดสินใจ arm/ถอด BET-RF/SF
เป็นของคุณหมอ+Hermes ใช้ live paper เป็นตัวตัดสินต่อ
