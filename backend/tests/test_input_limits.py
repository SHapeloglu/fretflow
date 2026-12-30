"""
OMR girdi sınırları: görüntü piksel sayısı, zip açılım boyutu/oranı ve OMR yuva/zaman aşımı.
"""
import asyncio
import io
import zipfile

import pytest
from fastapi.testclient import TestClient
from PIL import Image

import app.main as main_module
from app.services import omr_service as om
from app.services.omr_service import OMRService, InputRejected


@pytest.fixture(scope="module")
def client():
    with TestClient(main_module.app) as c:
        yield c


@pytest.fixture(autouse=True)
def _reset_rate_limits():
    main_module._rate_store.clear()
    yield
    main_module._rate_store.clear()


def _png(w, h):
    buf = io.BytesIO()
    Image.new("L", (w, h), 255).save(buf, "PNG", compress_level=1)
    return buf.getvalue()


def _bomb_mxl(size_mb):
    """Çok yüksek sıkıştırma oranlı (sıfır dolu) bir .mxl; açılınca size_mb MB olur."""
    z = io.BytesIO()
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("META-INF/container.xml",
                    '<container><rootfiles><rootfile full-path="score.xml"/></rootfiles></container>')
        zf.writestr("score.xml", b"\x00" * (size_mb * 1024 * 1024))
    return z.getvalue()


def test_image_pixel_bomb_rejected_by_api(client, monkeypatch):
    monkeypatch.setattr(om, "MAX_IMAGE_PIXELS", 10_000)
    r = client.post("/api/upload", files={"file": ("big.png", _png(200, 100), "image/png")})
    assert r.status_code == 413


def _png_header_only(w, h):
    """Yalnızca başlığı geçerli PNG: boyut w x h ilan eder, piksel verisi yoktur (dosya ~70 bayt)."""
    import struct
    import zlib

    def chunk(t, b):
        return struct.pack(">I", len(b)) + t + b + struct.pack(">I", zlib.crc32(t + b) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(b"\x00" * 16)) + chunk(b"IEND", b""))


@pytest.mark.parametrize("w,h", [(20000, 20000), (100000, 100000)])
def test_decompression_bomb_header_rejected_with_413(client, w, h):
    """Pillow'un kendi üst sınırını (2 x MAX_IMAGE_PIXELS) aşan başlık 500 değil 413 döndürmeli."""
    r = client.post("/api/upload", files={"file": ("bomb.png", _png_header_only(w, h), "image/png")})
    assert r.status_code == 413


def test_small_image_still_accepted(client):
    r = client.post("/api/upload", files={"file": ("small.png", _png(40, 40), "image/png")})
    assert r.status_code == 200


def test_zip_bomb_ratio_rejected(client):
    r = client.post("/api/upload", files={"file": ("bomb.mxl", _bomb_mxl(60), "application/vnd.recordare.musicxml")})
    assert r.status_code == 413


def test_zip_uncompressed_size_limit_rejected(monkeypatch):
    monkeypatch.setattr(om, "MAX_ARCHIVE_UNCOMPRESSED_BYTES", 1024)
    with pytest.raises(InputRejected):
        OMRService()._check_input_size(_bomb_mxl(1), ".mxl")


def test_normal_mxl_not_rejected():
    OMRService()._check_input_size(_bomb_mxl(0), ".mxl")  # 0 MB → kabul


def test_broken_image_goes_to_fallback_not_rejected(client):
    r = client.post("/api/upload", files={"file": ("broken.png", b"not really png", "image/png")})
    assert r.status_code == 200 and r.json()["source"] == "fallback"


def test_omr_slot_is_released_after_work_finishes(client, monkeypatch):
    calls = []

    def slow(file_bytes, filename):
        calls.append(filename)
        return OMRService().process_file(file_bytes, "x.txt")

    monkeypatch.setattr(main_module.omr_svc, "process_file", slow)
    for _ in range(main_module.OMR_MAX_CONCURRENT + 2):  # yuva sayısından fazla istek sırayla geçmeli
        r = client.post("/api/upload", files={"file": ("x.txt", b"hi", "text/plain")})
        assert r.status_code == 200
    assert len(calls) == main_module.OMR_MAX_CONCURRENT + 2


def test_timeout_returns_504(client, monkeypatch):
    import time
    monkeypatch.setattr(main_module, "OMR_TIMEOUT_SECONDS", 0.05)

    def stuck(file_bytes, filename):
        time.sleep(0.5)
        return OMRService().process_file(file_bytes, "x.txt")

    monkeypatch.setattr(main_module.omr_svc, "process_file", stuck)
    r = client.post("/api/upload", files={"file": ("x.txt", b"hi", "text/plain")})
    assert r.status_code == 504
