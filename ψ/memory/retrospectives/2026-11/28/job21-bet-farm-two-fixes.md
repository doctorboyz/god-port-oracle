# Retro — Job 21: bet farm ยังมีชีวิต + Friday no-entry cutoff (28/11/26)

**งาน**: brief "Job 21 (แก้ไข 28/11 บ่าย)" — (A) ไล่ว่า bet_engine ใช้ bridge 5012 ทำอะไร ถ้าไม่กระทบ resolve ให้หยุดพยายามเชื่อม (B) gate no-entry ท้ายวันศุกร์ ก่อนปิด ~60 นาที configurable ต่อ era จากปฏิทิน shared/ ใช้ทั้ง farm engines + bet engine (entry เท่านั้น)

## บทเรียนหลัก

1. **Brief ที่มีตัวเลขสองมุม (ปฏิทิน vs observation) ต้องตัดสินจาก artifact ก่อนเขียนโค้ด** — brief อ้าง "feed ปิดศุกร์ 19:45 UTC" แต่ backfill trendbar cTrader จริง (ศุกร์ 6/13/20 พ.ย.) จบ 21:55 ทุกคืน = ปฏิทิน 22:00 ถูก · ทางออก: ทำ gate ให้ **configurable ต่อ era ตามที่ brief ขอเอง** แล้วสนามบอล brief (19:35 โดนตัด) พิสูจน์ผ่าน knob (`FRIDAY_NO_ENTRY_MINUTES_IC=145`) — โค้ดไม่ต้องเลือกข้าง · ธงค้างเรื่องเวลาปิดจริงยกให้ Hermes ตัดสินบน VPS พร้อมทางออกไม่ต้องแก้โค้ด
2. **"เศษคอนฟิก" ที่เดิมเคยเป็น feature กลายเป็น spam ตอนย้ายที่** — bridge 5012 เคยเป็น tick source จริง (ยุค Exness บน Mac mini, MagicDNS ผ่าน OrbStack) พอ farm ย้าย VPS + feed ย้าย cTrader มันเหลือเป็น warning ทุก cycle · คำตอบไม่ใช่ลบโค้ด tick ทิ้ง แต่ใส่สวิตช์ default-off (`BET_TICK_BRIDGE_ENABLED`) แล้วเก็บ path ที่ควรชี้ไว้ใน handoff — เพราะ tick-precise resolution ยังมีค่าวัน bridge กลับมาได้
3. **ค่าคงที่ default บน class/method ต้องอ่าน env ตอน instance ไม่ใช่ตอน import** — แรกเขียน `enabled: bool = TICK_BRIDGE_ENABLED` (bind ตอน def) → `monkeypatch.setenv` ใน test ไม่มีผล · แก้เป็นอ่าน env ใน `__init__` ต่อ instance

## สิ่งที่ทำงาน

- **pattern gate ของ Job 18 คือแบบที่ควร copy** — วาง gate ใน `run_once` หลัง monitor ก่อนคิด signal, ผูก `_gate_now()` เป็น seam ให้ test freeze, 1 log/episode, ไม่แต้ม rejected_signals (policy skip ≠ rejection) · ทำตามทุกข้อแล้ว test ใหม่เขียนง่ายและไม่ flake
- **กัน flake จาก clock จริง**: ผมเจืองานที่จะเปิด gate default-on บน paper — มันจะทำให้ test ชุดเก่าที่ flip dry_run หลัง init พังเฉพาะตอน suite รันค่ำวันศุกร์ (20:00+ UTC) ทุกสัปดาห์ · ทำตาม Job 18: **live default on, paper opt-in** (`FRIDAY_NO_ENTRY_GATE_PAPER=1`) → suite ไม่ขึ้นกับวันที่รัน
- **กระจายความรู้ผ่าน ALLOWED_OPTIONAL** — knob ใหม่ (FRIDAY_NO_ENTRY_MINUTES/_GATE) ใส่เหตุผลใน test_env_coverage_guard ตั้งแต่แรก ไม่ต้องรอให้ guard ตบหน้า

## รอยเท้า

- RED proof: ปฏิทิน fail ที่ import, bridge แดง 2 ตัวตรงจุด (enabled attr + no-connect)
- **เปลี่ยน default ของพฤติกรรมที่มี suite เก่าอยู่ = ต้องส่อง suite เจ้าของพฤติกรรมเดิมก่อน** — full suite รอบแรก 4 fail ใน `test_bet_tickfeed_causal.py` (ยุค incident 11/11) ที่สร้าง TickFeed() แล้วคาดว่าจะ connect · แก้ด้วย `BET_TICK_BRIDGE_ENABLED=1` ใน fixture + comment ชี้ไป suite ใหม่ที่ pin default-off · รอบสอง 2170 passed เต็ม
- shadow ชื่อ `feed` (TickFeed param vs str จาก gate) — เจอจาก test แล้วแก้ทันที; ชื่อ local ใหม่ใช้ prefix `_fri_` กันซ้ำ
- ruff baseline ตรง HEAD ทุกตัว (งานนี้เพิ่ม 0) · IRON manifest regen แล้ว (128 ไฟล์) · graphify rebuild แล้ว

## ค้าง

- ธงเวลาปิดศุกร์จริงของ era IC (ปฏิทิน 22:00 vs ข้อสังเกต 19:45) — ยกให้ Hermes ใน handoff พร้อม knob ที่ไม่ต้องแก้โค้ด
- ถ้า feed ตายค่ำศุกร์ซ้ำๆ จริง → job ถัดไปคือแก้ fetcher ไม่ใช่ตั้ง cutoff ตอน