# Retro — Flip IC1 DRY_RUN 1→0 (P22 armed บน demo $2,200)

**Date**: 2026-11-20 (late)
**Job**: dispatch Hermes — pattern arm งาน 7/8 ยุค cent
**Branch**: mr-bet-bcd
**Scope (IRON)**: compose line เดียว IC1 + contract test + comment สถานะ — ไม่มีอย่างอื่น

## ทำอะไร

- `docker-compose.ctrader-demo.yml` IC1: `DRY_RUN=1` → `DRY_RUN=0` + comment สถานะ
  (header rule + inline อัปเดตให้ตรงจริง: IC1 armed 20/11 / IC2 ยัง 1)
- `tests/test_ctrader_demo_deploy_causal.py`: `IC_EXPECT["IC1"]["dry_run"] = "0"`
  + อัปเดต comment "Stage 1: both = 1" → Stage 2 ให้ตรงจริง + แก้ assertion message
  "stage 1 = simulated" → "never ${...}" (ข้อความเดิมจะโกหกเมื่อ want=0)
- IC2 ไม่ถูกแตะแม้บรรทัด (diff ยืนยัน — DRY_RUN line 128 คงเดิม)

## บทเรียน

1. **Contract test เดียวขับทั้งไฟล์ = flip ง่ายและตรวจได้**: `IC_EXPECT` spec
   เดียวทำให้ flip นี้เป็นการแก้ 1 ค่า + RED proof แดงพอดี 2 ตัวที่ควรแดง
   (knob matrix + dry-run hard-coded) — ไม่มี test อื่นสะเพร่าแดง และไม่มีจุดไหน
   ที่ flip แล้ว test ยังเขียวหลอกๆ (design ผลจากงาน 0bae325)
2. **Comment สถานะต้องกลับบ้านพร้อมค่า**: flip ค่าเดียวแต่ comment บอก stage
   เก่า = เอกสารโกหก — ทั้ง compose header/inline และ test docstring/comment
   ต้องอัปเดตพร้อมกัน ไม่งั้นคนถัดไป (Hermes ตอน deploy) อ่านผิด
3. **README สถานะเน่า = ธง ไม่ใช่ของ IRON นี้แก้**: `ctrader/README.md` §"Engine
   wiring stage 2" (L195-203, L262) ยังพูด "ทั้งคู่ DRY_RUN=1" — IRON งานนี้
   แตะได้แค่ compose + contract test file จึงธงให้ Hermes แทน (งานถัดไป
   อย่าลืม sync README ตอน flip IC2 ด้วย)
4. **ruff กับ .yml = noise**: `ruff check` บน YAML ฟ้อ 195 errors (พยายาม parse
   เป็น Python) — scope ruff คือ .py เท่านั้น อย่าเผลอใช้ผลนี้ตัดสิน

## ผล (จาก artifact จริง)

- Deploy contract file: 47 passed 0 failed (44 เดิม + 3 seeder จาก job 14)
- RED proof (git stash compose → แดง 2 เป๊ะ → pop → เขียว 47): ตัวที่แดงคือ
  `test_champion_knob_matrix` + `test_dry_run_hard_coded_demo_stage` = ตัวที่
  pin DRY_RUN พอดี
- grep real ctid 49596566 บนสิ่งที่งานเพิ่ม = 0 matches
- Full suite: ดู handoff (รันหลังเสร็จงาน)

## ต่อไป

- Hermes: deploy IC1 ตาม runbook (build ก่อน up เสมอ) → เฝ้าไม้จริงแรก
- อย่าลืม: README sync + flip IC2 อยู่คิวถัดไป (หลัง IC1 ผ่านไม้แรก)
