# Retro — cTrader trendbar fetch D1 500 ชน timeout (job 15, 20/11 กลางคืน)

**งาน**: `fetch_candles_sync("XAUUSD", "D1", 500)` = 0 rows / 20.2s + "cTrader sync call failed" ทุก cycle — error เดียวที่เหลือใน engine หลัง job 14 ปิด loop-lifecycle
**ผลลัพธ์**: fixed — fetch เปลี่ยนเป็น 3 ชั้น (wide+count / chunked early-stop / budget+clamp) + 13 causal tests (10 แรก + 3 จากรอบ review) + 2 tests เดิมอัปเดตตามกลไกใหม่ · รอบ cross-context review จับ HIGH 1 (budget ไม่ครอบ in-flight request) + MEDIUM 3 แก้ครบ + flip-proof (ถอด fix แดง 11/เขียว 2 ตัวควบคุม · คืน fix เขียว 74) · ชุด ctrader 11 ไฟล์ 297 passed 0 failed

## Root cause (พิสูจน์จาก docs + probe ของ Hermes ไม่ใช่ทาย)

`_fetch_trendbars` เดิมแบ่งหน้าต่างทีละ **1 สัปดาห์/request** เสมอ (ไม่เคยส่ง field `count`) → D1 500 แท่ง = span 500 วัน ≈ **72 requests** × (rate limit 5 req/s = sleep 0.2s + RTT ≈ 0.43s/ชิ้น) ≈ **31s** — แต่ sync wrapper ให้ coroutine ทั้งก้อนแค่ `request_timeout × 2` = **20s** (run_coroutine_sync) → โดนฆ่ากลางทาง ได้ 0 rows

สองสิ่งที่ dispatch เดาผิดและงานนี้แก้ความเข้าใจก่อนแก้โค้ด:
1. **"cap 1 สัปดาห์" ไม่ใช่กฎของ trendbars** — ตัวเลข 604800000 ใน messages.py มาจาก docs ของ **historical tick data** ("impossible to request historical tick data for a period larger than one week") ถูกยืมมาใช้กับ trendbars ตั้งแต่เขียน bridge ครั้งแรก · message reference ของ `ProtoOAGetTrendbarsReq` ระบุแค่ Unix bounds (1970–2038) + field **`count`** ("Limit number of trend bars in response back from toTimestamp") ที่โค้ดไม่เคยส่ง · cap จริงที่ Spotware staff ยืนยันใน forum = **14,000 bars/request** (D1 500 แท่งห่างไกล)
2. **"ประวัติเซิร์ฟเวอร์มี ~130 วัน" น่าจะผิด** — ตัวเลข probe ของ Hermes เอง (ขอ 180 → ได้ 129 แท่ง) = จำนวน trading day เต็ม 180 วันปฏิทินพอดี = ข้อมูลเต็มทั้งหน้าต่าง ไม่ใช่ประวัติตัดที่ 130 วัน → **early-stop อย่างเดียวแก้ไม่ได้** ถ้าประวัติยาวจริง (ต้องไล่ 72 chunk เท่าเดิม) — งานนี้เลยต้องใช้ wide+count เป็นชั้นหลัก ไม่ใช่ early-stop ชั้นเดียวตาม dispatch เสนอ

## Fix (3 ชั้น — ครอบทุกพฤติกรรม server ที่เป็นไปได้)

1. **ชั้นหลัก: wide window + count ใน request เดียว** — span เต็งตาม `count × period`, `count` = จำนวนที่เหลือ, ไล่ page ย้อนหลังด้วย `hasMore` (to = oldest−1ms, exclusive กันนับแท่งชายขอบซ้ำ) → D1 500 = **1 request ~0.4s** แทน 31s
2. **ชั้นสำรอง: chunked รายสัปดาห์ + early-stop** — เมื่อ request แรกตอบ error (backend ที่ยังบังคับ span cap): กลับไปใช้กลไกเดิม + หยุดทันทีที่เจอ 2 chunk ว่างติดกัน (TRENDBAR_EMPTY_WINDOW_LIMIT) = จุดเริ่มประวัติ · **latch `_trendbar_wide_rejected`** จน reconnect — ไม่เสีย request ตายทุก fetch
3. **ชั้นกันโคตร: budget** — `trendbar_fetch_budget` (config, default 15s < 20s sync budget) ประวัติยาวเกินงบ → คืนแท่งใหม่ล่าสุดบางส่วนแทนโดน timeout ฆ่าได้ 0 rows

หมายเหตุ: `_await_response` ปล่อย `OA_ERROR_RES` ผ่านมาเป็น payload ไม่ raise (ตรวจ type filter) — wide path ต้องตรวจ error payload เอง ไม่งั้นจะเข้าใจผิดว่า "ไม่มีข้อมูล" แทนที่จะ fallback

## บทเรียน

1. **ค่าคงที่ที่มาจาก docs ต้องอ้างต้นทางให้ตรงชนิด** — 604800000 ของ tick ถูกใช้กับ trendbars มาตั้งแต่วันแรก โดยมี test pin ค่าตัวเลข (ผ่าน ไม่เคยถามว่า "กติกานี้ใช้กับ message นี้จริงเหรอ") — test pin ค่าคงที่ไม่ป้องกันค่าผิดงานตั้งแต่ต้น
2. **ตรวจสมมติฐานของ dispatch ก่อน implement ตาม** — ถ้าเชื่อ "ประวัติ ~130 วัน" แล้วทำแค่ early-stop ตามทางเลือก 1 งานจะพังเหมือนเดิมบนเซิร์ฟเวอร์จริง (72 chunk ยังต้องไล่) — ตัวเลขใน evidence เอง (180→129 = trading days เต็มหน้าต่าง) หักล้างข้อสรุปของ dispatch · ทางออกคือดีไซน์ที่ครอบทั้งสองกรณี
3. **อ่าน .proto ให้ครบทุก field ก่อนออกแบบ pagination** — field `count` นั่งอยู่ใน `ProtoOAGetTrendbarsReq` มาตลอดและออกแบบมาเพื่อเรื่องนี้เป๊ะ ("back from toTimestamp") — การ chunk ด้วยเวลาเป็นการเลือกวิธีที่แพงกว่าโดยไม่จำเป็น
4. **Timeout ที่ครอบ coroutine ทั้งก้อน (20s) กับ per-request timeout (10s) คนละชั้น** — fetch ที่ประกอบจากหลาย request ต้องมี **budget ของตัวเอง** ต่ำกว่า deadline ภายนอก เพื่อคืน partial อย่างมีเกียรติแทนโดนฆ่าได้ 0
5. **Mock ที่ scripted แบบ list ไม่จำลอง semantics ของ server** — tests เดิมตอบตามลำดับไม่สน window/count เลยพิสูจน์ได้แค่ "เรียกถูก type" — stateful fake ที่ implement จริง (filter window + ใช้ count + hasMore) พึ่งจะจับได้ว่า 1 request เอาข้อมูลครบหรือไม่

## รอบ cross-context review (จับได้ก่อน ship — แก้ครบ + flip-proof)

Reviewer อิสระ (ไม่มี context ของคนแก้) ยืนยันแกนหลัก (wide+count / cursor / latch lifecycle / liveness / ไม่มี tautology ใน RED 8+2) แล้วจับ **HIGH 1 + MEDIUM 3**:

1. **H1 — budget ไม่ครอบ request ที่กำลังบินอยู่**: เช็คแค่ระหว่าง requests แต่ request ท้ายๆ รอได้เต็ม `request_timeout` 10s → worst case ~25.2s > sync deadline 20s = กลับไปเป็น bug เดิม (โดนฆ่าได้ 0 rows) · แก้: **per-request timeout clamp ตามงบคงเหลือ** (`_trendbar_page_timeout`) — request เขียวแดงพอดี (แดงที่ elapsed ~4s ใน mock)
2. **M2 — latch ตีความ timeout ธรรมดาเป็น "ปฏิเสธ span"**: hiccup ครั้งเดียว = degrade ทุก fetch หลังจากนั้นไปใช้ chunked ช้าตลอด connection · แก้: latch เฉพาะ `CTraderApiError` (server ปฏิเสธจริง) · timeout = transient ลองใหม่ fetch หน้า
3. **M4 — chunked hasMore cursor inclusive** (ของเดิม): นับแท่งชายขอบซ้ำทุก page → `len(bars)` โตเกินจริง → จบ walk ก่อนได้แท่ง unique ครบ · แก้: `oldest − 1ms` เหมือน wide path
4. **ค้นพบระหว่างแก้ M2**: dead code ของเราเอง — ทั้งเราและ reviewer เข้าใจผิดว่า `OA_ERROR_RES` มาถึง fetch path เป็น payload (อ่านแค่ type filter ใน `_await_response`) แต่จริงๆ receive loop แปลงเป็น `CTraderApiError` exception ตั้งแต่ใน future (bridge.py `_handle_message`) → ลบ branch ตายออก และแยกชนิด exception เป็นกลไก latch แทน

## บทเรียน (เพิ่มจากรอบ review)

6. **"budget" ที่เช็คแค่ระหว่าง steps ไม่ใช่ budget จริง** — request ที่กำลังบินอยู่ต้องโดน clamp ตามเวลาคงเหลือด้วย ไม่งั้น worst case = budget + per-request timeout ทะลุ deadline ภายนอกเหมือนเดิม
7. **override method ของ fake ต้องรักษา contract ของ parent ให้ครบ** — `TrendbarServerTransport._next_reply` ทับการเช็ค `no_reply` ของ FakeTransport → test H1 แดงเพราะเหตุผลผิด + test M2 เขียวหลอกๆ = tautology รูปแบบใหม่ · จับได้เพราะเทียน "แดง/เขียวกับเหตุผลที่คาดไว้" ไม่ใช่แค่สี (ถ้าเชื่อสีอย่างเดียว รอบ review คงส่ง H1-M2 ที่พิสูจน์ไม่ได้เลยไปให้ Hermes)
8. **อ่าน type filter อย่างเดียวไม่พอ — ต้องไล่ดูว่า future ถูก resolve ยังไง** — `_await_response` ดูเหมือนปล่อย error payload ผ่าน แต่ `_handle_message` แปลงเป็น exception ก่อน · reviewer อิสระยังอ่านพลาดจุดนี้เหมือนกัน (claim "verified" ผิด) — การ verify คำสัญญาของ exception path ต้องดูจุด set_exception จริง

## อะไรที่ไม่ทำ (scope)

- silent truncation gap-detection (forum 2020: span ใหญ่เกิน 14k bars โดยตัดเงียบไม่มี hasMore) — D1 500 ≪ 14k ไม่เกี่ยว · **แต่ reviewer จับว่า paper-fetcher seed M5 ขอ 15,000 แท่ง** เกิน threshold นี้ (กระทบความลึก seed ของฟาร์ม ~7% ถ้าพฤติกรรม 2020 ยังจริงบน IC) — ธงให้ Hermes ตรวจใน wire probe ก่อนเชื่อผล seed · แกะ fetcher เองไม่ได้ (IRON ห้ามแตะ)
- คอมเมนต์เก่าใน `paper_feed_fetcher.py` ("bridge แบ่ง chunk 1 สัปดาห์เอง") ตอนนี้ไม่จริงแล้ว — IRON ห้ามแตะ ธงให้ job ที่ได้สิทธิ์แตะ fetcher
- `ctrader/engine_adapter.py` · `metty/` `broky/` `shared/` · compose ทุกตัว · `oracle_runner.py` · `farm_variants.yml` · `kill_switch.py` · `paper_feed_fetcher.py` · ชุด Dukascopy — IRON รักษาครบ ไม่แตะแม้บรรทัด
- จุดที่ 11 rpyc noise · token refresh · watchdog era IC — คิวเดิมของ handoff ก่อน

## สิ่งที่ควรกลายเป็นกฎ

- การอ่าน docs มาเป็นค่าคงที่ (rate limit / window cap / bar limit) ต้องอ้างชื่อ message ตรงๆ ใน comment — "from proto docs" กว้างไป, "tick data cap" กันการยืมข้ามชนิด
- fetch แบบ multi-request ที่วิ่งใต้ sync wrapper ต้องมี budget ของตัวเองใน config — ห้ามปล่อยให้ deadline ภายนอกเป็นตัวตัดสินเพียงตัวเดียว
