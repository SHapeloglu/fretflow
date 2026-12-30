# ARCHITECT.md — `omr_service.py` Mimarisi

> Bu dosya `omr_service.py`'nin yapısını anlatır. Kod değiştikçe güncellenmeli.

## Repo ve Kod Durumu (2026-12-30)

- Üretim kodu `backend/` altındadır (`backend/app/...`). Kök `app/` ve
  `smart-tab/` kaldırıldı (PR #1).
- `backend/app/services/omr_service.py` repo ve sunucuda AST düzeyinde aynı
  (sunucuda yalnızca fazladan docstring/yorum var).
- `backend/app/main.py` ve `backend/app/core/config.py` sunucuyla eşitlendi (PR #3).
  Bu dosyalardaki ayarlar OMR mimarisinin parçası değildir, ama repoda bulunur:
  - IP başına hız sınırı (upload 10/dk, edit 20/dk, vote 30/dk).
  - Swagger/OpenAPI kapalı (`docs_url=None`, `openapi_url=None`).
  - CORS allowlist (PR #7/#10): `fretflow.dehateknikservis.com` (pasif, bkz. SESSION §20),
    `selimkilic.online`, `localhost:5173`, `127.0.0.1:5173`; `allow_credentials=False`.
  - Yükleme (`POST /api/upload`, PR #13/#14): 20 MB üstü 413 (`MAX_UPLOAD_BYTES`); OMR
    `asyncio.to_thread` ile çalışır; `source == 'fallback'` ise önbellek ve DB atlanır,
    `id`/`upload_id` `None` döner. Önbellek anahtarı `v2:` önekli sha256 özetidir (PR #31).
  - Oy (`POST /api/tab/{id}/vote`): tür `rate`/`accuracy`, değer 0–5; oy
    `user_id=NULL` ile yazılır (anonim). Kimlik doğrulama yok; tekrar oy engeli yok.
- `SECRET_KEY` zorunludur (PR #4). `pymupdf==1.28.0` sabitli (PR #2).
- `requirements.txt` içinde `python-jose`, `passlib[bcrypt]` ve `alembic`
  bulunuyor ama kodda kullanılmıyor (kimlik doğrulama ve migrasyon henüz yok).
- Veritabanı şeması: `tab_votes.user_id` NULL kabul ediyor, FK `users(id)`
  duruyor. `Base.metadata.create_all` yalnızca eksik tabloyu oluşturur; kolon
  eklemez (şema değişikliği için ALTER gerekir).
- `backend/debug_omr.py` repoda da bulunur (eski notta yalnızca sunucudaydı).
- Testler: `backend/tests/` (pytest, PR #16; `requirements-dev.txt`). `test_parsers.py` ve
  `test_upload_api.py` parser ve API davranışını; `test_omr_accuracy.py` ise
  `tests/omr_cases/manifest.json` ground truth'unu sınar. Vaka yoksa atlanır.
- **Veritabanı bağlantısı (2026-11-09):** Uygulama `DATABASE_URL` ile Docker
  `postgres-ortak` (127.0.0.1:5434) içindeki `fretflow_db` veritabanına,
  `uygulama` rolüyle bağlanır. Yerel PostgreSQL 5432 kullanılmıyor. Ayrıntı: SESSION.md §19.
- Servis katmanında `OMRService`, `GuitarMappingService`, `TrustScoreService`
  ve `PDFOMRService` sınıfları vardır (dosya 1074 satır, 2026-12-30).
- **Oy skoru (PR #34):** `vote_tab` tür başına `count/sum` sorgusuyla skor hesaplar; tüm oylar
  Python'a çekilmez. Skor semantiği: `rate_score` ağırlıklı ortalama, `vote_count` yalnız beğeni,
  `accuracy_count` yalnız doğruluk oyları.
- **OMR yürütme ve sınırlar (PR #33):** `_run_omr` ile OMR `asyncio.to_thread` içinde çalışır;
  `OMR_MAX_CONCURRENT=2` yuva (5 sn içinde alınamazsa 503), `OMR_TIMEOUT_SECONDS=150` (aşılırsa 504).
  Zaman aşımında thread iptal edilmez; yuva iş bitene kadar dolu kalır. Girdi reddi (`InputRejected`)
  413 döner: görüntü piksel tavanı (`MAX_IMAGE_PIXELS`), zip açılım tavanı (`MAX_ARCHIVE_UNCOMPRESSED_BYTES`
  ve oran sınırı). Başlığı Pillow'un kendi üst sınırını (2 × `Image.MAX_IMAGE_PIXELS`, ~179 MP) aşan
  görüntüde `Image.open` içinde fırlayan `DecompressionBombError` da `InputRejected`'a çevrilir
  (`_check_input_size`; önceden yakalanmayıp 500 dönüyordu).
- **OMR önbellek anahtarı (PR #31):** `OMR_CACHE_VERSION = 'v2'`; hash `v2:` önekiyle üretilir.
  Eski sürümle üretilmiş kayıtlar yeni anahtarla eşleşmez.
- **`/edit` (PR #32):** `EditRequest` şema doğrulaması (telleri 1–6, perde 0–24, parmak 0–4,
  not sayısı en fazla 5000), gövde 1 MB ile sınırlı (aşarsa 413), upload başına 200 düzenleme (aşarsa 429).

### Parser hata davranışı

- `_parse_pdf()` ve `_parse_image()` istisna olursa ya da sonuç nota
  içermezse `_fallback()` döner (sabit 4 notalık örnek: E4 F4 G4 E4,
  `source: 'fallback'`). Bu, hatanın sessizce örnek veriye dönüştüğü anlamına
  gelir; çağıran taraf `source` alanına bakmalıdır.

## Genel Pipeline (mevcut, custom OpenCV tabanlı)

```
process_file(bytes, filename)
  ├─ .xml/.musicxml/.mxl  → _parse_musicxml()  → music21, en güvenilir
  ├─ .mid/.midi           → _parse_midi()      → music21
  ├─ .pdf                 → _parse_pdf()       → PDFOMRService (OpenCV tabanlı)
  └─ .png/.jpg/.jpeg/.webp→ _parse_image()     → OpenCV (tek sistem, basit)
```

Her yol sonunda ortak format: `{'music_hash': str, 'omr_data': {...}}`
```python
omr_data = {
    'tempo': int, 'time_signature': '4/4', 'key': 'C',
    'notes': [{'pitch': 'G4', 'midi': 67, 'duration': 1.0, 'beat': 1.0}, ...],
    'source': 'musicxml' | 'midi' | 'pdf_omr' | 'opencv_omr' | 'fallback',
}
```

## ⚠️ Mimari Değerlendirme Notu (güncel)

`.pdf` yolundaki `PDFOMRService` (aşağıda detaylı) **elle yazılmış,
sabit-eşikli bir OpenCV heuristic'i.** `TREBLE_MAP` off-by-one hatası
düzeltildi (bkz. aşağıdaki bölüm ve SESSION.md §14) ama bu, pitch
tespitinin genel güvenilirliğini garanti etmiyor — nota kafası
tespiti/merkezi hesaplama zincirinde başka kaynaklardan gelen hatalar
(gürültü/lyrics blob'larının nota sanılması, staff spacing tahmini vb.)
hâlâ olası.

**Bağımsız araştırma (bkz. SESSION.md §15):** GitHub'da benzer projeler
tarandı. `oemer` tabanlı "PDF → MusicXML" akışının makul olduğu, en az bir
bağımsız projenin (`PDF2Muse`) aynı yaklaşımı zaten üretimde kullandığı
görüldü. Ayrıca `homr` (alternatif OMR kütüphanesi) ve Audiveris/HOMR/OeMeR
karşılaştırmalı bir OMR benchmark projesi bulundu — hangi kütüphanenin
daha isabetli olduğuna dair bağımsız veri sağlıyor. **Sonuç:** custom
OpenCV heuristic'ini piksel piksel debug etmek yerine `oemer`'e geçiş
kararı güçlendi.

**Değerlendirilen alternatif:** `oemer` (hazır, deep-learning tabanlı OMR
kütüphanesi) ile değiştirmek/desteklemek. oemer görüntüden doğrudan
**MusicXML** üretir, ki bu zaten `_parse_musicxml()` üzerinden projeye
bağlanabilir (o yol `music21` ile güvenilir çalışıyor). Böylece
`PDFOMRService`'in çoğu (`_detect_treble_staffs`, `_group_staff_lines`,
`_detect_notes_in_staff`, `find_blobs`, `TREBLE_MAP`)
gereksiz hale gelebilir.

**Önerilen hedef mimari (henüz uygulanmadı; oemer kurulumu çözüldü, ancak
kabul testinde eşik geçilmedi — karar bekliyor, bkz. TASK.md):**
```
process_file(bytes, filename)
  ├─ .xml/.musicxml/.mxl  → _parse_musicxml()          → music21
  ├─ .mid/.midi           → _parse_midi()               → music21
  ├─ .pdf                 → _parse_pdf_with_oemer()     → PDF→PNG (PyMuPDF)
  │                                                        → oemer (izole
  │                                                        subprocess/venv)
  │                                                        → MusicXML çıktı
  │                                                        → _parse_musicxml()
  └─ .png/.jpg/...        → benzer şekilde oemer'e yönlendirilebilir
```
**Not:** oemer, ağır bağımlılıklara (TensorFlow/ONNX Runtime, ~200MB model
checkpoint) sahip — production venv'ine DOĞRUDAN kurulması riskli (bkz.
SESSION.md §11, §13 — iki kez yanlışlıkla production'a bulaştı). Önerilen
entegrasyon şekli: oemer'i **ayrı bir venv'de** (`/opt/oemer_venv`) tutup,
`PDFOMRService` içinden `subprocess.run([...])` ile çağırmak — bu, iki
ortamın bağımlılıklarını (production'ın kendi cv2/numpy sürümleri vs.
oemer'in gerektirdiği sürümler) birbirine karıştırmadan izole eder.

## Eski Pipeline Detayı (custom OpenCV — halen kodda mevcut, henüz kaldırılmadı)

### `OMRService`
Ana giriş noktası. `process_file()` dosya uzantısına göre doğru parser'a yönlendirir.
Tüm parser'lar hata durumunda `_fallback()`'e düşer (sabit 4 notalık örnek veri).

**Görüntü (PNG/JPG/JPEG/WEBP) yolu** `_parse_image()` → kendi yardımcı
metodlarını kullanır (PDF yolundaki `PDFOMRService` değil):
`_detect_staff_lines` → `_binarize` → `_remove_staff_and_stems` →
`_detect_note_heads` → `_detect_tempo` / `_detect_time_signature` →
`_build_music_data` (pitch dönüşümü `_build_music_data` içinde
`_y_to_pitch` ile yapılır).

**Önemli:** Görüntü yolu `_y_to_pitch` içinde **modül seviyesindeki**
`TREBLE_MAP`'i kullanır (`PDFOMRService.TREBLE_MAP` değil). Yani
`TREBLE_MAP` düzeltmesi (SESSION.md §14) PDF yolunu olduğu kadar görüntü
yolunu da etkiler. Görüntü yolunun pitch doğruluğu ayrıca ölçülmedi.

### `PDFOMRService` — pitch bugları burada, değiştirilmesi/kaldırılması değerlendiriliyor

Metodlar (satır numaraları 2026-12-30 itibarıyla): `process_pdf` (814),
`_group_staff_lines` (872), `_detect_treble_staffs` (897),
`_detect_notes_in_staff` (986), `_detect_tempo_pdf` (1044),
`_detect_time_sig_pdf` (1058). `_split_blob` PR #14 ile kaldırıldı. Satır numaraları
değişebilir; güncel yer için fonksiyon adıyla arayın.

`TREBLE_MAP` sözlüğü (hem modül seviyesinde hem `PDFOMRService` sınıfı
içinde ayrı ayrı tanımlı — ikisi de düzeltildi), staff üzerindeki "step"
(yarım-aralık adımı) değerini nota ismine çevirir:

```python
TREBLE_MAP = {
    -4:('A',3,57), -3:('B',3,59), -2:('C',4,60), -1:('D',4,62),
     0:('E',4,64),  1:('F',4,65),  2:('G',4,67),  3:('A',4,69),
     4:('B',4,71),  5:('C',5,72),  6:('D',5,74),  7:('E',5,76),
     8:('F',5,77),  9:('G',5,79), 10:('A',5,81), 11:('B',5,83),
    12:('C',6,84),
}
```

> **✅ DÜZELTİLDİ (bkz. SESSION.md §14):** Eskiden `step -1` ve `step 0`
> ikisi de `E4`'e eşleniyordu (yanlış duplikasyon), bu da staff'ın
> **altındaki tüm ledger-line notalarının** bir basamak yüksek/kaymış
> tespit edilmesine yol açıyordu. Doğru dizilim: step 0 = E4 (en alt
> çizgi), step -1 = D4 (hemen altındaki boşluk), step -2 = C4, vs. Step
> 0 ve üzeri zaten doğruydu, sadece negatif (staff altı) taraf hatalıydı.
> Gitar notasyonunda düşük perdeler çok sık staff altına düştüğü için bu,
> "sistematik pitch hatası" izleniminin büyük kısmını açıklıyor olabilir.

**Metodlar:**

1. **`process_pdf(file_bytes)`** — PyMuPDF ile 3x zoom render, OCR
   (tempo/time-sig), `_detect_treble_staffs()`, her staff için
   `_detect_notes_in_staff()`.

2. **`_detect_treble_staffs(gray)`** — Hough ile yatay çizgi bulur,
   `_group_staff_lines()` ile grupla, treble/bass ayır. **Bug #1 buradaydı,
   çözüldü.**

3. **`_group_staff_lines(groups)`** — ardışık gruplama + eksik çizgi
   enterpolasyonu (sabit `groups[i:i+5]` dilimlemesinin yerini aldı):
   ```python
   def _group_staff_lines(self, groups):
       staves = []
       current = []
       for y in groups:
           if not current:
               current = [y]; continue
           if len(current) < 5:
               avg_gap = np.mean(np.diff(current)) if len(current) > 1 else None
               gap = y - current[-1]
               if avg_gap is None or gap <= avg_gap * 1.6:
                   current.append(y); continue
           if len(current) >= 4:
               if len(current) == 4:
                   sp = int(np.mean(np.diff(current)))
                   current.append(current[-1] + sp)
               staves.append(current[:5])
           current = [y]
       if len(current) >= 4:
           if len(current) == 4:
               sp = int(np.mean(np.diff(current)))
               current.append(current[-1] + sp)
           staves.append(current[:5])
       return staves
   ```

4. **`_detect_notes_in_staff(gray_raw, staff_ys, spacing)`** — 2026-12-30 itibarıyla satır 986'da
   başlıyor. Başlangıç x'i `_staff_note_start_x(...)` ile hesaplanır (PR #26 ile eski sabit
   %15 kesimi yerine; clef alanı atlanır) — **tablo çıktılarındaki x, bu crop'un LOKAL
   koordinatı; FINAL nota listesindeki cx ise `cx+x_start` ile MUTLAK
   koordinat** (bu ayrım debug'da kafa karıştırdı, unutma).
   ```python
   def find_blobs(min_h_ratio):
       cnts,_ = cv2.findContours(no_stems, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
       notes = []
       for cnt in cnts:
           x,y,w,h = cv2.boundingRect(cnt)
           area = cv2.contourArea(cnt)
           cx,cy = x+w//2, y+h//2
           aspect = w/h if h>0 else 0
           if (area>40 and area<spacing*spacing*3 and top<cy<bot and w>8
                   and h>spacing*min_h_ratio and h<spacing*2.3 and 0.5<aspect<2.5):
               # ✅ h<spacing*2.3 (eskiden h<spacing*2, sınırda reddediyordu)
               step = math.floor((first_line_y-cy)/(spacing/2))
               step = max(-4, min(12, step))
               nm,oc,midi = self.TREBLE_MAP.get(step, ('C',4,60))
               # ✅ TREBLE_MAP artık düzeltilmiş hâliyle kullanılıyor
               notes.append({'cx':cx+x_start,'cy':cy,'pitch':f'{nm}{oc}','midi':midi})
       notes.sort(key=lambda n:n['cx'])
       merged, px = [], -999
       for n in notes:
           if n['cx']-px >= spacing*1.2:
               merged.append(n); px=n['cx']
       return merged

   primary = find_blobs(0.5)
   secondary = find_blobs(0.25)
   for n in secondary:
       if not any(abs(n['cx']-p['cx'])<spacing for p in primary):
           primary.append(n)
   primary.sort(key=lambda n:n['cx'])
   return primary
   ```
   **Durum:** `TREBLE_MAP` fix'i sonrası servis yeniden başlatıldı ve yeni
   final nota listesi eskisinden farklı/daha çeşitli pitch'ler üretiyor
   (D4, F4, G4, B4, C5, D5 gibi) — görsel overlay ile kısmen teyit edildi
   ama tam sayısal doğrulama (kabul kriteriyle) henüz yapılmadı (bkz.
   SESSION.md §14, TASK.md).

5. ~~**`_split_blob(mask_roi)`**~~ — PR #14 ile kaldırıldı (çağıran yoktu).

### `GuitarMappingService`
Katman 2: `omr_data`'daki notaları gitar string/fret/finger'a çevirir.
Pitch doğruysa bu kısım genelde sorunsuz — dokunulmadı.

### `TrustScoreService`
Tab güven skoru hesaplama — pitch doğruluğu sorunuyla doğrudan ilgisiz.

## Debug Scripti Mimarisi (`debug_omr.py`)

Servisin iç metodlarını doğrudan çağırıp ara adımları/görüntüleri dışarı verir.

**Önemli (tarihsel):** Bu scriptin `find_blobs` filtre koşulunu gösteren
tablo kısmı, gerçek servisten AYRI, kendi paralel kopyasını kullanıyordu
(satır ~65, `passes_h`) — servis fix'lenince bu kopya da ayrıca
güncellenmesi gerekti. Yeni bir filtre değişikliği yapılırsa **iki yerde**
(servis + debug script) güncellenmesi unutulmamalı, yoksa debug tablosu
yanıltıcı kalır.

**Not:** `TREBLE_MAP` için bu ayrı kopya sorunu YOK — `debug_omr.py`,
`TREBLE_MAP`'i `PDFOMRService.TREBLE_MAP` üzerinden referans olarak import
ediyor (`TREBLE_MAP = PDFOMRService.TREBLE_MAP`), yani class'taki düzeltme
otomatik olarak debug scriptine de yansıyor.

**Görsel doğrulama eklendi (bkz. SESSION.md §14):** `cv2.rectangle(overlay,
...)` satırının hemen altına her kutunun tespit edilen pitch'ini yazan bir
`cv2.putText(...)` satırı eklendi — artık overlay PNG'lerinde her nota
kutusunun üzerinde tespit edilen isim (örn. `D4`, `G4`) görünüyor, gözle
doğrulama kolaylaştı.

Tam script repoda (`backend/debug_omr.py`) ve sunucuda
(`/opt/fretflow/backend/debug_omr.py`) bulunuyor.
