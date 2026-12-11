"""Smoke tests for the lab harness: provider, gateway, burn replay and labkit."""
import http.client
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from vlab import gateway, provider  # noqa: E402


def _post(port, path, body, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.request("POST", path, json.dumps(body).encode(), {"content-type": "application/json", **(headers or {})})
    r = c.getresponse()
    data = r.read()
    c.close()
    return r.status, data


def _stack(starter=False):
    psrv, prov = provider.serve(0)
    path = ROOT / "tests/fixtures/starter_policy.py" if starter else ROOT / "submission/policy.py"
    pol = gateway.load_policy(str(path))
    gsrv, gw, _ = gateway.serve(psrv.server_address[1], pol)
    return psrv, prov, gsrv, gw


def test_gateway_streams_and_logs_genai_span():
    psrv, _, gsrv, gw = _stack()
    try:
        st, data = _post(gsrv.server_address[1], "/chat", {"max_tokens": 8}, {"x-api-key": "key-shop"})
        rec = json.loads(data)
        assert st == 200 and rec["tenant"] == "shop" and rec["output_tokens"] == 8
        assert rec["ttft_ms"] > 0
        span = gw.spans[-1]
        assert span["name"].startswith("chat ")
        assert span["attributes"]["gen_ai.operation.name"] == "chat"
    finally:
        gsrv.shutdown()
        psrv.shutdown()


def test_bad_key_is_401():
    psrv, _, gsrv, _ = _stack()
    try:
        st, _ = _post(gsrv.server_address[1], "/chat", {}, {"x-api-key": "nope"})
        assert st == 401
    finally:
        gsrv.shutdown()
        psrv.shutdown()


def test_provider_outage_and_rate_limit():
    psrv, _, gsrv, _ = _stack(starter=True)
    pp = psrv.server_address[1]
    try:
        _post(pp, "/admin/chaos", {"down_models": ["main-large"]})
        st, _ = _post(gsrv.server_address[1], "/chat", {"max_tokens": 4}, {"x-api-key": "key-shop"})
        assert st == 503  # starter policy has no fallback
        _post(pp, "/admin/chaos", {"itpm_override": 6})  # bucket holds 1 token
        c = http.client.HTTPConnection("127.0.0.1", pp, timeout=5)
        c.request("POST", "/v1/chat/completions",
                  json.dumps({"messages": [{"role": "user", "content": "x" * 400}]}).encode(),
                  {"x-api-key": "k"})
        r = c.getresponse()
        assert r.status == 429 and r.getheader("retry-after")
    finally:
        gsrv.shutdown()
        psrv.shutdown()


def test_burn_replay_flags_naive_rule(tmp_path):
    subprocess.run([sys.executable, str(ROOT / "lab.py"), "burn", "--out", str(tmp_path / "r"),
                    "--alerts", str(ROOT / "tests/fixtures/naive_alerts.json")], check=True,
                   capture_output=True)
    rep = json.loads((tmp_path / "r" / "alerts.json").read_text())
    s = rep["summary"] if "summary" in rep else rep
    assert s["blip_paged"] is True and s["noise_pages"] > 0


def test_labkit_rejects_unfilled_template(tmp_path):
    dst = tmp_path / "repo"
    shutil.copytree(ROOT, dst, ignore=shutil.ignore_patterns(".git", ".venv", "results", "__pycache__", "demos"))
    r = subprocess.run([sys.executable, "-m", "labkit", str(dst)], cwd=dst, capture_output=True, text=True)
    assert r.returncode != 0
    assert "Sẵn sàng nộp." not in r.stdout
