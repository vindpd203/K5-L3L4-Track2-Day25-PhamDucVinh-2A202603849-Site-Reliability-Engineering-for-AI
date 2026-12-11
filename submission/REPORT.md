# Báo cáo Day 25: SRE cho dịch vụ LLM

Họ tên: **Phạm Đức Vinh** · MSSV: **2A202603849** (theo tên repo).
Máy đo: Intel Core i7-8850H, 6 lõi/12 luồng; Windows 10 Pro 10.0.19045; Python 3.14.2, AMD64. Cấu hình đọc bằng PowerShell/CIM; unit test chạy thêm Python 3.13.

Đây là phép đo local trên mock provider, seed 25; không chứng minh SLO production trong 30 ngày. `results/before/` giữ starter; `results/stages/` giữ các bước trung gian; `results/` là lượt cuối, có SHA policy trong metadata. Không chỉnh logic frozen hay sửa tay kết quả. `.gitattributes` giữ LF để checksum gốc không lệch vì Git autocrlf trên Windows.

## Phần A: SLI, SLO và baseline

**A1.** Availability SLI = số request HTTP 200 / tổng request. Latency theo dõi TTFT p95 và tỷ lệ request trong 800 ms. TPOT đo tốc độ sinh các token tiếp theo. TTFT bao gồm queue, retry, backoff; tổng latency còn phụ thuộc độ dài output, nên cần tách hai số. Giữ SLO p95 TTFT ≤ 800 ms, availability ≥ 99%, cửa sổ 30 ngày trong `submission/slo.json`.

`good_rate` = request vừa thành công vừa TTFT ≤ 800 ms / tổng request. Percentile TTFT của harness chỉ tính request thành công nên phải đọc cùng success/good rate. Provider stream SSE nhưng `/chat` gateway lab trả JSON tổng hợp sau khi đọc stream, không stream trực tiếp ra client.

**A2.** `results/baseline.json`: 137 request, success = good = 1,0000; p95 TTFT **196,5 ms**. Tự tính từ `results/baseline.requests.jsonl`: lọc status 200, sắp TTFT và lấy chỉ số `min(n-1, int(0.95*n))`; kết quả **196,5 ms**, khớp JSON. `statistics.quantiles` có thể nội suy khác. `results/baseline.spans.jsonl` dùng GenAI attributes ghim v0.1.0 của lab.

**A3.** 30 × 24 × 60 = 43.200 phút; budget 1% tương đương **432 phút**. Với tải đều 300 request/phút: 12.960.000 request/tháng, cho phép **129.600 request lỗi**. SLI tính theo request; quy đổi phút chỉ tương đương nếu giả định tải đều và downtime hoàn toàn.

## Phần B: Resilience dưới chaos

**B1.** Mỗi ô là `success_rate / p95 TTFT ms / amplification`. `null` nghĩa là không có request thành công để tính percentile.

| Bước | errors | outage | ratelimit |
|---|---|---|---|
| Starter | 0,7681 / 167,2 / 1,000 | 0 / null / 1,000 | 0,8519 / 197,3 / 1,000 |
| Classifier + backoff, vẫn 1 attempt | 0,7681 / 187,0 / 1,000 | 0 / null / 1,000 | 0,8519 / 189,9 / 1,000 |
| 2 attempts/model + fallback | 1 / 178,5 / 1,290 | 1 / 234,4 / 3,000 | 0,8519 / 205,0 / 1,148 |
| Thêm breaker | 1 / 178,8 / 1,290 | 1 / 112,3 / 1,203 | 0,8519 / 183,7 / 1,074 |
| Thêm bucket, socket timeout 1 s | 1 / 176,2 / 1,290 | 1 / 94,0 / 1,203 | 0,8519 / 179,8 / 1,074 |
| Thêm shedding, bản cuối | 1,0000 / 200,5 / 1,290 | 1,0000 / 103,2 / 1,203 | 0,8519 / 219,5 / 1,074 |

Nguồn lần lượt: `results/before/chaos.json`, `results/stages/01-retry-hooks/chaos.json`, `results/stages/02-retry-fallback/chaos.json`, `results/stages/03-breaker/chaos.json`, `results/stages/04-token-bucket/chaos.json`, `results/chaos.json`.

Classifier/backoff chưa có tác dụng với một attempt. Retry/fallback cứu outage nhưng tạo ba calls/request; breaker giảm gọi model chết. Bản cuối đạt success/amplification của rubric. Outage có `fallback_share = 1.0`: dịch vụ đang giảm cấp model, không chứng minh chất lượng câu trả lời tương đương.

Hai attempts/model chặn retry vô hạn. Full jitter lần đầu U(0; 0,025 s), trần 0,12 s chừa budget latency. Breaker mở sau năm lỗi liên tiếp, chờ hai giây rồi nhận một probe; khóa bảo vệ trạng thái, generation bỏ kết quả muộn của lượt cũ. Gateway frozen gọi `allow()` trước vòng retry nên không hủy retry đã nhận. Timeout một giây là timeout từng thao tác socket, không phải deadline toàn request; production cần deadline end-to-end và hủy upstream.

**B2.** Retry 408, 500, 502, 503, 504 vì có thể tạm thời; không retry 400/401/403/404 vì cần sửa input/quyền/đường dẫn. Mock chat không có side effect; payment/tạo đơn thật cần idempotency key và xử lý response thất lạc hoặc stream một phần.

**B3.** `backoff_delay` giữ minimum `retry_after_s`, không cắt ngắn để làm đẹp TTFT. Nhưng 429 lab yêu cầu ít nhất một giây, vượt 800 ms: retry có thể cứu success nhưng request không còn good. Policy cuối **không retry 429**, ưu tiên latency và hạn chế khuếch đại. Quota theo key nên fallback cùng key không tăng quota; gateway vẫn thử fallback, giải thích amplification > 1. Starter ratelimit success 0,8519, p95 197,3 ms; cuối success 0,8519, p95 219,5 ms, amplification 1,074 (`results/before/chaos.json`, `results/chaos.json`). Không tuyên bố đã đo biến thể retry 429; đây là đánh đổi từ protocol và số đo policy được chọn.

## Phần C: Công bằng giữa tenant và load shedding

**C1.** Main có sáu slot; khoảng 0,4 s phục vụ/request cho capacity xấp xỉ 15 req/s. Bucket chọn 9 request/s/tenant, burst 16 hấp thụ dao động ngắn; shop gửi 5 req/s, noisy bị giới hạn. Burst vẫn có thể lấp queue nên kết hợp cap 12 in-flight. Bucket refill/debit trong cùng khóa, dùng monotonic clock; đây là request bucket, không phải token LLM.

**C2.** Nguồn: `results/before/fairness.json`, `results/stages/04-token-bucket/fairness.json`, `results/fairness.json`.

| Trạng thái | Shop good rate | Shop p95 ms | Noisy good rate |
|---|---:|---:|---:|
| Starter | 0,1111 | 9949,0 | 0,0459 |
| Bucket, chưa shed | 0,9167 | 1862,0 | 0,2951 |
| Bản cuối | 0,9444 | 363,6 | 0,3180 |

Bản cuối shop có 2 request 503; noisy có 200 request 429 và 8 request 503. Từ chối sớm giữ request còn lại kịp ngưỡng, thay vì nhận hết rồi trễ hàng giây. Không tuyên bố 99% availability dưới overload: request shed vẫn nằm trong mẫu số SLI.

Không dùng p95 cũ để đóng cứng admission vì shed hết sẽ không có completion mới cập nhật p95 để hồi phục. Cap 12 là soft cap: gateway frozen tách đọc/tăng inflight, có thể vượt nhẹ khi nhiều thread cùng vào. Production cần admission nguyên tử/semaphore.

**C3.** Ba replica giữ bucket riêng có thể nhân quota ba lần và phụ thuộc load balancer. Production dùng Redis Lua refill/debit nguyên tử, TTL, thời gian nhất quán và chính sách khi Redis lỗi; giới hạn input/output token, reserve rồi reconcile usage, cùng concurrency limit. Quota phải phân bổ theo capacity và ưu tiên tenant.

## Phần D: Capacity, đầu gối, Little's law

**D1.** Nguồn `results/before/ramp.csv`, `results/ramp.csv`:

| Offered req/s | Goodput trước | Goodput sau | p95 trước ms | p95 sau ms | Good rate sau |
|---:|---:|---:|---:|---:|---:|
| 4 | 3,50 | 3,50 | 155,2 | 166,9 | 1,0000 |
| 8 | 6,33 | 6,33 | 193,1 | 208,4 | 1,0000 |
| 12 | 11,83 | 11,83 | 403,3 | 386,0 | 1,0000 |
| 16 | 15,50 | 16,17 | 883,3 | 479,9 | 0,9238 |
| 20 | 5,83 | 16,17 | 1726,4 | 518,9 | 0,8362 |
| 24 | 7,00 | 16,00 | 3524,9 | 509,8 | 0,6621 |
| 28 | 3,00 | 16,50 | 5512,7 | 532,4 | 0,5593 |

`first_step_below_slo_rps` là 16 ở cả hai bản (`results/before/ramp_meta.json`, `results/ramp_meta.json`): harness tìm good_rate < 0,99, không chỉ p95. Policy giữ goodput qua đầu gối bằng shedding, không tăng công suất vật lý. Goodput ở 28 req/s / max = 16,5/16,5 = **100%**, vượt 80%. Open-loop không tự giảm tải khi response chậm, tránh coordinated omission của client chờ rồi mới gửi.

**D2.** Little: L = λW cho trung bình ổn định. Mean total từ `results/baseline.requests.jsonl` là **414,51 ms**; dùng W end-to-end ước lượng thô cho sáu slot cho λ ≈ **14,48 req/s**. W có queue/overhead, không phải riêng slot service time. Theo provider không queue: 0,12 + 31 × 0,008 = 0,368 s cho 32 output tokens; λ ≈ **16,30 req/s**, gần max goodput 16,5. Mean TPOT đo là **8,839 ms**, có overhead scheduler.

Mỗi bậc chỉ sáu giây, tải Poisson; harness chia good completions cho sáu kể cả drain sau cửa sổ nên không coi max là throughput bền vững. Không dùng TTFT một mình làm W vì slot còn bị giữ khi decode tiếp.

**D3.** Bậc cao nhất còn good_rate ≥ 0,99 là 12 offered req/s. Dùng 12 req/s/stack và 20% headroom: ceil(60/(12 × 0,8)) = **bảy replica provider**. Đề xuất bảy gateway ghép một-một với provider để scale topology đã đo, không chứng minh gateway riêng chỉ chịu 12 req/s; có thể giảm gateway sau benchmark CPU/network. Giả định tải cân bằng, prompt/output tương tự, slot/ITPM đủ độc lập. Ba tenant chia đều 60 req/s cần khoảng 20 req/s/tenant: thiết kế lại quota global theo capacity mới, không giữ global 9 rồi kỳ vọng replica tự sửa. Chưa thực nghiệm 60 req/s đa replica.

## Phần E: Cảnh báo, runbook, postmortem

**E1.** Burn = error_ratio / (1 − 0,99). Rule bắn khi burn cả hai cửa sổ **lớn hơn** ngưỡng. Với tải đều, phần budget tại ngưỡng = burn × long_window_min / 43.200.

| Rule | Dài/ngắn phút | Burn | Budget tại ngưỡng | Hành động |
|---|---|---:|---:|---|
| page-fast | 60/5 | 14,4 | 2% | Page |
| page-slow | 360/30 | 6 | 5% | Page |
| ticket-chronic | 4320/360 | 1 | 10% | Ticket |

`results/alerts.json`: fast page sau **34 phút**, slow sau **273 phút**, chronic ticket sau **2200 phút**, không page chronic/blip, **noise_pages = 0**. Replay có tải ngày/đêm; `budget_consumed` request-weighted và trừ nền nên khác công thức tải đều. Đây là detection delay mô phỏng, không phải SLA báo động production.

**E2. Runbook page-fast.**

1. **Xác nhận:** người trực SRE kiểm cả hai burn windows, lưu lượng, availability và tenant/thời điểm. `/healthz` chỉ là liveness; `/readyz` phát hiện drain. Liveness xanh không có nghĩa provider tốt.
2. **Khoanh vùng:** nối log bằng `correlation_id`; xem `tenant`, `status`, `reason`, `model`, `fallback`, `attempts`, `ttft_ms`, `tpot_ms`, `total_ms`, `input_tokens`, `output_tokens`. So amplification/fallback_share với trước sự cố. Span GenAI nhận diện model/status; lab chính xuất JSON span, không tự đẩy Jaeger.
3. **Giảm thiểu theo thứ tự:** nếu main 503, xác nhận breaker và capacity/quality fallback; bật fallback qua config và restart/redeploy có kiểm soát nếu chưa bật. Không tăng retry hàng loạt. Nếu noisy lấp queue, siết quota tenant đó, giữ shedding, kiểm shop.good_rate. Nếu 429, tôn trọng retry-after, giảm token/request hoặc xin quota; đổi model cùng key không tăng quota. Nếu tải chung vượt capacity, phân tải/thêm provider độc lập; rollback thay đổi gần nhất nếu có bằng chứng regression.
4. **Theo dõi:** sau mỗi hành động so success, good_rate, p95, amplification, fallback_share, chi phí; ghi timestamp/bằng chứng, không ghi PII/secret.
5. **Escalate:** gọi phụ trách provider khi main/fallback cùng lỗi hoặc hết quota; báo SRE lead nếu sau 10 phút giảm thiểu chưa cải thiện hoặc dự báo thiếu budget. Mốc 10 phút là quy trình đề xuất, chưa được replay kiểm chứng.
6. **Đóng:** burn ngắn xuống ngưỡng, availability/p95 hồi phục qua hai cửa sổ ngắn liên tiếp, không tăng lỗi khi phục hồi traffic, có người nhận action items. Nới quota/shedding dần; giữ ticket nếu nền còn cao.

**E3. Postmortem fast_burn — không đổ lỗi, tối đa một trang.**

- **Tóm tắt:** lỗi tổng hợp 25% trong 60 phút; nguồn `results/alerts.json`, không phải sự cố khách hàng thật.
- **Tác động:** tiêu **4,66% budget tháng**, sau trừ nền và chuẩn hoá theo tổng request tháng. Không suy ra doanh thu/số người dùng từ time series này.
- **Timeline:** t=7800 bắt đầu; t=7834 page đầu; t=7860 kết thúc đoạn lỗi. Replay không cung cấp thời điểm con người phản hồi/mitigation nên không dựng thêm mốc.
- **Nguyên nhân giả định:** upstream suy giảm gây lỗi tạm thời; cần đối chiếu log/model/status trước kết luận. Retry thiếu kiểm soát có thể tăng tác động, như outage x3 trước breaker.
- **Điều tốt:** phát hiện fast/slow; không page spike ngắn; chronic đi ticket. Breaker/fallback đã chaos-test riêng.
- **Cải thiện:** review detection delay 34 phút theo nhu cầu trực; mock chưa đo chất lượng fallback, chi phí thật, deadline hay distributed quota.
- **Action items đề xuất:** người học phụ trách gateway bổ sung deadline/idempotency trước tích hợp provider thật; phụ trách nền tảng thêm Redis quota theo token trước scale; SRE lead review delay và diễn tập runbook trong buổi kiểm tra kế tiếp. Đây là đề xuất, không phải hành động production đã hoàn tất.

## Ghi chú dùng AI

Dùng Codex giải thích repo, triển khai policy/alerts, chạy đo. Có review độc lập bằng agent cho concurrency, tracing và giả định test; không dùng hay đoán reference policy giảng viên.

Đối chiếu JSON/CSV/JSONL do harness sinh, tính lại p95 từ log, chạy unit/smoke tests và `py -m labkit`. Bài Jaeger có script chấm và ảnh UI thật riêng. Phân biệt số đo, phép tính, giả định; người học cần đọc hiểu đánh đổi trước khi nộp.
