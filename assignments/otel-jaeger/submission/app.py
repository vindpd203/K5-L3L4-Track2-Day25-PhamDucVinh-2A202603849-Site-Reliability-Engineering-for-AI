"""Two small HTTP services; all tracing configuration comes from OTEL_* variables."""
import json
import os
import random
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from opentelemetry import propagate, trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import SpanKind, Status, StatusCode

provider = TracerProvider(resource=Resource.create({}))
provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
trace.set_tracer_provider(provider)
tracer = trace.get_tracer("weather-agent")
ROLE = os.environ["APP_ROLE"]
TOOL_URL = os.getenv("TOOL_URL", "http://tool:8000/weather")


def weather(fault):
    for attempt in range(3):
        if attempt:
            time.sleep(random.uniform(0, min(0.4, 0.1 * 2 ** (attempt - 1))))
        attrs = {"http.request.method": "POST", "url.full": TOOL_URL}
        if attempt:
            attrs["http.request.resend_count"] = attempt
        with tracer.start_as_current_span("POST /weather", kind=SpanKind.CLIENT,
                                          attributes=attrs) as span:
            headers = {"Content-Type": "application/json"}
            propagate.inject(headers)
            request = urllib.request.Request(TOOL_URL, json.dumps({"fault": fault}).encode(), headers)
            try:
                with urllib.request.urlopen(request, timeout=0.5) as response:
                    span.set_attribute("http.response.status_code", response.status)
                    return json.load(response)
            except urllib.error.HTTPError as exc:
                span.set_attribute("http.response.status_code", exc.code)
                span.set_status(Status(StatusCode.ERROR))
                exc.close()
                if not 500 <= exc.code < 600 or attempt == 2:
                    raise
            # Timeout/network exceptions leave this context, recording exception.type.


def llm(fault):
    with tracer.start_as_current_span("chat mock-weather", attributes={
        "gen_ai.operation.name": "chat", "gen_ai.provider.name": "mock",
        "gen_ai.request.model": "mock-weather", "gen_ai.usage.input_tokens": 20,
        "gen_ai.usage.output_tokens": 12,
    }):
        if fault == "llm_error":
            raise RuntimeError("Mock LLM unavailable")
        time.sleep(0.03)
        return "Hà Nội: 28°C, trời nắng."


class Handler(BaseHTTPRequestHandler):
    timeout = 3.0

    def log_message(self, *args):
        pass  # Do not log user content or incoming headers.

    def send_json(self, code, data):
        body = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        self.send_json(200 if self.path == "/health" else 404, {"ready": self.path == "/health"})

    def do_POST(self):
        context = propagate.extract({key.lower(): value for key, value in self.headers.items()})
        # Paths and span names are fixed; query text never enters telemetry.
        route = "/chat" if ROLE == "agent" else "/weather"
        with tracer.start_as_current_span("POST " + route, context=context, kind=SpanKind.SERVER,
                                          attributes={"http.request.method": "POST", "http.route": route}) as span:
            code, result = 200, {}
            try:
                if self.path != route:
                    code, result = 404, {"error": "not found"}
                else:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= 65536:
                        raise ValueError("Invalid request size")
                    try:
                        data = json.loads(self.rfile.read(length))
                    except TimeoutError:
                        span.set_attribute("http.response.status_code", 408)
                        self.send_json(408, {"error": "Request body timed out"})
                        return
                    if not isinstance(data, dict):
                        raise ValueError("Expected JSON object")
                    fault = data.get("fault")
                    if fault not in (None, "tool_error", "tool_timeout", "llm_error"):
                        raise ValueError("Invalid fault")
                    if ROLE == "tool":
                        if fault == "tool_error":
                            code, result = 500, {"error": "Tool temporarily unavailable"}
                        else:
                            if fault == "tool_timeout":
                                time.sleep(1.2)
                            result = {"location": "Hanoi", "temperature_c": 28}
                    else:
                        if not isinstance(data.get("query"), str):
                            raise ValueError("query must be a string")
                        weather(fault)
                        result = {"response": llm(fault)}
            except (ValueError, TypeError):
                code, result = 400, {"error": "Invalid request"}
            except TimeoutError:
                code, result = 504, {"error": "Tool timed out"}
            except (urllib.error.HTTPError, urllib.error.URLError):
                code, result = 503, {"error": "Tool unavailable"}
            except RuntimeError:
                code, result = 502, {"error": "LLM unavailable"}
            span.set_attribute("http.response.status_code", code)
            if code >= 500:
                span.set_status(Status(StatusCode.ERROR))
            self.send_json(code, result)


if __name__ == "__main__":
    server = ThreadingHTTPServer(("0.0.0.0", 8000), Handler)
    try:
        server.serve_forever()
    finally:
        server.server_close()
        provider.shutdown()
