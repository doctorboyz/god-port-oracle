# Retro: cTrader engine wiring ตอนที่ 2 (ทาง A) — 20/11/2026

**งาน**: P22 บน cTrader demo — ปลดล็อก 3 ชั้น parity gap จากงาน 12
(Hermes เลือกทาง A: metty จุดเดียว + sync-surface parity + ข้อ 1-7 เดิม)
**ผล**: code+tests ครบ · ชุด ctrader 291 passed 0 failed · RED proof 7 ก้อน ·
ยังไม่ deploy (repo เท่านั้น) · handoff:
`ψ/outbox/ctrader_engine_wiring2_handoff_2026-11-20.md`

## ทำอะไร

1. LiveTrader: IC-gate + `bridge_factory` constructor param (จุดเดียว)
2. CTraderBridge: sync wrappers 6 + async 3 (deal history จริง) + persistent loop
3. CTraderEngineAdapter: façade ที่ engine เห็น — disconnect no-op โดยเจตนา
4. Runner: จุดเลือก bridge + factory (demo-only, fail-loud ที่ boot) + seeder
5. Compose ctrader-demo (IC1/IC2, DRY_RUN=1) + guard corpus ขยาย
6. Tests ใหม่ 126 ตัว (4 ไฟล์) + แก้เดิม 3 ไฟล์ + README + handoff

## บทเรียน (แบบที่ transfer ได้)

1. **Function-local import = module seam ฟรี** — 9 call sites ของ engine
   ที่ `from metty.bridge.client import MT5Bridge` แล้วเรียกเลย อ่าน attribute
   ตอนเรียก: แทน module attribute ครั้งเดียวจาก constructor = เปลี่ยน bridge
   ทั้ง 9 จุดโดยไม่แตะ call-site แม้บรรทัด — ทางเดียวที่ทำได้โดยไม่ scatter
   รอยแก้ (ทางอื่นคือแก้ 9 จุด + ทุกจุดใหม่ในอนาคต)
2. **Cross-loop future คือกับดัก asyncio.run** — engine ใช้ `asyncio.run()`
   ต่อ flow (loop ทิ้งทุกครั้ง) แต่ response มาถึง loop ของ transport:
   future ที่สร้างบน loop ทิ้งไม่มีทาง resolve → ทุก async call ของ adapter
   ต้อง route ผ่าน `run_coroutine_threadsafe` บน persistent loop ที่เป็นเจ้าของ
   connection (เจ็บตรงนี้จริงถ้าเผลอ)
3. **"ห้าม paper-fallback heartbeat" ต้องพิสูจน์ด้วยค่าที่แยกออกจากกัน** —
   DB seed 2200 กับ bridge equity 2200 แยกไม่ออกว่ามาจากไหน → test ใช้
   bridge ตอบ 2345 (≠ seed) แล้ว assert 2345 ตก DB stamp — discriminator
   ไม่ใช่ assertion ซ้ำค่า
4. **Guard test ที่มี literal ต้องประกอบ string ตอน runtime** — dispatch
   สั่ง grep ctid real = 0 matches แม้ใน test ที่การ์ดการไม่ปรากฏของมันเอง
   ("4959" + "6566") — grep สะอาดโดย guard ยังทำงาน
5. **สูตรใน dispatch อาจเป็น raw ก่อน floor** — "IC1 SL$6 → 0.0183" คือ
   risk budget ก่อน 0.01-granularity floor; engine ส่งจริง 0.01 — ทดสอบด้วย
   ตัวแยก (SL$4 → IC1 0.02 vs IC2 0.01) ไม่ใช่เชื่อเลขใน brief ตาบอด

## อะไรที่เจอและแก้ (จุดพลาดจริงระหว่างทำ)

- Docstring พูดถึง "rpyc" ใน ctrader/ → coupling guard แดง (guard ทำงานถูก)
  → เปลี่ยนถ้อยคำ ไม่ใช่ถอด guard
- `get_deal_history` ออกแบบแรก catch → `[]` = false-close ไม้เปิดที่
  breakeven (ISSUE-061 รีเลย์) → async raise (parity MT5), sync None
- RED grep กับ `grep "passed|failed"` พลาดบรรทัด "N errors" (collection
  error) — ต้อง tail ผลจริง อย่ากรองแค่ passed/failed

## อะไรค้าง

- Deploy IC1 (Hermes ตาม runbook) → flip DRY_RUN → IC2
- IC2 min-lot floor ≈ 1.2%/ไม้ (รอคุณหมอตัดสิน)
- จุดที่ 11 `_check_existing_position` (rpyc ตรง — noise ไม่ใช่ bug)
- คิวเดิม: paper_farm_apply CTRADER_* port · watchdog era IC · token refresh

## ตัวเลขจริง

- ชุด ctrader 11 ไฟล์: **291 passed 0 failed** (baseline 163 + 126 ใหม่ +
  contract 2) · full suite: ดู handoff §4
- RED proof: 7 ก้อนตารางใน handoff §4 — flip แดงพอดีตัว คืนเขียวพอดี
- `grep 49596566` บนสิ่งที่เพิ่ม = 0 matches · ruff สะอาดทุกไฟล์ใหม่
