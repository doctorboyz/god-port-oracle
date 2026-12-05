# Retro — cTrader sync-loop persistent-loop timeout (job 14, 20/11 บ่าย)

**งาน**: sync facility ผ่าน persistent loop timeout ทุก request/response (probe 10.0s + error ว่าง) — blocker ของ flip DRY_RUN เพราะ equity stamp ต้องมาจาก bridge จริง
**ผลลัพธ์**: fixed + 12 causal tests ใหม่ (8 รอบแรก + 4 รอบ review) + 3 seeder tests ใหม่ · รอบ cross-context review จับ HIGH ได้ก่อน ship (zombie body gate) แล้วแก้ + flip-proof · ไฟล์ ctrader 11 ไฟล์ 274 passed 0 failed · full suite 1993 (เลขจริงหลังรันจบ — ดู handoff §4.1)

## Root cause (พิสูจน์จากโครงสร้าง ไม่ใช่ทาย)

`connect()` ผูก receive pump + transport queue + pending futures กับ **loop ที่รันตัวเอง** — แต่ `ensure_connected_sync` เช็คแค่ `_connected` (ไม่มี concept ว่า connection เป็นของ loop ไหน) → bridge ที่ถูก connect บน throwaway loop (asyncio.run) ตอบ True ทันที แล้ว sync call ส่ง request บน persistent loop แต่ response วนอยู่ใน pump ของ loop เจ้าของเดิม → `wait_for` timeout พอดี `request_timeout` → `str(TimeoutError())` = "" ตรง error ว่างใน container log เป๊ะ · quote/spread ตอบทันทีเพราะอ่าน `_spot` cache จากตอน connect (เย็นค้าง — ตรงอาการ spread 11.0 ที่ engine ใช้)

## บทเรียน

1. **`_connected=True` ไม่ใช่สัญญาที่ใช้ได้ข้าม loop** — asyncio object (task/future/queue) ผูกกับ loop ที่สร้างมัน ใคร track connection state ต้อง track **ownership** (loop) ไปด้วย ไม่ใช่แค่ boolean
2. **mock พลาด lifecycle ครั้งที่ 3** — test เดิม (job 13) connect ทาง `ensure_connected_sync` ล้วนๆ = ทุกอย่างอยู่ persistent loop แล้ว จึงไม่เจอ — test ต้อว pin **สัญญา lifecycle** (connect บน loop A → ตาย → sync บน loop B) ไม่ใช่แค่ method signature
3. **`str(TimeoutError())` = ""** — error message ว่างใน log คือลายนิ้วของ TimeoutError/CancelledError เสมอ — เจอ = รีบดู timing กับเฟรมเดียวกัน (10.0s = request_timeout พอดี)
4. **FakeTransport ต้อง mirror สัญญา reconnect-safe ข้าม loop ของ transport จริง** — queue ผูก loop ที่ first-await ด้วย การ reset ต้องเช็ค stale binding ไม่ใช่ reset ทุกครั้ง (test เดิม push ก่อน connect จะเสีย frame)
5. **ปริศนาแท่งปิดด้วย code path ไม่ใช่การเดา**: sync candles timeout → empty DataFrame → `_fetch_candles_csv()` อ่านจาก `/app/data/xau-data` (mount `/opt/god-port/data/ic1`) — สัญญาณ DRY_RUN ทั้งก้อนคิดจาก CSV static + spread จาก frozen cache = ใช้อ้างอิงไม่ได้
6. **Test ที่ไล่ผ่าน path "ปกติ" ของ bug อาจเป็น tautology โดยไม่รู้ตัว** — test zombie แรกที่เขียน ไล่ผ่าน abandon() จริง แต่ cancel ของ abandon จะได้รับก่อนเฟรมเสมอ → test เขียวทั้งที่ไม่มี gate ก็เขียว = พิสูจน์อะไรไม่ได้เลย · จับได้เพราะไล่ลำดับ event ใน head ก่อนพอใจ · ทางออก: pin gate โดยตรง (spawn zombie ยังมีชีวิต แล้วสลับ transport) + flip-proof (ถอด gate → ต้องแดงพอดี) — flip-proof คือวิธีเดียวที่พิสูจน์ test ไม่ tautology
7. **Identity guard (teardown) กับ body gate คนละเรื่อง** — reviewer อิสระจับ: guard กันแค่ zombie เข้า finally แล้วฆ่า connection ใหม่ แต่ body ของ zombie ยังอ่าน `self._transport` ตอน call ได้ (เขียน socket ใหม่ / claim waiter ผิด ticket ผิด) — ครั้งหน้าที่เขียน guard ให้ถามด้วยว่า "แล้ว body ที่ยังวิ่งอยู่ล่ะ" ไม่ใช่แค่ teardown

## อะไรที่ไม่ทำ (scope)

- จุดที่ 11 (rpyc noise จาก `_check_existing_position`) — non-goal ตาม dispatch
- `ctrader/transport.py`, `metty/`, `broky/`, compose ทุกตัว — IRON รักษาครบ
- token refresh / watchdog era — คิวเดิมของ handoff ก่อน

## สิ่งที่ควรกลายเป็นกฎ

- test ที่ pin sync facility ต้องมีอย่างน้อยหนึ่ง test ที่ connect บน loop ที่ไม่ใช่ persistent loop (มีแล้วใน lifecycle suite — ห้ามลบ)
- test ที่อ้างว่ากัน zombie/gate ต้องผ่าน flip-proof (ถอดสิ่งที่มันกัน → ต้องแดงพอดี) ก่อนถือว่าพิสูจน์แล้ว — ไม่มี flip-proof = อาจเป็น tautology
