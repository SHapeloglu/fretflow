"""
FretFlow Smart TAB Engine'in API giriş dosyası (FastAPI).
Uç noktalar: nota yükleme (/api/upload), TAB düzeltme, oy verme ve TAB okuma. Sağlık kontrolü: /health.
Açılışta eksik tablolar oluşturulur. OMR ve TAB üretimi app.services, veritabanı oturumu app.core.database üzerinden gelir.
Bu dosyada kimlik doğrulama (giriş) yoktur.
"""

import asyncio
import logging
import time
from collections import defaultdict
from typing import List, Literal, Optional
from fastapi import FastAPI, UploadFile, File, Depends, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.database import get_db, engine
from app.models.models import Base, SheetUpload, TabVersion, TabVote
from app.services.omr_service import OMRService, GuitarMappingService, TrustScoreService, InputRejected
from app.services.tab_renderer import render_tab

# Yüklenen dosya için en büyük boyut (bayt). Bu sınırın üstü 413 döner; OMR belleği ve süresi bu değerle sınırlanır.
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
# /api/tab/* altındaki küçük JSON istekleri (düzeltme, oy) için gövde sınırı; ayrıştırmadan önce uygulanır.
MAX_TAB_BODY_BYTES = 1024 * 1024
# Bir düzeltmedeki en fazla nota ve bir nota için kabul edilen en fazla kullanıcı düzeltmesi sürümü.
MAX_EDIT_NOTES = 5000
MAX_USER_EDITS_PER_UPLOAD = 200
# OMR işleri aynı anda en fazla bu kadar çalışır (her biri yüz MB'lar bellek kullanabilir).
OMR_MAX_CONCURRENT = 2
# Bir OMR işi bu süreyi aşarsa 504 döner. İş thread'i iptal edilemez; yuva ancak iş bitince serbest kalır.
OMR_TIMEOUT_SECONDS = 150
# Yuva bu kadar beklenip hiç boşalmazsa 503 döner.
OMR_QUEUE_WAIT_SECONDS = 5

logger = logging.getLogger(__name__)

# Eksik tabloları oluşturur, var olanlara dokunmaz. Tablo değişiklikleri (kolon ekleme vb.) bu yolla yapılmaz.
Base.metadata.create_all(bind=engine, checkfirst=True)

# Swagger/OpenAPI herkese açık olmasın (2026-10-18)
app = FastAPI(title="FretFlow Smart TAB Engine", docs_url=None, redoc_url=None, openapi_url=None)

# IP ve uç adına göre son istek zamanları. Bellekte tutulur: servis yeniden başlarsa sıfırlanır; birden çok işlem varsa her biri ayrı sayar.
_rate_store: dict = defaultdict(list)


def rate_limit(ad: str, max_istek: int, pencere: int = 60):
    """IP başına basit hız sınırı (bellekte, süreç başına). nginx X-Real-IP başlığını gönderiyor."""
    async def kontrol(request: Request):
        """
        İç kontrol: her istekte FastAPI tarafından çağrılır (Depends ile bağlanır).
        İstemci IP'sini X-Real-IP başlığından (yoksa bağlantı adresinden) alır; son 'pencere' saniyedeki istek sayısı max_istek değerine ulaşmışsa HTTP 429 fırlatır.
        Sınır aşılmamışsa bu isteği kayıt listesine ekler. TODO(kontrol): nginx X-Real-IP değerini istemciden gelenle değiştirmeden mi yazıyor, doğrulanmalı.
        """
        ip = request.headers.get("x-real-ip") or (request.client.host if request.client else "?")
        simdi = time.time()
        anahtar = f"{ad}:{ip}"
        kayitlar = [t for t in _rate_store[anahtar] if simdi - t < pencere]
        if len(kayitlar) >= max_istek:
            _rate_store[anahtar] = kayitlar
            raise HTTPException(status_code=429, detail="Çok fazla istek, biraz bekleyin",
                                headers={"Retry-After": str(pencere)})
        kayitlar.append(simdi)
        _rate_store[anahtar] = kayitlar
    return Depends(kontrol)

# CORS: yalnızca frontend'in yayınlandığı alan adı ve yerel geliştirme adresleri kabul edilir.
# Frontend /api'yi göreli yoldan çağırdığı için (aynı origin, nginx) bu liste dışarıdan erişimi kısıtlar.
# Kimlik bilgisi (cookie) kullanılmadığı için allow_credentials kapalı.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "https://fretflow.dehateknikservis.com",
        "https://selimkilic.online",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ],
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "OPTIONS"],
    allow_headers=["Content-Type"],
)

@app.middleware("http")
async def limit_tab_body(request: Request, call_next):
    """
    /api/tab/* altındaki POST/PUT isteklerinde gövde boyutunu, gövde okunmadan önce Content-Length ile sınırlar.
    nginx istekleri tamponlayıp Content-Length ilettiği için normal istemcilerde başlık her zaman vardır.
    """
    if request.method in ("POST", "PUT") and request.url.path.startswith("/api/tab/"):
        try:
            length = int(request.headers.get("content-length", ""))
        except ValueError:
            return JSONResponse({"detail": "Content-Length gerekli"}, status_code=411)
        if length > MAX_TAB_BODY_BYTES:
            return JSONResponse({"detail": "İstek gövdesi çok büyük"}, status_code=413)
    return await call_next(request)


omr_svc = OMRService()
mapping_svc = GuitarMappingService()
trust_svc = TrustScoreService()
_omr_slots = asyncio.Semaphore(OMR_MAX_CONCURRENT)


async def _run_omr(file_bytes: bytes, filename: str) -> dict:
    """
    OMR'yi yuva sınırıyla çalıştırır. Yuva, iş gerçekten bitince serbest kalır (zaman aşımında
    bile thread çalışmaya devam ederse yuva dolu kalır; böylece bellek üst sınırı aşılmaz).
    """
    try:
        await asyncio.wait_for(_omr_slots.acquire(), timeout=OMR_QUEUE_WAIT_SECONDS)
    except asyncio.TimeoutError:
        raise HTTPException(status_code=503, detail="Sunucu meşgul, lütfen biraz sonra deneyin")
    task = asyncio.ensure_future(asyncio.to_thread(omr_svc.process_file, file_bytes, filename))
    task.add_done_callback(lambda _t: _omr_slots.release())
    try:
        return await asyncio.wait_for(asyncio.shield(task), timeout=OMR_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        raise HTTPException(status_code=504, detail="Dosya işlenirken zaman aşımı oluştu")


class EditNote(BaseModel):
    """Düzeltilmiş TAB'daki tek nota. Kimlik doğrulama olmadığı için sunucu tarafında doğrulanır; bilinmeyen alanlar atılır."""
    model_config = ConfigDict(extra="ignore")
    beat: float = Field(ge=0, le=1000)
    pos: Optional[float] = Field(default=None, ge=0, le=100000)
    pitch: str = Field(max_length=8)
    duration: float = Field(ge=0, le=64)
    string: int = Field(ge=1, le=6)
    fret: int = Field(ge=0, le=24)
    finger: int = Field(ge=0, le=4)
    rhythm: Literal["↓", "↑"] = "↓"
    source: Optional[str] = Field(default=None, max_length=32)


class EditTabData(BaseModel):
    model_config = ConfigDict(extra="ignore")
    tempo: float = Field(default=120, ge=20, le=400)
    time_signature: str = Field(default="4/4", pattern=r"^\d{1,2}/\d{1,2}$")
    notes: List[EditNote] = Field(max_length=MAX_EDIT_NOTES)


class EditRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    tab_data: EditTabData


def _ascii(tab_data) -> str:
    """ASCII TAB üretir. Bozuk (eski/zehirli) bir kayıt yanıtı bozmasın diye hata durumunda boş döner."""
    try:
        return render_tab(tab_data)
    except Exception as e:
        logger.warning("ASCII TAB üretilemedi: %s", e)
        return ""


@app.get("/health")
async def health():
    """Servisin çalıştığını kontrol eder (sağlık kontrolü). Veritabanına bakmaz; {"status": "ok"} döner."""
    return {"status": "ok", "app": "FretFlow"}


@app.post("/api/upload")
async def upload_sheet(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    # Hız sınırı: IP başına dakikada en fazla 10 yükleme. Aşılırsa 429 döner.
    _hiz=rate_limit("upload", 10)
):
    """
    Nota dosyasını alır, okur ve TAB üretir. Desteklenen türler: MusicXML, MIDI, PNG/JPG, PDF, SVG.
    Aynı nota daha önce yüklendiyse kayıtlı TAB'ları döner (cache_hit=True). İlk yüklemede sistem TAB'ı üretip kaydeder.
    Tanınmayan ya da okunamayan dosyada örnek (fallback) veri döner.
    """
    # Boyut sınırı: MAX_UPLOAD_BYTES + 1 bayt okunur; fazlası varsa dosya reddedilir.
    file_bytes = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(file_bytes) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Dosya çok büyük (en fazla 20 MB)")
    # OMR senkron ve ağır bir işlem; olay döngüsünü kilitlememesi için ayrı bir iş parçacığında çalışır.
    try:
        result = await _run_omr(file_bytes, file.filename)
    except InputRejected as e:
        raise HTTPException(status_code=413, detail=str(e))
    music_hash = result["music_hash"]
    omr_data = result["omr_data"]

    # Fallback (okunamayan/tanınmayan dosya) her dosya için aynı örnek notaları ve
    # aynı hash'i üretir; önbellekte aranmaz ve kalıcı kaydedilmez, yalnızca
    # örnek TAB üretilip döner. Kayıt olmadığı için id/upload_id None'dır.
    if omr_data.get("source") == "fallback":
        tab_data = mapping_svc.map_notes_to_tab(omr_data)
        return {
            "cache_hit": False,
            "music_hash": music_hash,
            "upload_id": None,
            "source": "fallback",
            "tabs": [{
                "id": None,
                "category": "new",
                "tab_data": tab_data,
                "ascii_tab": _ascii(tab_data),
                "accuracy_score": 0.0,
                "rate_score": 0.0,
                "trust_score": 0.0,
                "vote_count": 0,
                "accuracy_count": 0,
            }],
        }

    # Hash kontrolü — topluluk cache
    existing = db.query(SheetUpload).filter(
        SheetUpload.music_hash == music_hash
    ).first()

    if existing:
        tabs = db.query(TabVersion).filter(
            TabVersion.upload_id == existing.id
        ).order_by(TabVersion.trust_score.desc()).all()

        categorized = []
        for tab in tabs:
            category = trust_svc.classify_tab(tab)
            categorized.append({
                "id": tab.id,
                "category": category,
                "tab_data": tab.tab_data,
                "ascii_tab": _ascii(tab.tab_data),
                "accuracy_score": tab.accuracy_score,
                "rate_score": tab.rate_score,
                "trust_score": tab.trust_score,
                "vote_count": tab.vote_count,
                "accuracy_count": tab.accuracy_count,
            })

        return {
            "cache_hit": True,
            "music_hash": music_hash,
            "upload_id": existing.id,
            "source": omr_data.get("source", "unknown"),
            "tabs": categorized,
        }

    # İlk yükleme — sistem üretir
    upload = SheetUpload(
        music_hash=music_hash,
        filename=file.filename,
        omr_data=omr_data,
    )
    db.add(upload)
    db.flush()

    tab_data = mapping_svc.map_notes_to_tab(omr_data)

    system_tab = TabVersion(
        upload_id=upload.id,
        tab_data=tab_data,
        source=omr_data.get("source", "system"),
        trust_score=0.0,
    )
    db.add(system_tab)
    db.commit()
    db.refresh(system_tab)

    return {
        "cache_hit": False,
        "music_hash": music_hash,
        "upload_id": upload.id,
        "source": omr_data.get("source", "unknown"),
        "tabs": [{
            "id": system_tab.id,
            "category": "new",
            "tab_data": tab_data,
            "ascii_tab": _ascii(tab_data),
            "accuracy_score": 0.0,
            "rate_score": 0.0,
            "trust_score": 0.0,
            "vote_count": 0,
            "accuracy_count": 0,
        }],
    }


@app.put("/api/tab/{tab_id}/edit")
# Hız sınırı: IP başına dakikada en fazla 20 düzeltme.
async def edit_tab(tab_id: int, edit: EditRequest, db: Session = Depends(get_db), _hiz=rate_limit("edit", 20)):
    """
    Kullanıcının düzelttiği TAB'ı yeni bir sürüm olarak kaydeder; eski sürüm silinmez.
    Gövde EditRequest şemasına uymalıdır (aksi halde 422); tempo, ölçü ve nota alanları sınırlıdır.
    TAB bulunamazsa 404; aynı nota için düzeltme sınırı aşıldıysa 429 döner. Dönüş: yeni kaydın id'si ve ASCII TAB.
    """
    original = db.query(TabVersion).filter(TabVersion.id == tab_id).first()
    if not original:
        raise HTTPException(status_code=404, detail="TAB bulunamadı")

    # Anonim düzeltmeler veritabanını şişirmesin diye nota başına sürüm sayısı sınırlıdır.
    edit_count = db.query(TabVersion).filter(
        TabVersion.upload_id == original.upload_id, TabVersion.source == "user_edit"
    ).count()
    if edit_count >= MAX_USER_EDITS_PER_UPLOAD:
        raise HTTPException(status_code=429, detail="Bu nota için düzeltme sınırına ulaşıldı")

    new_tab = TabVersion(
        upload_id=original.upload_id,
        tab_data=edit.tab_data.model_dump(exclude_none=True),
        source="user_edit",
        trust_score=0.0,
    )
    db.add(new_tab)
    db.commit()
    db.refresh(new_tab)

    return {
        "id": new_tab.id,
        "ascii_tab": _ascii(new_tab.tab_data),
        "message": "Düzeltme kaydedildi",
    }


@app.post("/api/tab/{tab_id}/vote")
# Hız sınırı: IP başına dakikada en fazla 30 oy.
async def vote_tab(tab_id: int, vote: dict, db: Session = Depends(get_db), _hiz=rate_limit("vote", 30)):
    """
    TAB'a 'rate' ya da 'accuracy' türünde oy verir ve TAB'ın puanlarını yeniden hesaplar.
    Oy değeri 0-5 arası bir sayı olmalıdır. TAB yoksa 404 döner.
    """
    tab = db.query(TabVersion).filter(TabVersion.id == tab_id).first()
    if not tab:
        raise HTTPException(status_code=404, detail="TAB bulunamadı")

    # Kimlik doğrulama yok: istemcinin bildirdiği user_level/user_id'ye güvenilmez (güven puanı manipülasyonu).
    # Tüm anonim oylar en düşük ağırlıkla sayılır.
    weight = trust_svc.get_level_weight("beginner")
    if vote.get("type") not in ("rate", "accuracy"):
        raise HTTPException(status_code=422, detail="type rate veya accuracy olmalı")
    try:
        deger = float(vote["value"])
    except (KeyError, TypeError, ValueError):
        raise HTTPException(status_code=422, detail="value sayı olmalı")
    # Puan 0-5 aralığında olmalı; NaN ve sonsuz değerler de bu kontrole takılıp reddedilir.
    if not 0 <= deger <= 5:
        raise HTTPException(status_code=422, detail="value 0-5 aralığında olmalı")

    db_vote = TabVote(
        tab_id=tab_id,
        # Anonim oy: user_id boş bırakılır. Eskiden sabit 1 yazılıyordu; users tablosunda 1 numaralı kullanıcı
        # yoksa FK hatası veriyordu. Aynı kişinin tekrar oy vermesini engellemek için oy kimliği gerekir
        # (şema değişikliği gerektirir; BACKLOG'da).
        user_id=None,
        vote_type=vote["type"],
        value=deger,
        user_level_weight=weight,
    )
    db.add(db_vote)
    # autoflush kapalı (database.py): yeni oy flush edilmezse aşağıdaki sorguda görünmez
    # ve skor bir oy geriden hesaplanır.
    db.flush()

    # Tüm oyları Python'a çekmek yerine tür başına toplamları veritabanında hesaplıyoruz
    # (oy sayısı arttıkça istek süresi lineer büyüyordu).
    toplamlar = {
        tur: (adet, ws, tw)
        for tur, adet, ws, tw in db.query(
            TabVote.vote_type,
            func.count(TabVote.id),
            func.sum(TabVote.value * TabVote.user_level_weight),
            func.sum(TabVote.user_level_weight),
        ).filter(TabVote.tab_id == tab_id).group_by(TabVote.vote_type).all()
    }
    rate_adet, rate_ws, rate_tw = toplamlar.get("rate", (0, 0, 0))
    acc_adet, acc_ws, acc_tw = toplamlar.get("accuracy", (0, 0, 0))

    if rate_adet:
        # Ağırlıklı ortalama: yüksek seviyeli kullanıcıların oyu daha çok sayılır.
        tab.rate_score = round(rate_ws / rate_tw, 2)

    if acc_adet:
        tab.accuracy_score = round(acc_ws / acc_tw, 2)
        tab.accuracy_count = acc_adet

    # vote_count yalnız beğeni (rate) oylarını sayar; doğruluk oylarının sayısı accuracy_count'tadır.
    tab.vote_count = rate_adet
    tab.trust_score = trust_svc.compute_trust_score(tab.accuracy_score, tab.rate_score)
    db.commit()

    return {
        "trust_score": tab.trust_score,
        "category": trust_svc.classify_tab(tab),
    }


@app.get("/api/tab/{tab_id}")
async def get_tab(tab_id: int, db: Session = Depends(get_db)):
    """Bir TAB sürümünü ASCII TAB, kategori ve puanlarla birlikte döner. TAB yoksa 404 döner."""
    tab = db.query(TabVersion).filter(TabVersion.id == tab_id).first()
    if not tab:
        raise HTTPException(status_code=404, detail="TAB bulunamadı")
    return {
        "id": tab.id,
        "tab_data": tab.tab_data,
        "ascii_tab": _ascii(tab.tab_data),
        "category": trust_svc.classify_tab(tab),
        "trust_score": tab.trust_score,
    }
