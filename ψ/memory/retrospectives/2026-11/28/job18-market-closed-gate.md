# Session Retrospective — Job 18: กันส่ง order ตอนตลาดปิด (IC1)

**Date**: 2026-11-28 · **Branch**: `mr-bet-bcd` · **Scope**: Hermes brief Job 18

## ทำอะไร

IC1 (cTrader, P22 swing, armed) ยิง order_send ตอนตลาดปิดจน `rejected_signals` สะสม `MARKET_CLOSED Trading is not available` ×70 + `SYMBOL_HAS_HOLIDAY` ×26 — งานนี้ใส่ประตูตลาดปิดก่อนทาง entry ของ `run_once` + latch หลัง broker ตอบปฏิเสธ + ย้ายปฏิทิน IC มา `shared/market_calendar.py` ที่เดียว (engine กับ watchdog ใช้ร่วมกัน)

## สิ่งที่ได้เรียนรู้ (lessons)

1. **Guard test ของ repo นี้เข้มจริง — แผนต้องคิดถึงตั้งแต่ต้น**: full suite รอบแรก fail 2 ตัว **ไม่ใช่ logic** แต่เป็น `test_core_integrity` (IRON manifest ล็อก sha256 ทุกไฟล์ใน `metty/`/`broky/`/`shared/` — แก้อะไรใน scope นี้ต้อง regen manifest) และ `test_env_coverage_guard` (ทุก per-account env read ต้องมี setter ใน compose หรืออยู่ใน `ALLOWED_OPTIONAL` พร้อมเหตุผล) — งานหน้าที่แตะ IRON scope ควรรู้ล่วงหน้าว่าต้อง regen manifest + อัปเดต allowlist เป็นขั้นตอนปกติของงาน ไม่ใช่ surprise หลัง suite รัน 17 นาที
2. **Test ก่อนโค้ด (RED→GREEN) เวิร์กกับ gate-ประเภทนี้มาก**: เขียน 13 test ก่อน ได้ RED 11 fail ตรงจุดตั้งใจ (order ยิงตอนปิด / signal gen ตอนปิด / latch หาย / watchdog มีสำเนาปฏิทิน) แล้วค่อยแก้ — ตอน implement เลยแค่ไล่ทำให้เขียว ไม่มีขั้น "เดาว่าถูกไหม"
3. **ห้ามเขียนปฏิทินซ้ำคือกฎที่ต้อง enforce ด้วย test ไม่ใช่ comments**: ใส่ guard test `hasattr(wd, "_ic_market_open") is False` กันคนหน้าเอาปฏิทินกลับไปเขียนใน watchdog อีก — deterministic check ชนะ prose rule
4. **Placement ของ gate สำคัญกว่าตัว gate**: วางหลัง `_monitor_positions` (exit ทำงานทุก cycle ก่อนเสมอ) + ก่อน `_generate_signal` (ไม่เปลือง CPU คิด entry ที่จะโดนกัน) — criterion "ไม่กระทบไม้เปิดอยู่" พิสูจน์ด้วย test จริง (SL โดนตอนปิด → exit ทำงาน + ไม่มี entry ใหม่)

## อะไรค้าง

- ปฏิทิน IC PROVISIONAL — watchdog self-verify จะเตือนเองเมื่อครบสัปดาห์หลัง 23/11
- `scripts/pf_monitor.py:78` มี `market_open` สำเนาที่ 3 ใน repo — ควรย้ายมา shared ใน job ถัดไป
- cTrader bridge ยังไม่มี holiday/tradable flag จาก wire — ใช้ latch ตาม brief

## ตัวเลขจริง

- Full suite รอบสุดท้าย: **2082 passed, 2 skipped, 0 failed, EXIT=0** (1008.43s)
- Targeted ชุดเกี่ยวข้อง: **114 passed, 1 skipped** (91.88s) · calendar ชุด 73 passed
- RED proof ก่อนแก้: 11 fail ตรงจุดตั้งใจ · ruff สะอาดบนไฟล์ที่แตะ · secret scan = 0 · `49596566` ใน diff = 0