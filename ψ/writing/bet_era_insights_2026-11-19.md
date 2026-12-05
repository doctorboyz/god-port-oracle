---
date: 2026-11-20
type: insight-final
task: Dukascopy multi-era bet study (verdict material — supersede ร่าง 19/11 กลางวัน)
status: final — ตรงผล 10-draw baselines
---

# Insight จบงาน: ตารางรายยุค 23.5 ปี (แก้ไขจากร่างกลางวัน)

> ร่างก่อนหน้า (19/11 หัวไฟเดียวกัน) สรุปจาก baseline 1 seed ว่า "BET-RF
> ชนะ random 7/8 ยุค" — **ถูกล้มด้วยข้อมูลเดียวกันเมื่อเฉลี่ย 10 draws**
> (±σ ที่ n เล็กกว้างถึง $6-9/ไม้) ห้ามใช้ข้อสรุปร่างเก่า

## ตัวเลขตัดสิน (ทางการใน ψ/outbox/bet_dukascopy_multiera_2026-11-19.md)

1. **ไม่มีสูตรไหนมี entry edge > 2σ แม้ยุคเดียว ใน 10 ยุค**
   - CHAMP: WR ห่าง random-anywhere ≤0.5pp ทุกยุค = 0/10
   - BET-RF: สูงสุด +1.5σ (2024-26) = 0/10
   - BET-SF: 0/10
2. **ยุคเดียวที่ E สัมบูรณ์บวก = 2012-15_bear** (ทอง -38%) และ random
   ในยุคนั้นก็บวกแทบเท่ากัน → กำไรเป็นของ drift ลง+ฝั่ง SELL ไม่ใช่
   การเลือกจังหวะ — สอดคล้องปรัชญา trend-following ของ repo
3. **รอยเดียวที่ edge จริง = หน้าต่าง calibration ของสูตรเอง**: BET-RF บน
   หน้าต่าง MC (2025-10→2026-11) E +$19.92 (Exness) / +$22.00 (Dukascopy)
   vs random +$3.9/+$6.1 — edge ~+$16 ≈ 2-4σ **ในหน้าต่างนั้นแต่เป็น
   in-sample** — ออกจากหน้าต่าง edge จางเป็น 1.5σ และ 0 ใน 9 ยุคที่เหลือ
   = ลายเซ็น overfitting คลาสสิก
4. **MC +$19.92 ตอบแล้ว: era luck ของหน้าต่างจูนสูตร** — ข้อสงสัยเดิม
   (random +$17.60 ≈ BET-RF) ถูกตอบยืนยันข้าม 23.5 ปี

## ข้อเสนอต่อ live (BET-RF/SF ที่รอ paper)

1. ค่าคาดหวัง out-of-sample ใน regime ขาขึ้น ≈ ศูนย์ถึงติดลบ — อย่าคาด
   ตามเลข MC
2. live paper = test ตัดสินจริง: เทียบกับ null "ไม่มี edge" ตรงๆ หลายเดือน
   — ถ้า ≈ random = ยืนยัน overfitting → ถอด
3. ถ้าจะ SELL จริง: เข้าเฉพาะ regime ลง (d1_structure bear) — regime
   filter มีโอกาสให้ผลมากกว่าแตะสัญญาณเข้า
4. CHAMP/P22 ที่ live อยู่: กำไรที่เห็นคือ era rent ของ regime ปัจจุบัน —
   regime พลิก = อย่ารอ drawdown สอน
