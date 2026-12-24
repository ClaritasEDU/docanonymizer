"""Run inside the image with no network: `python -m deploy.tests.image`."""

import io
import platform
import subprocess
import tempfile
import time
from pathlib import Path

from benchmarks.corpus import letter, mixed_pdf, page_image, workbook
from docanon import Anonymizer

png = page_image(["Student: Ava Lee", "Phone 512-555-0101"])
if not isinstance(png, bytes):
    buf = io.BytesIO()
    png.save(buf, "PNG")
    png = buf.getvalue()
with tempfile.TemporaryDirectory() as td:                # an old .doc, so LibreOffice really runs
    (Path(td) / "l.docx").write_bytes(letter())
    subprocess.run(["soffice", "--headless", f"-env:UserInstallation=file://{td}/p", "--convert-to", "doc", "--outdir", td, f"{td}/l.docx"],
                   check=True, capture_output=True, timeout=300)
    doc = (Path(td) / "l.doc").read_bytes()
print(platform.machine(), platform.python_version())
e = Anonymizer(require_model=False)
for name, data in (("l.docx", letter()), ("w.xlsx", workbook()), ("m.pdf", mixed_pdf()), ("s.png", png), ("old.doc", doc)):
    t = time.time()
    c = e.create_case()
    d = e.run(c, data, name)
    n = len(e.review(c)["documents"][d]["findings"])
    e.leave_unknown(c)
    e.accept_coverage(c, d)
    b = e.build(c, d)
    assert n and b["state"] == "READY FOR APPROVED AI", (name, n, b["issues"])
    print(f"[x] {name}: {n} found, {time.time() - t:.1f}s")
