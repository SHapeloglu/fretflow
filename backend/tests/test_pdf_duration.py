"""
PDF nota süresi tespiti: sentetik sayfalarda dolu/boş baş ve kuyruk kombinasyonları.
Gerçek nota görüntüleriyle doğruluk ölçümü omr_cases üzerinden yapılır; bu testler yalnızca mantığı korur.
"""
import cv2
import numpy as np

from app.services.omr_service import PDFOMRService

SPACING = 12
STAFF_YS = [100, 112, 124, 136, 148]


def _page(notes):
    """notes: (cx, filled, stem) listesi. Beşli çizgi + nota başları + kuyruklar çizilir."""
    img = np.full((300, 600), 255, np.uint8)
    for y in STAFF_YS:
        cv2.line(img, (20, y), (580, y), 0, 1)
    for cx, filled, stem in notes:
        cy = 124
        if filled:
            cv2.ellipse(img, (cx, cy), (7, 6), 0, 0, 360, 0, -1)
        else:
            cv2.ellipse(img, (cx, cy), (7, 6), 0, 0, 360, 0, 2)
        if stem:
            cv2.line(img, (cx + 6, cy), (cx + 6, cy - 36), 0, 2)
    return img


def _durations(img):
    svc = PDFOMRService()
    notes = svc._detect_notes_in_staff(img, STAFF_YS, SPACING)
    return [n['duration'] for n in notes]


def test_filled_head_with_stem_is_quarter():
    assert _durations(_page([(150, True, True)])) == [1.0]


def test_hollow_head_with_stem_is_half():
    assert _durations(_page([(150, False, True)])) == [2.0]


def test_hollow_head_without_stem_is_whole():
    assert _durations(_page([(150, False, False)])) == [4.0]


def test_mixed_measure_durations_in_order():
    page = _page([(150, True, True), (220, False, True), (290, False, False), (360, True, True)])
    assert _durations(page) == [1.0, 2.0, 4.0, 1.0]


def test_process_pdf_beats_follow_durations(monkeypatch):
    # Ölçü içi konum: 1 (çeyrek) + 2 (yarım) → üçüncü nota 4/4'te beat 4.0 olmalı.
    durations = _durations(_page([(150, True, True), (220, False, True), (290, True, True)]))
    svc = PDFOMRService()
    monkeypatch.setattr(svc, "_detect_treble_staffs", lambda gray: [STAFF_YS])
    monkeypatch.setattr(svc, "_detect_tempo_pdf", lambda g: 120)
    monkeypatch.setattr(svc, "_detect_time_sig_pdf", lambda g: "4/4")
    monkeypatch.setattr(PDFOMRService, "_detect_notes_in_staff",
                        lambda self, g, ys, sp: [
                            {'pitch': 'C5', 'midi': 72, 'duration': d} for d in durations])
    import fitz
    doc = fitz.open()
    doc.new_page(width=600, height=300)
    r = svc.process_pdf(doc.tobytes())
    notes = r["omr_data"]["notes"]
    assert [n["duration"] for n in notes] == [1.0, 2.0, 1.0]
    assert [n["beat"] for n in notes] == [1.0, 2.0, 4.0]
