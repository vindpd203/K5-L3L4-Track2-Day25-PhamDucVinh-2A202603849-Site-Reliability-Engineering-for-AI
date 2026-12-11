# Observability cho AI Agent — Phạm Đức Vinh

MSSV: 2A202603849. Hai service Python dùng mock tool/LLM; không cần API key.

## Chạy từ clone sạch

Cần Docker Desktop (Linux containers) và Docker Compose. Từ thư mục này:

```powershell
docker compose up -d --build
```

Mở Jaeger tại http://127.0.0.1:16686 và Prometheus tại http://127.0.0.1:9090.
Agent readiness: http://127.0.0.1:8000/health.

Từ thư mục cha `assignments/otel-jaeger/`:

```powershell
$env:PYTHONUTF8 = "1"
py check_assignment.py --base-url http://127.0.0.1:8000 --jaeger http://127.0.0.1:16686 --prometheus http://127.0.0.1:9090 --json submission/check-results.json
```

Dùng `127.0.0.1` để tránh độ trễ thử IPv6 của `localhost` trên một số máy Windows.
Linux/macOS thay `py` bằng `python3`, bỏ dòng cấu hình PowerShell.
Script in điểm tự động, điểm gợi ý và các mục cần người chấm đánh giá; không coi các mục chấm tay là đã được điểm.

## Kiến trúc

```text
Request:
Client -- W3C traceparent --> agent :8000 -- HTTP + traceparent --> weather tool
                                  |
                                  +--> mock LLM (internal span)

Telemetry:
agent + tool -- OTLP/HTTP --> OTel Collector :4318
                              |                  |
                              | traces           +-- spanmetrics --> :8889
                              v                                      |
                         Jaeger v2 <--- query metrics --- Prometheus <-- scrape
                              |
                         UI :16686 (Trace / Monitor)
```

Service names lấy từ `OTEL_SERVICE_NAME`; endpoint lấy từ `OTEL_EXPORTER_OTLP_ENDPOINT`.
`TracerProvider` đọc sampler chuẩn từ môi trường; `parentbased_always_on` tôn trọng sampled bit của parent.
`propagate.extract/inject` nhận và truyền context W3C. Header được chuẩn hoá chữ thường trước khi extract.
Mỗi lần gọi tool có span CLIENT riêng và SERVER bên tool; retry mang `http.request.resend_count` 1, 2.

## Hành vi và an toàn dữ liệu

| `fault` | Agent status | Trace |
|---|---:|---|
| `null` | 200 | Hai service, span LLM có số token, không ERROR |
| `tool_error` | 503 | Đúng 3 lần gọi tool, span CLIENT/SERVER ERROR |
| `tool_timeout` | 504 | Timeout client 0,5 s; tool chờ 1,2 s; exception trên CLIENT |
| `llm_error` | 502 | Exception và ERROR trên span LLM |

Retry chỉ áp dụng HTTP 5xx, tối đa hai lần, backoff mũ full jitter với trần 0,4 s.
Không retry timeout để giữ giới hạn phản hồi; mỗi fault hợp lệ hoàn thành dưới 10 s trong lượt kiểm tra.
Body giới hạn 64 KiB, chờ socket đầu vào tối đa 3 s mỗi thao tác; request body timeout trả 408.
Không đưa câu hỏi, email, số điện thoại hoặc header vào span/log. Lỗi trả về dùng thông báo cố định.
Các token usage là số mock, không phải usage đo từ provider thật.

## Bằng chứng chạy thực tế

Kết quả của script chấm nằm trong [check-results.json](check-results.json).

Trace bình thường (agent và tool cùng trace):

![Trace bình thường](screenshots/normal-trace.png)

Trace lỗi (ba lần gọi tool, span ERROR):

![Trace lỗi](screenshots/error-trace.png)

Jaeger Monitor (request rate, error rate và latency):

![Jaeger Monitor](screenshots/monitor.png)

Trace lưu trong RAM; mất khi khởi động lại Jaeger. Đây là stack học tập cục bộ, cổng host chỉ bind loopback.
Muốn vận hành lâu dài cần durable storage, TLS/auth, retention và giới hạn tài nguyên.

Tắt stack khi xong:

```powershell
docker compose down
```

## Tham khảo cấu hình

- [Jaeger v2.11.0 SPM example](https://github.com/jaegertracing/jaeger/blob/v2.11.0/cmd/jaeger/config-spm.yaml)
- [Spanmetrics connector v0.137.0](https://github.com/open-telemetry/opentelemetry-collector-contrib/tree/v0.137.0/connector/spanmetricsconnector)

AI hỗ trợ: Codex triển khai và rà soát theo yêu cầu người học; kết quả được kiểm lại bằng script chấm gốc, API Jaeger/Prometheus và ảnh UI thực tế.
