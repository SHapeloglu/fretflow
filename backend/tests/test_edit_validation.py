"""
/api/tab/{id}/edit ve /vote: şema doğrulaması, gövde sınırı, düzeltme sınırı ve
bozuk kayıtlara karşı dayanıklılık (önbellek yolu bozulmamalı).
"""
import pytest
from fastapi.testclient import TestClient
from music21 import stream, note, meter

import app.main as main_module
from app.core.database import SessionLocal
from app.models.models import TabVersion


@pytest.fixture(scope="module")
def client():
    with TestClient(main_module.app) as c:
        yield c


@pytest.fixture(autouse=True)
def _reset_rate_limits():
    # Hız sınırı süreç içinde bellekte tutulur; testler birbirini etkilemesin.
    main_module._rate_store.clear()
    yield
    main_module._rate_store.clear()


def _musicxml_bytes(pitches):
    s = stream.Score()
    p = stream.Part()
    p.append(meter.TimeSignature("4/4"))
    for n in pitches:
        p.append(note.Note(n, quarterLength=1))
    s.append(p)
    return open(s.write("musicxml"), "rb").read()


def _upload(client, pitches):
    r = client.post("/api/upload", files={"file": ("t.musicxml", _musicxml_bytes(pitches), "application/xml")})
    assert r.status_code == 200
    body = r.json()
    return body, body["tabs"][0]["id"], body["tabs"][0]["tab_data"]


def _valid_note(**over):
    n = {"beat": 1.0, "pos": 0.0, "pitch": "E4", "duration": 1.0, "string": 1, "fret": 0,
         "finger": 0, "rhythm": "↓", "source": "user_edit"}
    n.update(over)
    return n


def _payload(notes, **over):
    td = {"tempo": 120, "time_signature": "4/4", "notes": notes}
    td.update(over)
    return {"tab_data": td}


def test_valid_edit_is_saved_and_unknown_fields_are_dropped(client):
    _, tab_id, tab_data = _upload(client, ["C4", "D4", "E4", "G4"])
    body = _payload([_valid_note(zararli="x")], ekstra={"a": 1})
    r = client.put(f"/api/tab/{tab_id}/edit", json=body)
    assert r.status_code == 200
    saved = client.get(f"/api/tab/{r.json()['id']}").json()["tab_data"]
    assert saved["notes"][0]["fret"] == 0
    assert "zararli" not in saved["notes"][0] and "ekstra" not in saved


def test_frontend_style_payload_is_accepted(client):
    # Frontend {...tabData, notes} gönderir: sistemin ürettiği tab_data aynen geri gönderilebilmeli.
    _, tab_id, tab_data = _upload(client, ["C4", "E4", "G4", "B4"])
    r = client.put(f"/api/tab/{tab_id}/edit", json={"tab_data": tab_data})
    assert r.status_code == 200


@pytest.mark.parametrize("bad", [
    {"notes": [{"foo": 1}]},                                   # zorunlu alanlar yok
    {"notes": [_valid_note(string=9)]},                         # tel aralık dışı
    {"notes": [_valid_note(fret=-1)]},
    {"notes": [_valid_note(finger=7)]},
    {"notes": [_valid_note(rhythm="x")]},
    {"notes": [_valid_note(pitch="A" * 50)]},
    {"notes": [_valid_note(duration=1e9)]},
    {"notes": "metin"},
    {"notes": [_valid_note()], "tempo": 99999},
    {"notes": [_valid_note()], "time_signature": "<script>"},
])
def test_invalid_edit_is_rejected_and_nothing_is_saved(client, bad):
    body, tab_id, _ = _upload(client, ["C4", "D4", "F4", "A4"])
    r = client.put(f"/api/tab/{tab_id}/edit", json={"tab_data": bad})
    assert r.status_code == 422
    with SessionLocal() as db:
        saved = db.query(TabVersion).filter(
            TabVersion.upload_id == body["upload_id"], TabVersion.source == "user_edit").count()
    assert saved == 0


def test_missing_tab_data_is_rejected(client):
    _, tab_id, _ = _upload(client, ["D4", "E4", "F4", "G4"])
    assert client.put(f"/api/tab/{tab_id}/edit", json={}).status_code == 422
    assert client.put(f"/api/tab/{tab_id}/edit", json={"tab_data": "x"}).status_code == 422


def test_too_many_notes_is_rejected(client):
    _, tab_id, _ = _upload(client, ["E4", "F4", "G4", "A4"])
    r = client.put(f"/api/tab/{tab_id}/edit", json=_payload([_valid_note()] * (main_module.MAX_EDIT_NOTES + 1)))
    assert r.status_code == 422


def test_oversized_body_is_rejected_before_parsing(client):
    _, tab_id, _ = _upload(client, ["F4", "G4", "A4", "B4"])
    huge = {"tab_data": {"notes": [], "pad": "A" * (main_module.MAX_TAB_BODY_BYTES + 1000)}}
    assert client.put(f"/api/tab/{tab_id}/edit", json=huge).status_code == 413
    assert client.post(f"/api/tab/{tab_id}/vote", json={"type": "rate", "value": 3,
                                                         "pad": "A" * (main_module.MAX_TAB_BODY_BYTES + 1000)}).status_code == 413


def test_edit_count_per_upload_is_capped(client, monkeypatch):
    monkeypatch.setattr(main_module, "MAX_USER_EDITS_PER_UPLOAD", 2)
    _, tab_id, _ = _upload(client, ["G4", "A4", "B4", "C5"])
    body = _payload([_valid_note()])
    assert client.put(f"/api/tab/{tab_id}/edit", json=body).status_code == 200
    assert client.put(f"/api/tab/{tab_id}/edit", json=body).status_code == 200
    assert client.put(f"/api/tab/{tab_id}/edit", json=body).status_code == 429


def test_poisoned_stored_tab_does_not_break_cache_path_or_get(client):
    # Eski/zehirli bir kayıt (bozuk tab_data) veritabanında olsa bile yanıtlar bozulmamalı.
    pitches = ["A3", "C4", "E4", "A4"]
    body, tab_id, _ = _upload(client, pitches)
    with SessionLocal() as db:
        bad = TabVersion(upload_id=body["upload_id"], tab_data={"notes": [{"foo": 1}]}, source="user_edit", trust_score=0.0)
        db.add(bad)
        db.commit()
        bad_id = bad.id
    r = client.post("/api/upload", files={"file": ("t.musicxml", _musicxml_bytes(pitches), "application/xml")})
    assert r.status_code == 200 and r.json()["cache_hit"] is True
    g = client.get(f"/api/tab/{bad_id}")
    assert g.status_code == 200 and g.json()["ascii_tab"] == ""
