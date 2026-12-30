# BACKLOG.md — FretFlow Fikir / Özellik Havuzu

Bu dosya henüz önceliklendirilmemiş, "bir gün yapılabilir" fikirler ve özellik talepleri içindir. Bir fikir somutlaşıp sıraya girdiğinde buradan çıkar, `TASK.md`ye taşınır.

## Fikirler

Aktif iş `TASK.md`'de (OMR kalite kararı: oemer 2/10 vs OpenCV 0/10; eşik geçilmedi). Aşağıdakiler `TASK.md` "Kapsam Dışı (şimdilik)" ve oturum notlarından çıkan, henüz sıraya girmemiş işler:

### PNG/JPG görüntü pipeline'ının PDF OMR düzeltmelerinden geçirilmesi
- **Kategori:** iyileştirme
- **Neden:** Görüntü yolu ayrı ama benzer kod yolu; PDF tarafında bulunan hatalar (anahtar haritası, nota tespiti) orada da olabilir.
- **Notlar:** oemer kararı netleşince aynı motorla birleştirmek daha ucuz olabilir.

### OMR doğruluk ölçümünü sürekli hale getirmek
- **Kategori:** teknik borç / test
- **Neden:** Şu an tek sayfa, tek 10 notalık ölçüm var (2026-11-09: oemer 2/10, OpenCV 0/10). Tek örnekle karar vermek güvenilir değil; `TREBLE_MAP` fix'inin tek başına etkisi de ölçülmedi.
- **Notlar:** Referans PNG/PDF seti + beklenen pitch listesi → pytest ile doğruluk oranı; oemer ve OpenCV pipeline'ını aynı setle kıyasla.
- **Durum (2026-11-24):** Harness PR #16 ile main'de (`backend/tests/test_omr_accuracy.py`). Vaka yok; ground truth bekleniyor.

### Bağımlılık izolasyonu
- **Kategori:** teknik borç
- **Neden:** Önceki oturumda yanlış venv'de `numpy` 2.x'e yükseltme `cv2`'yi kırdı.
- **Notlar:** oemer için ayrı venv (Seçenek A) kalıcı hale gelirse servis içinden subprocess ile çağırma ve sürüm sabitleme (`numpy<2`, `scipy<1.13`).

### Tab çıktısı iyileştirmeleri
- **Kategori:** yeni özellik
- **Durum (2026-12-17):** Parmak tahmini (beam search) ve vuruş/sayım satırı PR #28 ile geldi; açık kalanlar alternatif akort ve capo.
- **Notlar:** `GuitarMappingService` için alternatif akort (Drop D, DADGAD), capo; MusicXML/MIDI yolu güvenilir olduğundan ilk orada denenebilir.

### Oy kimliği ve tekrar oy engeli (kimlik doğrulama yok)
- **Kategori:** güvenlik / yeni özellik
- **Neden:** Anonim oylar `user_id=NULL` ile yazılıyor (PR #7). Aynı kişi aynı TAB'a defalarca oy verebilir.
- **Notlar:** `tab_votes`'a bir oy kimliği kolonu (ör. IP+UA özeti) eklemek şema değişikliği gerektirir (`create_all` kolon eklemez; ALTER gerekir). Giriş sistemi için önce tasarım kararı (oturum/token).
- **Durum (2026-12-17):** Oy skoru toplama düzeltildi (PR #34, veritabanında toplama). Tekilleştirme yöntemi (tarayıcı token'ı mı, IP+UA özeti mi) sahibinin kararını bekliyor; token önerilir.

### Bağımlılık güncellemeleri (güvenlik) — kısmen kapandı (2026-12-30)
- **Kategori:** güvenlik / teknik borç
- **Durum:** `starlette` 0.37.2 → **1.3.1**, `fastapi` 0.111.0 → **0.133.0** ve `python-multipart` 0.0.9 → **0.0.31** yükseltildi (PR #39) ve **üretime dağıtıldı, doğrulandı** (2026-12-30 15:15; SESSION.md §27). Geri dönüş yedeği sunucuda: `/opt/fretflow/pip_freeze_oncesi_20261230151506.txt`.
- **Pillow (2026-12-30):** 10.3.0 → **13.0.0** yükseltildi (PR #41) ve **üretime dağıtıldı, doğrulandı** (2026-12-30 15:35; SESSION.md §28). Geri dönüş yedeği sunucuda: `/opt/fretflow/pip_freeze_oncesi_20261230153552.txt`. Aynı dağıtımla görüntü başlığı `DecompressionBombError` → 500 hatası da 413'e çevrildi (PR #42). OSV'de 86 kayıttan 85'i 13.0.0'da kapanıyor; kalan 1 (`ImageMath`, `CVE-2026-137940`) için henüz düzeltme yok, kod `ImageMath` kullanmıyor.
- **Kalan:** `python-jose` 3.3.0 (kodda kullanılmıyor, kaldırma kararı); üretim venv'inde `requirements.txt` dışı paketler (`requests`, `urllib3`, `cryptography`, `jinja2`, `aiohttp`, `orjson`, `setuptools` vb.).
- **Notlar:** Temiz bir venv'de tek tek yükseltip testleri koşmak; production venv'e dokunmadan önce sunucu sahibine danışılmalı.

### Sunucu sertleştirme
- **Kategori:** güvenlik / altyapı
- **Notlar:** `fretflow.service` root olarak çalışıyor ve `MemoryMax` yok (ayrı kullanıcı + bellek/CPU sınırı). nginx'te `limit_req` ve HSTS yok. Her biri sunucu değişikliği; ayrı onay ve yedek gerekir.

### Veritabanı yedeğinin dışa kopyası
- **Kategori:** altyapı / veri güvenliği
- **Neden:** Günlük `pg_dumpall` (`/root/yedekler/postgres-ortak/`) ve restic snapshot'ı aynı sunucuda (2026-12-14 doğrulandı). Sunucu kaybında hepsi birlikte gider.
- **Notlar:** Dışa (başka makine/bulut) kopya ve geri yükleme provası. Hangi hedefin kullanılacağı sahibinin kararı.

### Async endpoint'lerde senkron DB çağrıları
- **Kategori:** teknik borç / performans
- **Notlar:** Endpoint'ler `async def` içinde senkron SQLAlchemy kullanıyor; yük altında event loop'u bloklayabilir. `def` endpoint'lere çevirmek veya async sürücüye geçmek.

### CORS (tamamlandı — PR #7, #10)
- Origin listesi `backend/app/main.py` içinde sabit (4 girdi: `fretflow.dehateknikservis.com`, `selimkilic.online`, `localhost:5173`, `127.0.0.1:5173`). Konfigürasyondan okunması isteğe bağlı iyileştirme.
- Dış alan adı `fretflow.dehateknikservis.com` yayında değil: `sites-available/fretflow` `sites-enabled`'da yok, 443 bloğu olmayan bir Let's Encrypt sertifikasına bağlı (80. port 404). CORS listesinde zararsız olarak duruyor. Karar: vhost'u açıp sertifika üretmek mi, yoksa alan adını ve CORS girdisini kaldırmak mı — sunucu sahibi seçmeli.

### Yerel PostgreSQL 16 veri kaybının araştırılması
- **Kategori:** araştırma / altyapı
- **Neden:** Yerel `main` (5432) kümesinin veri dizini yok. Kaybolma zamanı 19 Ekim – 8 Kasım arası olarak düşünülüyor, **kanıtlanamadı**.
- **Notlar:** Sunucuda inceleme sahibi tarafından yapılmalı (SESSION.md §19).

### Eski Docker `fretflow` container'ının temizlenmesi — ✅ kapandı (2026-12-30)
- **Durum:** Sunucuda `fretflow` konteyneri ve imajı yok; AutoSleep kaydı silinmiş (2026-11-25). Çakışma riski kalmadı.

### Sunucudaki kök `app/` ve `smart-tab/` eski kopyaları
- **Kategori:** teknik borç / güvenlik
- **Neden:** `/opt/fretflow/app/` ve `/opt/fretflow/smart-tab/` repoda PR #1 ile kaldırıldı ama sunucuda duruyor. Sunucudaki önceki bir denetim notuna göre `smart-tab` yapılandırmasında gömülü bir DB varsayılanı bulunuyor (değer bu dokümanda yok).
- **Notlar:** Çalışan servis yalnızca `/opt/fretflow/backend` kullanıyor. Silmeden önce yedek ve sahip onayı gerekir; gömülü bilgi varsa ilgili rol parolasının değiştirilmesi değerlendirilmeli.

### systemd `postgresql.service` (sarmalayıcı)
- **Kategori:** teknik borç / altyapı
- **Neden:** `fretflow` unit'inden bağımlılık kaldırıldı (2026-11-09), ama `postgresql.service` hâlâ `active` (2026-12-30: `disabled`, yani açılışta başlamaz). Uygulama bu yerel kümeyi kullanmıyor.
- **Notlar:** Servisi `disable`/`stop` etmek ya da kümeyi tamamen temizlemek sunucu sahibinin kararı. Önce yerel küme/veri dizini kaybının araştırılması (yukarıdaki madde) önerilir.

### Kullanılmayan requirements paketleri
- **Kategori:** teknik borç
- **Neden:** `python-jose`, `passlib[bcrypt]`, `alembic`, `httpx` `requirements.txt`'te, ama kodda kullanılmıyor (kimlik doğrulama ve migrasyon henüz yok).
- **Notlar:** Kimlik doğrulama işi başlayınca kullanılacak; o zamana kadar kaldırılabilir. Production venv'ini değiştirmeden önce sunucu sahibine danışılmalı.

### Sunucudaki `.env` yedeklerinin temizlenmesi
- **Kategori:** teknik borç / güvenlik
- **Neden:** `/opt/fretflow/backend/.env.bak_20261109095730` gibi yedekler gizli değer içerir.
- **Notlar:** Silmeden önce gerekiyorsa güvenli bir yere alınmalı; dosya izinleri kontrol edilmeli. (`main.py.bak_*` ve unit `.bak_*` dosyaları gizli değer içermez; bunlar ayrı bir karar.)

### Reboot testi (açılış doğrulaması) — ✅ kapandı (2026-12-30)
- **Durum:** Sunucu 2026-12-30 13:08'de planlanmadan yeniden başladı; `fretflow` boot'tan ~54 sn sonra kendiliğinden kalktı, `/health` 200, DB yanıt veriyor (SESSION.md §26). Ayrı bir planlı test gerekmiyor.

### Sunucunun ani yeniden başlamasının nedeni (2026-12-30) ve 2026-12-26 servis yeniden başlaması
- **Kategori:** altyapı / izleme
- **Neden:** 2026-12-30 13:08:52'deki yeniden başlamadan önceki boot'un günlüğü kapanış dizisi olmadan bitiyor (ani sıfırlama gibi). 2026-12-26 06:42'deki `fretflow` servis yeniden başlamasının nedeni de bilinmiyor; ikisinin ilişkisi bilinmiyor.
- **Notlar:** Sağlayıcı panelinden/olay bildiriminden bakılması sunucu sahibinin işi. Tekrarlarsa `journalctl --list-boots` ve `last -x reboot` ile zaman çizelgesi çıkarılabilir. `fretflow.service` `Restart=always` ve `enabled` olduğu için servis kendiliğinden kalkıyor; veri kaybı gözlenmedi.

## Tur 2 — açık bulgular (2026-11-19)

Yüksek öncelikli olanlar PR #14 ile kapandı. Kalanlar (dosya:satır, 2026-11-19 kodu):

### PDF/görüntü ritmi (duration ve beat)
- **Kategori:** iyileştirme (en büyük doğruluk kazancı)
- **Durum (2026-11-30):** PDF yolunda süre tahmini eklendi (`_pdf_note_duration`): dolu baş → çeyrek, boş baş + kuyruk → yarım, boş baş → bütün. Beat, süreden türetilen ölçü içi konumdan hesaplanıyor. Sentetik testlerle doğrulandı (`tests/test_pdf_duration.py`).
- **Açık:** Bayraklı/kirişli sekizlikler çeyrek olarak çıkar; eşikler (`PDF_FILLED_HEAD_RATIO`) gerçek nota görüntüleriyle ayarlanmalı; `_build_music_data` (görüntü yolu) hâlâ 1.0 yazıyor.
- **Notlar:** Doğruluk ölçümü için OMR ölçüm seti (aşağıdaki madde) gerekli.

### PDF çok sayfalı ve staff sınırı
- **Kategori:** iyileştirme
- **Neden:** `doc[0]` (process_pdf) yalnızca 1. sayfa; `treble_staffs[:4]` (`_detect_treble_staffs` sonu) fazlasını atar.
- **Notlar:** Sessiz kırpma; uyarı veya çoklu sayfa desteği gerekir.

### PDF bellek ve süre limitleri
- **Kategori:** dayanıklılık
- **Neden:** 3x render (`get_pixmap` matrix 3.0) büyük sayfada bellek kullanır; render için boyut tavanı yok. tesseract çağrılarında (`_detect_tempo`, `_detect_time_signature`, `*_pdf` varyantları) timeout yok.
- **Notlar:** `pytesseract` `timeout=` parametresi; render için piksel tavanı.

### Akor ve nota elemesi
- **Kategori:** iyileştirme
- **Neden:** Aynı x konumundaki notalar tek nota sayılıyor (x-only dedupe, `_detect_notes_in_staff` ~711–715); pitch adımı sınırlanıyor (clamp, ~707–708). Hiçbiri test edilmedi.

### Sabit anahtar `C` ve print loglama
- **Kategori:** teknik borç
- **Neden:** `'key': 'C'` her yolda sabit; `print(...)` ile hata yazılıyor (logging yok).

### X-Real-IP güveni (A3-01) — kapatıldı (2026-11-25)
- **Kategori:** güvenlik (kapatıldı)
- **Neden:** Rate limit `x-real-ip` başlığına güveniyordu (`main.py` `rate_limit`). Sunucuda salt okunur kontrol edildi: `/etc/nginx/sites-enabled/selimkilic.online` içindeki `location /api` bloğu `proxy_set_header X-Real-IP $remote_addr;` ile istemcinin gönderdiği değeri üzerine yazıyor. Bu vhost üzerinden rate limit atlatılamaz.
- **Açık not:** `/etc/nginx/sites-available/fretflow` dosyası ayrı bir domain için (`fretflow.dehateknikservis.com`) var; aktif olup olmadığı ve başlık ayarı doğrulanmadı. Domain kaldırılırsa bu dosya da temizlenmeli.

### Verifier gözlemi: autoflush (kapatıldı)
- **Kategori:** hata (giderildi)
- **Neden:** `database.py:7` `autoflush=False`; `vote_tab` yeni oyu flush etmeden sorguladığı için skor bir oy geride kalıyordu. Test: `backend/tests/test_vote_scores.py` (fix öncesi 2 kırmızı, sonrası yeşil). Düzeltme: `vote_tab` içinde `db.add(db_vote)` sonrası `db.flush()`. `edit_tab` ve `get_tab` gözden geçirildi: yeni kayıttan sonra sorgu yapmıyor, aynı hata yok. Upload yolunda `add` sonrası `flush` zaten var.

### Tur 2 ölçüm seti
- **Kategori:** test
- **Notlar:** Birkaç sayfalık referans PDF/PNG + beklenen pitch/süre listesi; pytest ile doğruluk. Harness PR #16 ile geldi; vaka ekleme kılavuzu `backend/tests/omr_cases/README.md`.

### PDF/SVG çok sistemli tespit
- **Kategori:** iyileştirme (en büyük kapsam açığı)
- **Durum (2026-12-13):** Yalnızca 1. sistem okunuyor. Sayfadaki diğer sistemler tespit edilmiyor; TAB sistemi de grand-staff eşleştirmesi (`_detect_treble_staffs`) ile tesadüfen düşüyor, kural olarak değil.
- **Notlar:** Sistem sınırlarını ve sayfa kaydırmasını ayrı ele almak gerekir; `treble_staffs[:4]` kısıtı da kaldırılmalı.

### Kirişli sekizlik süreleri (PDF/SVG)
- **Kategori:** iyileştirme
- **Durum (2026-12-13):** Kirişli sekizlikler 1.0 (çeyrek) olarak okunuyor. Kiriş (kalın yatay bağlantı) tespiti yok.
- **Notlar:** Kiriş tespiti, `_pdf_note_duration` içinde kuyruk bandından ayrı bir kontrolle yapılabilir.

### Yanlış bütün nota tespiti (PDF/SVG)
- **Kategori:** hata
- **Durum (2026-12-13):** Gerçek skorun 5. ölçüsü başında bir nota 4.0 (bütün nota) olarak çıkıyor. Muhtemelen boş olmayan bir blob, kafa gibi değerlendiriliyor.
- **Notlar:** Gerçek skor için `omr_cases` vakası eklenip ölçülmeli.

## Koddaki TODO / FIXME Notları

_(kodda TODO/FIXME notu bulunamadı)_

## Ekleme Şablonu

```markdown
### Başlık

- **Kategori:** yeni özellik / iyileştirme / teknik borç / araştırma
- **Neden istendi:** kısa gerekçe
- **Notlar:** büyüklük tahmini, bağımlılıklar, riskler
```
