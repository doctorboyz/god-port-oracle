---
date: 2026-12-06
task: ปลดล็อกคิว repo (dispatch 5/12) — เก็บ WIP Job 22 + ปิดหาง cull P11/P16
origin: Hermes (invest scope) 5/12/2026 · คุณหมออนุมัติ 3 ข้อผ่าน Telegram
status: จบ 6/12 — f537db2 (โดย session ขนาน, session นี้ยืนยันแบบอิสระ) + vault commit
---

# Retro — Job 22 verify-side + ปิดหาง cull (6/12/26)

## อะไรเปลี่ยน

- ตรวจคิวจริงก่อนทำ: 3 ใน 4 phase ของ dispatch 5/12 จบไปแล้ว (hardening 74b0b0d วัน 28/11 · market-hours gate c36cede · cull variants 140e8a6) — เหลือจริง: ปิดหาง cull (manifest แดง + contract test เก่า) กับ trailing fix (Job 22)
- ระหว่างรัน full suite เพื่อ commit Job 22 WIP — **session ขนาน (เจ้าของงาน) commit ไปเองเป็น f537db2 เมื่อ 02:11:01** ครบทั้ง Job 22 และปิดหาง cull ใน commit เดียว
- session นี้เปลี่ยนบทบาทเป็น verify-side ยืนยัน f537db2 แบบอิสระ (ไม่แชร์ assumption กับคนเขียน) — ผลตรงกับ claim ใน commit message ทุกข้อ

## บทเรียนหลัก — dispatch คิวบน working tree ที่มีหลาย session

1. **คิวที่สั่ง "commit ของที่ค้าง" เน่าเร็ว** — dispatch 5/12 พูดถึง hardening 23/11 ว่า "ยัง uncommitted" แต่จริงๆ ถูก commit ไปตั้งแต่ 28/11 (Job 17) — **ข้อแรกของงานคิวคือ verify สถานะคิวด้วย git log ไม่ใช่เชื่อ dispatch** ประหยัดเวลาไปทั้ง phase
2. **ตรวจว่า "ใครกำลังเขียนไฟล์นี้" ก่อนจะ claim งาน WIP** — สัญญาณ: mtime ใหม่กว่า session ของตัวเอง + diff โตขึ้นระหว่างอ่าน (+80 → +107) — ถ้าเจอ อย่าแข่ง commit เปลี่ยนเป็น verify-side (บทเรียนข้อ 1 ของ Job 17 "parallelize only after trust" ใช้ได้กับคนด้วยกันเอง)
3. **Cross-verification มีค่าจริงเมื่ออิสระ** — flip proof 4 จุด + manifest RED + suite 2200 ที่ session นี้รันเอง ยืนยัน claim ของ session นั้นได้ทุกข้อโดยไม่ต้องเชื่อ prose ของกัน (รูปแบบเดียวกับที่ Hermes ตรวจงาน: รันใหม่เอง)
4. **`git stash push` บน pathspec ที่สะอาด = no-op เงียบ** — rtk ตอบ "ok stash push" แต่ไม่มี stash ถูกสร้าง (จริงๆ คือ "No local changes to save") — เช็ค `git stash list` ทุกครั้งหลัง push ก่อนเชื่อว่าเก็บแล้ว
5. **สิ่งที่ rtk proxy ทำไม่ได้: redirect raw diff ลงไฟล์** (0 bytes) — งานที่ต้องการ patch จริง (git apply --cached) ต้องหลีกเลี่ยง route นี้ ใช้วิธี edit-file ชั่วคราวแทน

## หลักฐานจากการรันจริง

- Full suite **2200 passed · 0 failed · 2 skipped · EXIT=0 · 1022.15s** (baseline 2170 → +30 = test ใหม่พอดี)
- flip proof A/B/C/D: 8/4/5/2 แดงพอดีจุด · controls เขียวทุกจุด
- manifest RED ก่อน WIP แดงพอดี 2 ไฟล์ (farm_variants + live_trader)
- ruff 9 = baseline เป๊ะ เพิ่ม 0 · secret scan 0 · บช. real ใน diff = 0 · ไม่ deploy/ssh/container ใดๆ

## อะไรค้าง (ฝาก Hermes)

- **push f537db2 + vault commit ขึ้น mr-bet-bcd** — origin ตามอยู่ 1 ตอนตรวจ (session นั้น commit แล้วไม่ทัน push)
- deploy Job 22 = recreate oracle-engine-ic1 อย่างเดียว เมื่อ Spotware กลับ
- regenerate paper-farm compose: ยังมี P11/P16 ใน ACCOUNTS ขัด kill ที่อนุมัติ — ต้อง port CTRADER_* เข้า generator ก่อน (ธงเดิม 23/11)
- IC2=P33 คิวถัดไปตาม GATE

## Vault commit ของ session นี้

- retros ค้าง 19-28/11 (19/ dukascopy · 20/ ×4 · 23/ ×2 · 27/ · 28/ ×3) + ψ/writing/ + handoff `ψ/outbox/job22_wip_clear_handoff_2026-12-06.md` + ไฟล์นี้ — โค้ดใน vault commit = 0 บรรทัด
