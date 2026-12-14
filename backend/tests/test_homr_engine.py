"""
homr sarmalayıcısı testleri. Gerçek homr çalıştırılmaz; sahte (shell) bir betik kullanılır.
Kapalı/hatalı durumlarda mevcut OMR hattının bozulmadığını da doğrular.
"""
import os
import stat

import fitz
import pytest

from app.services import homr_engine
from app.services.homr_engine import HOMR_BIN_ENV, homr_binary, run_homr
from app.services.omr_service import OMRService

MUSICXML = """<?xml version="1.0" encoding="UTF-8"?>
<score-partwise version="3.1">
  <part-list><score-part id="P1"><part-name>Voice</part-name></score-part></part-list>
  <part id="P1">
    <measure number="1">
      <attributes><divisions>1</divisions><key><fifths>0</fifths></key>
        <time><beats>4</beats><beat-type>4</beat-type></time>
        <clef><sign>G</sign><line>2</line></clef></attributes>
      <note><pitch><step>E</step><octave>5</octave></pitch><duration>1</duration><type>quarter</type></note>
      <note><pitch><step>F</step><octave>5</octave></pitch><duration>2</duration><type>half</type></note>
    </measure>
  </part>
</score-partwise>
"""


def _script(tmp_path, body: str):
    path = tmp_path / "fake_homr"
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


@pytest.fixture
def xml_file(tmp_path):
    p = tmp_path / "expected.musicxml"
    p.write_text(MUSICXML)
    return str(p)


def _pdf_bytes():
    doc = fitz.open()
    doc.new_page(width=300, height=200)
    return doc.tobytes()


def test_disabled_when_env_unset(monkeypatch):
    monkeypatch.delenv(HOMR_BIN_ENV, raising=False)
    assert homr_binary() is None

    def boom(*a, **k):
        raise AssertionError("homr çalıştırılmamalı")
    monkeypatch.setattr(homr_engine.subprocess, "run", boom)
    assert run_homr(b"png") is None


def test_missing_binary_is_disabled(monkeypatch, tmp_path):
    monkeypatch.setenv(HOMR_BIN_ENV, str(tmp_path / "yok"))
    assert homr_binary() is None
    assert run_homr(b"png") is None


def test_returns_musicxml_from_fake_homr(monkeypatch, tmp_path, xml_file):
    monkeypatch.setenv("FAKE_XML", xml_file)
    monkeypatch.setenv(HOMR_BIN_ENV, _script(tmp_path, 'cat "$FAKE_XML" > page.musicxml\n'))
    assert run_homr(b"png") == MUSICXML.encode()


def test_nonzero_exit_returns_none(monkeypatch, tmp_path):
    monkeypatch.setenv(HOMR_BIN_ENV, _script(tmp_path, "exit 3\n"))
    assert run_homr(b"png") is None


def test_missing_output_returns_none(monkeypatch, tmp_path):
    monkeypatch.setenv(HOMR_BIN_ENV, _script(tmp_path, "exit 0\n"))
    assert run_homr(b"png") is None


def test_timeout_returns_none(monkeypatch, tmp_path):
    monkeypatch.setenv(HOMR_BIN_ENV, _script(tmp_path, "sleep 5\n"))
    assert run_homr(b"png", timeout=1) is None


def test_pdf_path_uses_homr_result(monkeypatch, tmp_path, xml_file):
    monkeypatch.setenv("FAKE_XML", xml_file)
    monkeypatch.setenv(HOMR_BIN_ENV, _script(tmp_path, 'cat "$FAKE_XML" > page.musicxml\n'))
    data = _pdf_bytes()
    result = OMRService().process_file(data, "nota.pdf")
    assert result["omr_data"]["source"] == "homr_omr"
    assert [n["pitch"] for n in result["omr_data"]["notes"]] == ["E5", "F5"]
    assert [n["duration"] for n in result["omr_data"]["notes"]] == [1.0, 2.0]


def test_pdf_path_falls_back_on_garbage_output(monkeypatch, tmp_path):
    # Geçersiz MusicXML: homr sonucu reddedilmeli, fallback örnek notalara dönülmemeli
    # ama mevcut PDF hattı devreye girmeli (sahte çıktı kabul edilmez).
    monkeypatch.setenv(HOMR_BIN_ENV, _script(tmp_path, 'echo "bu xml degil" > page.musicxml\n'))
    result = OMRService()._parse_pdf_with_homr(_pdf_bytes())
    assert result is None
