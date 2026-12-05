# Retro: Job 17 — เคลียร์ WIP ค้าง + ตรวจซ้ำ slim B1/B2 (2026-11-28)

**Branch**: mr-bet-bcd · commits 74b0b0d / 35915ee / 7368718 · full suite **2069 passed, 2 skipped, 0 failed, EXIT=0 (1007.86s)**

## ทำอะไร

เก็บ WIP จาก session ขนาน (cTrader hardening ชุดใหญ่ + Dukascopy research) เข้า repo เป็น 2 commit ตาม brief + commit ที่ 3 เก็บกวาด dangling reference ที่ B1 ทิ้ง + ตรวจซ้ำ B1/B2 ด้วย AST walk + grep + suite

## บทเรียน (สำคัญ)

1. **B2 "docs sync" ไม่ครบแบบเงียบๆ** — ตรวจซ้ำจับ 5 จุดที่ docs/deploy-scripts/test ยังอ้างไฟล์ที่ B1 ลบ (AGENTS/CLAUDE สั่ง backtest_mtf · deploy-vps/pre-deploy-check เรียก smoke-test-ml · test_bcd_production import compare_models) — grep ชื่อไฟล์ใน "ทุก surface ที่ execute ได้" ต้องรวม **shell scripts ที่ exec .py + AST ระดับ function-import** ไม่ใช่แค่ compose/pyproject แก้ปิดด้วย guard test `test_repo_reference_guard_causal.py` (AST + shell + docs) ให้ class นี้ตายถาวร
2. **Test เองเป็นที่หลบของบั๊ก hermeticity** — review ข้าม context จับ 2 จุด: (a) `_paths` fixture ลืม neutralize era markers ใหม่ที่ watchdog อ่าน → test main() กลายเป็นตัวอ่านข้อมูลฟาร์มจริง (time bomb — เขียววันนี้ แดงวันที่ data ฟาร์มเปลี่ยน) (b) test CLI ที่เรียก `_load_env_file` จริง ดูด credential จริงเข้า pytest process env — **ทุกครั้งที่ production code มี path อ่าน env-file/markers ใหม่ ให้ไล่ดูทุก fixture ที่ไม่ได้ neutralize มัน** และแก้ด้วย pin test ไม่ใช่แค่เติม monkeypatch เงียบๆ
3. **Manifest guard ทำงานแบบที่ตั้งใจ** — `test_iron_scope_matches_manifest` แดงพอดีเมื่อเพิ่ม `broky/research/` และบอกวิธีแก้เองใน error message (`--update`) — คือรูปแบบที่ guard test ควรเป็น: fail พร้อมคำสั่ง remediation
4. **Background suite โดนฆ่าที่ 10 นาที** — harness background default timeout 600s < suite 17 นาที; ส่ง timeout ใน call ไม่สำเร็จหลายรอบ → วิธีที่เวิร์ค: `nohup ... & disown` แยก process แล้ว Monitor รอ trigger ที่ไฟล์ log — จำไว้ใช้กับ suite ยาวทุกครั้ง

## อะไรเลี้ยงต่อ

- Guard test repo-reference + 2 hermeticity pins อยู่ใน suite ถาวรแล้ว
- ธงค้าง 3 จุดฝากงานถัดไปใน handoff: analyze_eras import-time monkeypatch · repair_gaps progress non-atomic · docstring citation ตาย

## ตัวเลขจริง

- targeted 178 passed 0 failed · ชุดใหม่+guard 130 passed · RED proof 3 จุด (fixture / env leak / manifest) แดงพอดีจุด → เขียว
- ruff 18 ไฟล์สะอาด · secret scan 0 · `49596566` = 0 · ไม่มี deploy/ssh/container ใดๆ
