# Báo cáo Day 25: SRE cho dịch vụ LLM

Họ tên: Hoang Quoc Anh · MSSV: 2A202603707 · Máy đo (CPU, số lõi, OS, Python): AMD Ryzen 9 7945HX (16 lõi vật lý, 32 luồng), Windows 11 Home 64-bit (10.0.26300), Python 3.13.4.

Mọi số liệu dẫn kèm đường dẫn tệp trong `results/`.

## Phần A: SLI, SLO và baseline

**A1. SLI và SLO.** Với availability, SLI là số request HTTP 200 chia cho tổng số request, với SLO ít nhất 99% trong 30 ngày. Với latency, SLI là tỷ lệ request thành công có TTFT ≤ 800 ms, theo dõi qua mục tiêu TTFT p95 ≤ 800 ms. TTFT đo thời gian từ khi gateway nhận request đến token đầu, nên chịu tác động của xếp hàng và retry. TPOT đo thời gian trung bình giữa các token sau token đầu, phản ánh tốc độ sinh phần còn lại. Một request có thể bắt đầu trả lời nhanh rồi sinh chậm, nên theo dõi hai số riêng giúp xác định đoạn chậm. Harness còn ghi `good_rate`, lấy số request vừa HTTP 200 vừa đạt ngưỡng TTFT chia cho tổng số request.

Trong baseline starter lưu tại `results/before/baseline.json`, 137/137 request thành công và đạt ngưỡng TTFT, nên `success_rate` và `good_rate` đều là 100%. TTFT p50/p95/p99 lần lượt là 131,1 / 184,1 / 276,2 ms. TPOT p50/p95 là 8,35 / 8,40 ms/token. Đối chiếu `results/before/baseline.requests.jsonl` với `results/before/baseline.spans.jsonl` ghép được 137/137 bản ghi qua `correlation_id` và `trace_id`. Ví dụ, request `000001-608099f6` có HTTP 200, TTFT 152,6 ms và span `chat main-large` ở trạng thái `OK`.

**A2. Tính lại p95.** Lọc request HTTP 200 có `ttft_ms`, sắp xếp tăng dần rồi lấy phần tử ở chỉ số `min(n - 1, int(0.95 * n))` tính từ 0. Với `n = 137`, chỉ số là 130, tức phần tử thứ 131.

| Nguồn request log | Số mẫu | p95 tự tính | p95 trong JSON cùng lượt |
|---|---:|---:|---:|
| `results/baseline.requests.jsonl` | 137 | 188,4 ms | 188,4 ms (`results/baseline.json`) |
| `results/before/baseline.requests.jsonl` | 137 | 184,1 ms | 184,1 ms (`results/before/baseline.json`) |

**A3. Error budget.** Cửa sổ 30 ngày có `30 × 24 × 60 = 43.200` phút. Với SLO 99%, budget lỗi là 1%, tương đương `43.200 × 0,01 = 432` phút nếu tải đều và mọi request trong các phút đó đều lỗi. Ở 300 request/phút, tổng lưu lượng là `43.200 × 300 = 12.960.000` request và budget là `12.960.000 × 0,01 = 129.600` request lỗi.

## Phần B: Resilience dưới chaos

**B1. Đo trước và sau từng thay đổi.** Mỗi ô ghi tỷ lệ thành công, p95 TTFT (ms) và amplification (lượt gọi provider trên mỗi request).

| Thay đổi và tệp đo | errors | outage | ratelimit |
|---|---|---|---|
| Starter (`results/before/chaos.json`) | 76,81% / 163,3 / 1,000 | 0% / n/a / 1,000 | 85,19% / 192,9 / 1,000 |
| Phân loại status (`results/cp2-01-retryable/chaos.json`) | 76,81% / 166,0 / 1,000 | 0% / n/a / 1,000 | 85,19% / 189,6 / 1,000 |
| Thêm backoff và jitter (`results/cp2-02-backoff/chaos.json`) | 76,81% / 155,6 / 1,000 | 0% / n/a / 1,000 | 85,19% / 186,1 / 1,000 |
| Hai lần thử mỗi model (`results/cp2-03-attempts/chaos.json`) | 94,20% / 189,5 / 1,232 | 0% / n/a / 2,000 | 88,89% / 1.111,1 / 1,173 |
| Bật circuit breaker (`results/cp2-04-breaker/chaos.json`) | 94,20% / 209,1 / 1,232 | 0% / n/a / 0,203 | 87,65% / 351,5 / 1,160 |
| Bật fallback, còn retry 429 (`results/cp2-05-fallback/chaos.json`) | 100% / 170,7 / 1,290 | 100% / 101,0 / 1,203 | 88,89% / 1.104,8 / 1,309 |
| Policy CP2, bỏ retry 429 (`results/cp2-06-no-429/chaos.json`) | 100% / 170,9 / 1,290 | 100% / 96,1 / 1,203 | 85,19% / 171,1 / 1,074 |

Hai thay đổi đầu chưa có lần retry để tác động vì mỗi model vẫn chỉ được gọi một lần. Lần thử thứ hai nâng success của `errors` từ 76,81% lên 94,20%, nhưng nhân đôi số lượt gọi trong `outage`. Breaker riêng cho mỗi model mở sau 5 lần gọi thất bại liên tiếp, đợi 2 giây rồi cho một probe. Probe thành công đóng mạch, thất bại mở lại. Trong `outage`, breaker giảm số lượt gọi provider từ 138 xuống 14 trước khi có fallback. Khi bật `fallback-small`, cả 69 request `outage` thành công qua model này. Bản CP2 đạt hai ngưỡng success và giữ amplification dưới 1,6 ở cả `errors` và `outage`.

**B2. Lỗi đáng retry.** Policy retry 502, 503 và 504 vì lỗi upstream, quá tải và timeout có thể hết ở lần gọi kế tiếp. Mỗi model có tối đa hai lần thử. Backoff dùng full jitter với cửa sổ tăng theo cấp số nhân, bắt đầu ở 40 ms và giới hạn ở 200 ms, để giãn các lần retry đồng thời. Lặp lại request 400 giữ nguyên lỗi đầu vào, còn 401 cần sửa thông tin xác thực. Retry các lỗi đó chỉ tăng tải và độ trễ. Với 429, quyết định dựa vào phép đo B3.

**B3. Đánh đổi ở `ratelimit`.** Khi cho retry 429 và chờ ít nhất theo `Retry-After`, số request thành công là 72/81 (88,89%), nhưng p95 TTFT lên 1.104,8 ms và chỉ 67/81 request (82,72%) vừa thành công vừa đạt ngưỡng TTFT. Khi bỏ retry 429 trên cùng model, còn 69/81 request thành công (85,19%) và cả 69 đều trong ngưỡng. p95 giảm còn 171,1 ms và số lượt gọi provider giảm từ 106 còn 87. Với mục tiêu phục vụ trong 800 ms, tôi chọn phương án thứ hai. Fallback vẫn có thể được gọi theo luồng gateway, nhưng hai model dùng chung quota theo key nên đổi model không tạo thêm quota. Số đo lấy từ `results/cp2-05-fallback/chaos.json` và `results/cp2-06-no-429/chaos.json`.

## Phần C: Công bằng giữa tenant và load shedding

**C1. Chọn quota và burst.** Thời gian xử lý trung bình của 137 request thành công, một lần gọi `main-large`, là 393,28 ms trong `results/before/baseline.requests.jsonl`. Dùng `total_ms` làm xấp xỉ thời gian giữ slot, 6 slot cung cấp khoảng `6 / 0,39328 = 15,26 req/s`. Chọn 9,5 req/s mỗi tenant để tải đều của một tenant bị giới hạn cộng với 5 req/s của `shop` vào khoảng 14,5 req/s, đồng thời chừa chỗ cho baseline danh định 8 req/s. Burst 12 tương đương khoảng 1,26 giây refill, đủ để hấp thụ các cụm request ngắn. Lượt kiểm tra lại baseline nhận đủ 137/137 request với p95 174,7 ms (`results/cp3-baseline/baseline.json`). Mỗi bucket refill bằng đồng hồ monotonic, giới hạn ở 12 token và cập nhật dưới lock.

**C2. Bucket và 503 sớm.** Bảng ghi tỷ lệ request vừa thành công vừa trong ngưỡng TTFT, kèm p95 TTFT của request thành công.

| Lượt đo | `shop` good rate / p95 | `noisy` good rate / p95 |
|---|---|---|
| Starter (`results/before/fairness.json`) | 11,11% / 9.870,1 ms | 5,25% / 9.847,0 ms |
| Policy CP2 (`results/cp3-before/fairness.json`) | 11,11% / 9.583,6 ms | 6,89% / 9.349,4 ms |
| Chỉ thêm bucket (`results/cp3-bucket/fairness.json`) | 100% / 759,5 ms | 34,10% / 728,4 ms |
| Thêm shedding (`results/cp3-shed/fairness.json`) | 94,44% / 362,4 ms | 33,44% / 458,8 ms |

Bucket trả 199 lỗi 429 với `reason=tenant_rate_limit` cho `noisy`, nên đợt spam 30 req/s chiếm ít chỗ trong hàng đợi. Chọn cắt tải từ 12 request đang xử lý để giới hạn số request chờ vào khoảng một lượt phục vụ nữa của 6 slot chính. Với ngưỡng đó, 2 request của `shop` và 4 của `noisy` nhận 503 tại gateway trước khi gọi provider. Các dòng `reason=shed` đều ghi `attempts=0` và `total_ms=0,0` theo độ phân giải log (`results/cp3-shed/fairness.requests.jsonl`). So với chỉ dùng bucket, shedding đánh đổi 2/36 request `shop` lấy p95 giảm từ 759,5 xuống 362,4 ms. 34/36 request `shop` vẫn thành công trong ngưỡng, vượt mức 90% của checkpoint.

**C3. Quota khi scale gateway.** Với ba replica giữ bucket trong RAM riêng, cùng một tenant có thể tiêu thụ đến ba lần tốc độ và burst cấu hình nếu gửi qua cả ba. Dùng một bucket Redis theo tenant và cập nhật thời điểm, refill, kiểm tra, trừ quota trong cùng một script Lua nguyên tử. Với LLM, tính quota theo token thay vì đếm request. Đếm token đầu vào, dự trù token đầu ra theo giới hạn sinh khi nhận request và đối soát với số token thực tế khi kết thúc.

## Phần D: Capacity, đầu gối, Little's law

**D1. Goodput và đầu gối.** Tải open-loop phát request theo lịch Poisson dù request trước còn chờ. Bảng lấy từ `results/before/ramp.csv` và `results/cp4-ramp/ramp.csv`. Goodput là số request thành công trong ngưỡng TTFT chia cho 6 giây phát tải của từng bậc.

| Tải đặt (req/s) | Goodput starter (req/s) | Goodput CP4 (req/s) | p95 TTFT starter (ms) | p95 TTFT CP4 (ms) |
|---:|---:|---:|---:|---:|
| 4 | 3,50 | 3,50 | 163,1 | 153,6 |
| 8 | 6,33 | 6,33 | 194,4 | 185,7 |
| 12 | 11,83 | 11,83 | 388,7 | 388,1 |
| 16 | 17,50 | 16,83 | 707,0 | 459,9 |
| 20 | 8,17 | 16,33 | 1.416,9 | 492,7 |
| 24 | 8,17 | 16,67 | 2.982,6 | 519,2 |
| 28 | 3,17 | 17,00 | 5.007,4 | 510,3 |

Starter đạt đỉnh goodput ở bậc 16 rồi sụp từ bậc 20. Sau CP3, goodput bắt đầu đi ngang từ bậc 16 và giữ trong khoảng 16,33–17,00 req/s tới hết dải đo. `first_step_below_slo_rps` chuyển từ 20 xuống 16 vì harness đánh dấu ngay khi `good_rate` dưới 99%. Ở bậc 16, 101/105 request thành công và đều trong ngưỡng TTFT. Cắt tải xuất hiện sớm hơn, đổi lại tại bậc 28 goodput đạt **17,00 / 17,00 = 100%** đỉnh, vượt ngưỡng 80%. Các bậc và đỉnh được ghi trong `results/before/ramp_meta.json` và `results/cp4-ramp/ramp_meta.json`.

**D2. Kiểm định luật Little.** Lấy trung bình `total_ms` của 137 request HTTP 200 qua `main-large`, một lần gọi và 32 token đầu ra, trong `results/cp3-baseline/baseline.requests.jsonl`. Được `W ≈ 0,38960 s` làm xấp xỉ thời gian giữ slot. Với 6 slot, `λ ≈ 6 / 0,38960 = 15,40 req/s`. Ở bậc 12, goodput 11,83 req/s cho `L ≈ 11,83 × 0,38960 = 4,61` request đang phục vụ, dưới 6 slot. Đỉnh đo được 17,00 req/s cao hơn ước lượng trạng thái ổn định. `total_ms` còn gồm overhead gateway và chờ slot, trong khi harness tính cả request phát trong cửa sổ 6 giây và hoàn tất sau khi ngừng phát.

**D3. Sizing cho 60 req/s.** Bậc 12 req/s là bậc cao nhất của policy còn đạt cả availability và TTFT, với 71/71 request thành công, p95 388,1 ms và goodput 11,83 req/s (`results/cp4-ramp/ramp.csv`). Dùng 11,83 req/s làm mức đã quan sát được cho mỗi cặp gateway–provider. Cần `ceil(60 / 11,83) = 6` provider, ghép 1:1 với **6 gateway**. Giả định phân tải đều, mỗi cặp nhận trung bình 10 req/s, phân bố tenant và kích thước request tương tự lab, mỗi provider có riêng 6 slot và gateway cùng cặp đủ công suất như khi đo.

## Phần E: Cảnh báo, runbook, postmortem

**E1. Ngưỡng và phần budget bị tiêu.** Với availability 99%, burn rate bằng tỷ lệ request lỗi trong cửa sổ chia cho 0,01. Rule bắn khi burn rate **cả hai cửa sổ** đều vượt ngưỡng. Cửa sổ dài cần đủ lỗi để vượt qua các spike ngắn. Cửa sổ ngắn xác nhận tốc độ cháy budget vẫn cao ở thời điểm đánh giá. Với tải đều, phần budget 30 ngày đã dùng tại ngưỡng bằng `burn rate × số phút cửa sổ dài / 43.200`.

| Rule | Cửa sổ dài / ngắn | Burn rate | Phần budget tại ngưỡng |
|---|---:|---:|---:|
| `page-fast` | 60 / 5 phút | 14,4 | 14,4 × 60 / 43.200 = **2%** |
| `page-slow` | 360 / 30 phút | 6 | 6 × 360 / 43.200 = **5%** |
| `ticket-chronic` | 4.320 / 360 phút | 1 | 1 × 4.320 / 43.200 = **10%** |

Replay 30 ngày page `fast_burn` sau 34 phút và `slow_burn` sau 273 phút. `chronic` chỉ tạo ticket sau 2.200 phút, `blip` không kích hoạt page và `noise_pages` bằng 0. Phần budget tiêu thực tế trong replay tính theo số request, với tải ngày và đêm khác nhau. Nguồn số liệu là `results/alerts.json`.

**E2. Runbook cho `page-fast`.**

1. **Nhận page.** SRE trực xác nhận cả hai cửa sổ 60 phút và 5 phút đều có burn rate trên 14,4. Ghi thời điểm, số request, tỷ lệ lỗi, p95 TTFT và tenant bị ảnh hưởng. Mở dòng sự cố để cập nhật các quyết định và kết quả.
2. **Khoanh vùng.** Trên dashboard, xem tỷ lệ lỗi, lưu lượng, goodput và TTFT theo tenant và model. Trong log, lọc `status`, `reason`, `tenant`, `model`, `fallback`, `attempts` và `ttft_ms`. Dùng `correlation_id` để tìm span và đọc `gen_ai.request.model` khi request lỗi chưa có model phản hồi. Phân biệt `tenant_rate_limit`, `shed`, `breaker_open` và lỗi upstream. Kiểm tra số lượt gọi provider trên mỗi request để phát hiện retry khuếch đại tải.
3. **Giảm thiểu theo tín hiệu.** Nếu lỗi tập trung ở model chính, xác minh model dự phòng khỏe rồi ưu tiên luồng fallback, giữ breaker bảo vệ model chính. Bài diễn tập outage đã chuyển thành công 69/69 request sang fallback (`results/cp2-06-no-429/chaos.json`). Nếu tải tập trung vào tenant ồn, siết bucket của tenant đó và giảm tải batch. Nếu provider báo 429 trên nhiều tenant, giảm tải tới provider và kiểm tra quota theo key. Sau mỗi thay đổi, đo lại burn rate cửa sổ ngắn, success rate, TTFT và amplification.
4. **Escalate.** Gọi đội provider ngay nếu cả hai model lỗi hoặc quota upstream không đủ cho tải thiết yếu. Gọi người phụ trách gateway nếu đã giảm thiểu 10 phút mà cửa sổ ngắn vẫn trên 14,4 hoặc lỗi tiếp tục lan sang tenant khác.
5. **Đóng page.** Xác nhận page đã tự tắt và hai cửa sổ 5 phút liên tiếp có lưu lượng, success rate ít nhất 99% và TTFT p95 không quá 800 ms. Giảm dần biện pháp tạm thời, theo dõi lỗi quay lại và ghi thời điểm, budget đã tiêu, hành động hiệu quả vào ticket sự cố.

**E3. Postmortem `fast_burn`.** Trong replay, sự cố kéo dài **60 phút**, với tỷ lệ lỗi mô phỏng đặt ở **25%**. Lượng lỗi vượt nền tiêu **4,66% error budget 30 ngày** (`budget_consumed = 0,0466`). Nguồn số liệu là `results/alerts.json`.

| Phút mô phỏng | Diễn biến |
|---:|---|
| 7.800 | Bắt đầu khoảng lỗi cao. |
| 7.834 | `page-fast` phát cảnh báo, 34 phút sau khi sự cố bắt đầu. |
| 7.860 | Kết thúc khoảng bơm lỗi và trở về mức nền của kịch bản. |

**Nguyên nhân giả định.** Model chính quá tải trong thời gian kéo dài, khiến lỗi upstream vượt khả năng phục hồi bằng retry. Để kiểm chứng, so số slot bận, hàng đợi, 503/504 và amplification trong cùng khoảng thời gian với đường nền.

**Điều làm tốt và cần cải thiện.** Cặp cửa sổ bắt được đợt lỗi kéo dài và lọc được blip ngắn. Từ lúc lỗi bắt đầu đến lúc page mất 34 phút. Cần giảm thời gian xác định model và tenant ảnh hưởng ngay sau khi nhận page.

| Chủ sở hữu | Hành động và tiêu chí hoàn tất | Hạn sau buổi diễn tập |
|---|---|---|
| SRE trực | Thêm panel burn 5/60 phút theo model và tenant. Trong buổi diễn tập, xác định phạm vi ảnh hưởng trong 5 phút sau page. | 2 ngày |
| Đội gateway | Diễn tập chuyển fallback khi model chính sập và cập nhật runbook. Đạt success ít nhất 95% và amplification không quá 1,6. | 1 tuần |

## Ghi chú dùng AI

CP0–CP1 dùng AI để chạy lệnh kiểm tra môi trường và đo starter, đối chiếu p95 với request log, ghép log với span, và soạn phần A từ kết quả do harness sinh.

CP2 dùng AI để hướng dẫn triển khai các hook retry và breaker, kiểm tra các lượt chaos, đối chiếu hai cách xử lý 429, và soạn phần B từ các tệp kết quả.

CP3 dùng AI để hướng dẫn triển khai token bucket và shedding, kiểm tra refill và đồng thời, đo fairness trước/sau và điền phần C từ các tệp kết quả.

CP4 dùng AI để hướng dẫn chạy và đối chiếu hai lượt ramp, tính thời gian phục vụ từ request log và ước lượng số replica từ bậc tải còn đạt SLO.

CP5 dùng AI để hướng dẫn cấu hình cảnh báo, chạy replay 30 ngày, soạn runbook và postmortem từ kết quả đã ghi, rồi kiểm tra lại toàn bộ lab.
