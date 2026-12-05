# Retro — IC1 spread gate 30→50 (26-27/11/26)

**งาน**: คุณหมอสั่ง "ปรับ spread gate IC1" หลัง IC1 armed 7 วัน 0 ไม้ (663 reject `spread_too_wide:40>30`) · dispatch จาก Hermes ระบุ knob = `M5_SCALP_SPREAD_MAX` 30→50

## บทเรียนหลัก — dispatch ผิดจุด แต่ goal ถูก

- **Dispatch ตั้งชื่อ knob ผิด**: บอกให้เพิ่ม `M5_SCALP_SPREAD_MAX=50` (scalp path) แต่ rejection จริงมาจาก `SWING_MAX_SPREAD_IC1=30` (swing gate, live_trader.py:991) ที่ compose ตั้งไว้เองตั้งแต่แรก — ทำตามตัวอักษร = no-op สมบูรณ์ census โตต่อ งาน "เสร็จ" ปลอม
- **ที่ช่วย**: ไล่จาก rejection string จริง (`spread_too_wide:{n}>{max}`) กลับไปหา emission point → เจอเลย ไม่ต้องเดา ต่อไปเจอ "ปรับ gate X" ให้ grep rejection reason หา emission point ก่อนเสมอ — ชื่อ knob ใน dispatch เป็นแค่ hypothesis
- **การตัดสินใจ**: ไม่เพิ่ม no-op knob เพื่อ "ทำตาม dispatch" — dead config ที่ไม่มีทางอ่านคือการโกหกคนอ่านถัดไป (สอดคล้องกฎ comment = ที่หลบของ agent) · แจ้งความเบี่ยงเบนใน handoff + commit message ให้ Hermes เปลี่ยนวิธีตรวจ

## สิ่งที่ทำงาน

- Contract pin (`test_champion_knob_matrix`) จับ drift จริง — แดงพอดีจุดเดียวก่อนแก้ test = หลักฐานว่า guard ไม่ใช่เครื่องประดับ
- Per-account knob ใน test ตาม pattern `STRATEGY_ID` แก้ปัญหา "knob matrix เดียว pin ทั้ง IC1+IC2 แต่ห้ามแตะ IC2"
- VPS flow: backup compose → pull → diff อ่านทุกบรรทัด → recreate เฉพาะ service — diff "ต่าง 5 บรรทัด" (1 ค่า + 3 comment) ต้องรายงานตรงๆ ว่าต่างจากที่ dispatch คาด (1 บรรทัด) เพราะเหตุผลเดียวกับ knob ผิด

## รอยเท้า

- census baseline 26/11 23:59 UTC: spread_too_wide:40>30 = 663 · sl_dollar_cap = 22 → เทียบจากตรงนี้
## รอยเท้า

- census คงที่ 663 หลัง fix (0 รายการใหม่) — gate แก้สำเร็จพิสูจน์จาก artifact
- **ไม้แรกของ cTrader era เกิดจากงานนี้** (00:09 UTC 27/11): SELL 0.01 @ 3570.09 SL 3577.63 TP 3561.04 ticket 701632904 fill จริง lot ตรงสูตร — 7 วัน armed 0 ไม้จบลงด้วยการแก้ gate ตัวเดียว
- ระวัง grep log คำว่า "error": `OrderResult(error=None)` ทำให้นับ error ผิด (LOG_ERR=1 ปลอม)
- `sl_dollar_cap` (22 ครั้ง) อาจโดนเรียกบ่อยขึ้นต่อไป — เฝ้าก่อน อย่าเพิ่งขยับ
- IC2 deploy จริงเมื่อไหร่ spec ตอนนี้คือ SWING_MAX_SPREAD_IC2=30 (ตั้งใจ ไม่ใช่ลืม sync)
