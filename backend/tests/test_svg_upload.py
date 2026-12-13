"""
SVG yükleme: SVG → PDF dönüşümü (PyMuPDF) → mevcut PDF OMR hattı.
Sentetik nota sayfası: dolu+kuyruk (çeyrek), boş+kuyruk (yarım), boş kuyruksuz (bütün).
"""
from fastapi.testclient import TestClient

import app.main as main_module
from app.services.omr_service import OMRService

STAFF_SVG = b"""<svg xmlns="http://www.w3.org/2000/svg" width="600" height="300" viewBox="0 0 600 300">
<rect width="600" height="300" fill="white"/>
<g stroke="black" stroke-width="1">
<line x1="20" y1="100" x2="580" y2="100"/><line x1="20" y1="106" x2="580" y2="106"/>
<line x1="20" y1="112" x2="580" y2="112"/><line x1="20" y1="118" x2="580" y2="118"/><line x1="20" y1="124" x2="580" y2="124"/>
</g>
<ellipse cx="150" cy="112" rx="3.5" ry="3" fill="black"/>
<line x1="153.5" y1="112" x2="153.5" y2="94" stroke="black" stroke-width="1"/>
<ellipse cx="220" cy="112" rx="3.5" ry="3" fill="none" stroke="black" stroke-width="1"/>
<line x1="223.5" y1="112" x2="223.5" y2="94" stroke="black" stroke-width="1"/>
<ellipse cx="290" cy="112" rx="3.5" ry="3" fill="none" stroke="black" stroke-width="1"/>
</svg>"""


def test_svg_staff_is_read_with_durations():
    r = OMRService().process_file(STAFF_SVG, "sayfa.svg")
    assert r["omr_data"]["source"] == "pdf_omr"
    assert [n["duration"] for n in r["omr_data"]["notes"]] == [1.0, 2.0, 4.0]


def test_svg_hash_is_stable_across_conversions():
    svc = OMRService()
    h1 = svc.process_file(STAFF_SVG, "a.svg")["music_hash"]
    h2 = svc.process_file(STAFF_SVG, "a.svg")["music_hash"]
    assert h1 == h2


def test_invalid_svg_falls_back():
    r = OMRService().process_file(b"<svg><not closed", "bozuk.svg")
    assert r["omr_data"]["source"] == "fallback"


def test_external_entities_are_not_expanded(tmp_path):
    # Yerel dosya içeriği SVG'ye sızmamalı (XML dış varlık saldırısı).
    secret = tmp_path / "secret.txt"
    secret.write_text("GIZLI_ICERIK_12345", encoding="utf-8")
    svg = (
        b'<?xml version="1.0"?>'
        b'<!DOCTYPE svg [<!ENTITY x SYSTEM "file://' + str(secret).encode() + b'">]>'
        b'<svg xmlns="http://www.w3.org/2000/svg" width="300" height="100">'
        b'<text x="10" y="50">&x;</text></svg>'
    )
    import fitz
    doc = fitz.open(stream=svg, filetype="svg")
    pdf = fitz.open("pdf", doc.convert_to_pdf())
    text = pdf[0].get_text()
    assert "GIZLI_ICERIK_12345" not in text


def test_upload_api_accepts_svg():
    with TestClient(main_module.app) as client:
        r = client.post("/api/upload", files={"file": ("sayfa.svg", STAFF_SVG, "image/svg+xml")})
        assert r.status_code == 200
        body = r.json()
        assert body["source"] == "pdf_omr"
        assert body["tabs"][0]["tab_data"]["notes"]
