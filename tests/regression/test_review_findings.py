"""The five failures reproduced by the 2026-12-24 review, as regression tests.

Each failed on the reviewed snapshot (bde6eeb). See IMPLEMENTATION-STATUS.md.
All names and contact details are fictional.
"""

from __future__ import annotations

import stat
import zipfile

NAME = "Ondine Vantrell"          # fictional, never reported by the stub model


def _registry(pairs):
    from app.mapper import EntityRegistry
    r = EntityRegistry()
    for text, tag in pairs:
        r.add(text, tag)
    return r


def test_1_case_variants_are_one_value():
    """Identical strings share a token; so must a case or spacing variant."""
    r = _registry([("Ava Lee", "PERSON"), ("AVA LEE", "PERSON"), ("ava.lee@x.org", "EMAIL"),
                   ("Ava.Lee@X.org", "EMAIL")])
    link = r.links
    a, b = r.text_to_hex["Ava Lee"], r.text_to_hex["AVA LEE"]
    assert a == b or link.get(b) == a
    a, b = r.text_to_hex["ava.lee@x.org"], r.text_to_hex["Ava.Lee@X.org"]
    assert a == b or link.get(b) == a


def test_2_residual_email_blocks(tmp_path):
    from app.verifier import verify_output
    out = tmp_path / "o.txt"
    out.write_text("Write to stray.person@example.org about it.")
    assert verify_output(out, {}).passed is False


def test_3_unknown_archive_part_is_not_retained(tmp_path):
    from openpyxl import Workbook
    from app.release_build import rebuild
    from app.scrubber import scrub_xlsx
    src = tmp_path / "s.xlsx"
    wb = Workbook(); wb.active["A1"] = "Total"; wb.save(src)
    with zipfile.ZipFile(src, "a") as z:
        z.writestr("custom/blob.bin", b"\x00\x01Ondine Vantrell\xff")
    staged, final = tmp_path / "staged.xlsx", tmp_path / "final.xlsx"
    scrub_xlsx(src, {}, staged)
    rebuild(staged, final)
    with zipfile.ZipFile(final) as z:
        assert not [n for n in z.namelist() if n.endswith(".bin")]
        assert not any(NAME.encode() in z.read(n) for n in z.namelist())


def test_4_saved_key_is_encrypted_and_private():
    from app.key_files import load_key_file, save_key_file
    r = _registry([(NAME, "PERSON")])
    p = save_key_file("ab" * 16, "roster.txt", {}, ["PERSON"], r)
    assert stat.S_IMODE(p.stat().st_mode) == 0o600
    assert stat.S_IMODE(p.parent.stat().st_mode) == 0o700
    assert NAME.encode() not in p.read_bytes()
    assert NAME in load_key_file(p)["replacement_map"]


def test_5_name_only_in_formula_is_not_released(tmp_path):
    from openpyxl import Workbook
    from app.extractors import extract
    from app.release_build import rebuild
    from app.scrubber import scrub_xlsx
    src = tmp_path / "f.xlsx"
    wb = Workbook(); wb.active["A1"] = "Total"
    wb.active["B1"] = f'=IF(A1="x","{NAME}","")'
    wb.save(src)
    assert NAME in extract(src).text, "a formula literal must reach detection"
    staged, final = tmp_path / "staged.xlsx", tmp_path / "final.xlsx"
    scrub_xlsx(src, {}, staged)
    rebuild(staged, final)
    with zipfile.ZipFile(final) as z:
        assert not any(NAME.encode() in z.read(n) for n in z.namelist())
