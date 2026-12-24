"""Checks a running compose stack from the outside, on made-up data.

    python deploy/tests/smoke.py --host docs.example.internal --address 192.0.2.10 --ca tls/server.crt --user ann
The password comes from DOCANON_SMOKE_PASSWORD.
"""

import argparse
import os
import sys
import time
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from benchmarks.corpus import letter, mixed_pdf, workbook  # noqa: E402

p = argparse.ArgumentParser()
p.add_argument("--host", required=True)
p.add_argument("--address", required=True, help="IP, or IP:port")
p.add_argument("--ca", required=True)
p.add_argument("--user", required=True)
a = p.parse_args()


class Pin(requests.adapters.HTTPAdapter):
    def send(self, r, **kw):
        r.url = r.url.replace(a.host, a.address)
        r.headers["Host"] = a.host
        return super().send(r, **kw)

    def init_poolmanager(self, *x, **kw):
        super().init_poolmanager(*x, server_hostname=a.host, assert_hostname=a.host, **kw)


s = requests.Session()
s.trust_env, s.verify = False, a.ca
s.mount("https://", Pin())
B = f"https://{a.host}/v1"


def ok(r):
    assert r.ok, (r.status_code, r.text[:300])
    return r.json() if "json" in r.headers["Content-Type"] else r.content


def wait(j):
    for _ in range(1200):
        r = ok(s.get(f"{B}/jobs/{j}", headers=H))
        if r["status"] not in ("queued", "running"):
            assert r["status"] == "done", r
            return r
        time.sleep(0.25)
    raise SystemExit("timed out")


assert s.get(f"{B}/cases").status_code == 401
r = s.post(f"{B}/session", json={"user": a.user, "password": os.environ["DOCANON_SMOKE_PASSWORD"]})
H = {"X-CSRF": ok(r)["csrf"], "Cookie": r.headers["Set-Cookie"].split(";")[0]}
cid = ok(s.post(f"{B}/cases", json={"label": "smoke"}, headers=H))["id"]
for name, data, target in (("w.xlsx", workbook(), "xlsx"), ("l.docx", letter(), "pdf"), ("m.pdf", mixed_pdf(), "docx")):
    t = time.time()
    u = ok(s.post(f"{B}/cases/{cid}/documents", data=data, headers={**H, "X-Document-Name": name}))
    wait(u["job"])
    did = u["document"]
    ok(s.post(f"{B}/cases/{cid}/decisions", json={"action": "leave_unknown"}, headers=H))
    ok(s.post(f"{B}/documents/{did}/coverage", json={"checked": True}, headers=H))
    b = ok(s.post(f"{B}/documents/{did}/build", json={"target": target}, headers=H))
    assert b["state"] == "READY FOR APPROVED AI", b["issues"]
    m = ok(s.post(f"{B}/releases/{did}/approve", json={"digest": b["digest"]}, headers=H))
    out = ok(s.get(f"{B}/releases/{m['artifact_id']}/artifact", headers=H))
    j = ok(s.post(f"{B}/restorations/{cid}/file", data=out, headers={**H, "X-Document-Name": f"back.{target}"}))["job"]
    rep = wait(j)["result"]["report"]
    assert rep["restored"] and rep["complete"], rep
    print(f"[x] {name} -> {target} -> restored, {len(out)} bytes, {time.time() - t:.1f}s")
ok(s.delete(f"{B}/cases/{cid}", headers=H))
print("[x] stack round trip")
