---
date: 2026-11-28
task: Job 17 — เคลียร์ WIP ค้าง 2 ชุดจาก session ขนาน + ตรวจซ้ำ slim B1/B2
origin: Hermes 28/11 (invest scope) · คุณหมอสั่ง "ทำทั้งหมดเลย"
status: จบงาน 28/11 — 4 commit บน mr-bet-bcd
---

# Retro: Job 17 — WIP clear + B1/B2 re-verification

## อะไรเปลี่ยน

- WIP 2 ชุดจาก session ขนาน (cTrader hardening 23/11 + Dukascopy research 18-19/11)
  commit แยกตาม brief + manifest แยก 2 ระดับ (commit hardening อัปเดตเฉพาะ compose
  hash, commit research เติม 3 entries — ทุก commit ผ่าน manifest test ที่ tree ของตัวเอง)
- `data/research/` (100MB .bi5/CSV) เข้า .gitignore — ข้อมูล rebuild ได้จาก downloader ไม่ commit
- ตรวจซ้ำ B1/B2 จับได้ 3 จุดที่ scan เดิมพลาด + แก้ minimal + guard ใหม่ 3 tests

## บทเรียนหลัก — scan ความปลอดภัยต้อง cover ทุกชนิดของ "การอ้างไฟล์"

1. **AST walk ต้องใช้ `ast.walk` ไม่ใช่ top-level เท่านั้น** — B1 พลาด
   `scripts/test_bcd_production.py:182` import `scripts.compare_models` **ภายใน function**
   พอดีจุดบอดของ scan ต้นฉบับ (29 ตัว clean + circular 5 ก็จริงแค่ import บนหัวไฟล์)
2. **ความปลอดภัยของการลบไฟล์ต้องดู .sh และ AGENTS.md ด้วย** — compose/Dockerfile
   สะอาดแต่ `deploy-vps.sh` ×2 + `pre-deploy-check.sh` ×2 ยัง exec `smoke-test-ml.py`
   ที่โดนลบ (deploy จริงจะเจอ exit error กลางคำสั่ง) · `AGENTS.md` ยังสั่ง
   `backtest_mtf.py`/`threshold_scan.py` — B2 แก้ CLAUDE.md แล้วแต่พลาด AGENTS.md ไฟล์แฝด
3. **บทเรียนใหญ่สุด — ตัด dead reference ต้องระวัง side effect ที่ guard อื่นนับมันเป็น config จริง**:
   การตัด section [5/5] ออกจาก pre-deploy-check.sh (เพราะอ้างไฟล่ที่ลบ) ทำให้
   `ML_MODEL_DIR="${ML_MODEL_DIR:-...}"` ในบรรทัดนั้นหาย → `test_env_coverage_guard`
   (direction B) มองครอบครัว `ML_MODEL_DIR_{acct}` เป็น dangling ทันที — เพราะ
   `_env_sources()` นับ assignment ใน .sh ทุกตัวเป็น live config source
   · แก้ตามพิธีกรรมของ guard เอง: ALLOWED_OPTIONAL + เหตุผล (fallback chain
   global → data/models/trade_outcome_v4 คือ live truth) — **อย่าเติมบรรทัด dead
   กลับเข้า .sh เพื่อให้ scanner พอใจ = โกหกตัวเอง**
4. **`git diff` ผ่าน rtk ถูก filter — secret scan/grep ต้องรันผ่าน `rtk proxy git diff`**
   เท่านั้น: grep ครั้งแรกได้ 0 เพราะ rtk ย่อ diff จริง ๆ มี 4 จุด (prose บัญชีใน retro) —
   การ scan ความปลอดภัยบน output ที่ถูกย่อ = ผล 0 ที่ปลอม
5. **background Bash default timeout 10 นาที** — full suite 17 นาทีตายเงียบกลางทาง 2 ครั้ง
   ก่อนรู้ตัว (output 0 bytes) — งานยาวต้อง set `timeout:` ทุกครั้ง

## สิ่งที่ encode เป็นกลไก (deterministic before prose)

- `tests/test_repo_reference_guard_causal.py` (3 tests): AST ทุก import ที่ root
  ที่ repo package (รวมใน function) ต้อง resolve / ทุก `scripts/*.py` ที่ .sh exec
  ต้องมีจริง / ทุกคำสั่ง `python scripts/*.py` ใน docs หลักต้องชี้ไฟล์ที่มีจริง
  · RED proof: แดงพอดี 3 ตัว 3 ชั้นก่อนแก้ (AST 1 / shell 4 refs / docs 2) → เขียวหลังแก้
- กฎ B3/B4 ต่อไป: ก่อนลบไฟล์ทุก batch ต้องรัน guard นี้ก่อน commit

## Verification

- guard RED→GREEN · env_coverage RED→GREEN (allowlist พร้อมเหตุผลในไฟล์)
- ชุดคู่ WIP: 123 + 324 passed · ruff สะอาดทุกไฟล์ที่แตะ · secret scan ผ่าน rtk proxy = สะอาด
- grep 49596566 บน 3 work-commits = 0 · vault commit = prose บรรยายผล discover (ข้อมูลเดียวกับ ctrader/README.md ที่ track อยู่)
- full suite: ดู handoff `ψ/outbox/job17_wip_clear_b_recheck_handoff_2026-11-28.md`

## ค้าง/ต่อไป

- Hermes: recreate paper-fetcher (เห็น CTRADER_REFRESH_TOKEN + โค้ด refresh ใหม่) — ห้าม recreate engine ทั้งสาม
- `deploy-vps.sh` SC2029 ×8 หนี้เดิม (นอก scope)
- fetcher refresh bound 2 ครั้ง/poll — แกว่างเมื่อเจอ wire จริง
- `analyze_eras.py` monkeypatch namespace กลางของ `broky.betbracket.events` — B3 ควรยกเข้า live stochastic หรือ isolate
