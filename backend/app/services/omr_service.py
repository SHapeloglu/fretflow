"""
OMR Service — Smart TAB Engine (Hibrit Pipeline)

Giriş formatları ve pipeline:
  MusicXML (.xml, .musicxml) → music21 parse  ← en doğru
  MIDI     (.mid, .midi)     → music21 parse  ← tempo + nota
  PNG/JPG  (.png, .jpg)      → opencv OMR     ← basit notalar
  PDF      (.pdf)            → görüntüye çevir + opencv OMR

Katman 1 (Notadan Okunan): Pitch, Duration, Tempo, Time Signature
Katman 2 (Sistem Üretilen): Fingering, String, Ritim ↓↑
"""
import hashlib
import itertools
import math
import re
import tempfile
import os
from pathlib import Path
from typing import Optional, Tuple

import logging

import numpy as np
import cv2

from app.services.homr_engine import homr_binary, run_homr

# ── Müzik sabitleri ──────────────────────────────────────────────
logger = logging.getLogger(__name__)

MIDI_NAMES = ['C','C#','D','D#','E','F','F#','G','G#','A','A#','B']
# Önbellek sürümü: nota çıkarımı/yerleşim kuralları değiştiğinde artırılır. Hash'e
# eklendiği için eski kayıtlar artık eşleşmez ve dosya yeniden işlenir (eski satırlar silinmez).
OMR_CACHE_VERSION = 'v2'


def _file_hash(file_bytes: bytes) -> str:
    """Dosya içeriğinden önbellek anahtarı (sürüm dahil)."""
    return hashlib.sha256(f'{OMR_CACHE_VERSION}:'.encode() + file_bytes).hexdigest()[:16]
# Dolu nota başı: kutu içindeki koyu piksel oranı bu değerin üstündeyse dolu sayılır.
PDF_FILLED_HEAD_RATIO = 0.6
# Nota çizgisi aralığı hedefi (px): tespit kuralının ortasına denk gelir.
TARGET_STAFF_SPACING_PX = 20.0
# PDF sayfası render edilirken en fazla bu kadar piksel (gri, ~25 MB). Büyük sayfalarda
# zoom bu bütçeye göre düşürülür; böylece dev bir sayfa bellek tüketemez.
MAX_RENDER_PIXELS = 25_000_000
# Görüntü girdisi için en büyük piksel sayısı (decode'dan önce, başlıktan kontrol edilir).
MAX_IMAGE_PIXELS = 25_000_000
# Zip (.mxl) arşivinin açıldığında en fazla bu kadar bayt olabilir ve sıkıştırma oranı bu değeri aşamaz.
MAX_ARCHIVE_UNCOMPRESSED_BYTES = 50 * 1024 * 1024
MAX_ARCHIVE_RATIO = 100
DEFAULT_RENDER_ZOOM = 3.0

TREBLE_MAP = {
    -4:('A',3,57), -3:('B',3,59), -2:('C',4,60), -1:('D',4,62),
     0:('E',4,64),  1:('F',4,65),  2:('G',4,67),  3:('A',4,69),
     4:('B',4,71),  5:('C',5,72),  6:('D',5,74),  7:('E',5,76),
     8:('F',5,77),  9:('G',5,79), 10:('A',5,81), 11:('B',5,83),
    12:('C',6,84),
}


def _head_center_y(cnt, mask_src, x, y, w, h, fallback):
    """Nota başının dikey merkezini (kutu koordinatı) döndürür; sap satırlarını dışarıda bırakır."""
    mask = np.zeros(mask_src.shape, np.uint8)
    cv2.drawContours(mask, [cnt], -1, 255, -1)
    sub = cv2.bitwise_and(mask, mask_src)[y:y+h, x:x+w]
    row_counts = np.count_nonzero(sub, axis=1)
    if row_counts.size == 0 or row_counts.max() == 0:
        return fallback
    rows = np.where(row_counts >= max(2, 0.5 * row_counts.max()))[0]
    if rows.size == 0:
        return fallback
    return int(round(y + rows.mean()))


def _measure_quarters(time_sig: str) -> float:
    """Ölçü uzunluğunu çeyrek nota cinsinden döndürür (4/4 → 4.0, 6/8 → 3.0)."""
    try:
        num, den = (int(x) for x in time_sig.split('/'))
        return num * 4.0 / den
    except (ValueError, ZeroDivisionError):
        return 4.0


class InputRejected(Exception):
    """Girdi, işlenmeden önce güvenlik sınırlarını aştığında fırlatılır (API 413 döner)."""


class OMRService:
    """
    Hibrit OMR servisi.
    Giriş formatına göre en uygun pipeline'ı otomatik seçer.
    """

    def process_file(self, file_bytes: bytes, filename: str) -> dict:
        """
        Ana giriş noktası. Dosya uzantısına göre doğru parser'ı çağırır.
        """
        ext = Path(filename).suffix.lower()
        self._check_input_size(file_bytes, ext)

        if ext in ('.xml', '.musicxml', '.mxl'):
            return self._parse_musicxml(file_bytes, suffix=ext if ext == '.mxl' else '.musicxml')
        elif ext in ('.mid', '.midi'):
            return self._parse_midi(file_bytes)
        elif ext == '.pdf':
            return self._parse_pdf(file_bytes)
        elif ext in ('.png', '.jpg', '.jpeg', '.webp'):
            return self._parse_image(file_bytes)
        elif ext == '.svg':
            return self._parse_svg(file_bytes)
        else:
            return self._fallback()

    @staticmethod
    def _check_input_size(file_bytes: bytes, ext: str) -> None:
        """
        Açmadan önce kaynak boyutunu kontrol eder: görüntü piksel sayısı (başlıktan) ve
        zip arşivi açılım boyutu/oranı. Sınır aşılırsa InputRejected fırlatır.
        """
        if ext in ('.png', '.jpg', '.jpeg', '.webp'):
            from PIL import Image, UnidentifiedImageError
            import io
            try:
                w, h = Image.open(io.BytesIO(file_bytes)).size  # yalnızca başlık okunur, piksel decode edilmez
            except (UnidentifiedImageError, OSError):
                return  # bozuk görüntü; mevcut akış fallback döndürür
            except Image.DecompressionBombError:
                # Pillow'un kendi üst sınırını (2 x MAX_IMAGE_PIXELS) aşan başlık Image.open içinde
                # fırlar ve OSError değildir; yakalanmazsa istek 500 döner.
                raise InputRejected('Görüntü çok büyük (boyut sınırı aşıldı)')
            if w * h > MAX_IMAGE_PIXELS:
                raise InputRejected(f'Görüntü çok büyük ({w}x{h} piksel)')
        elif ext == '.mxl' or file_bytes[:2] == b'PK':
            import io
            import zipfile
            try:
                with zipfile.ZipFile(io.BytesIO(file_bytes)) as zf:
                    infos = zf.infolist()
            except zipfile.BadZipFile:
                return  # zip değilse mevcut akış hatayı yönetir
            total = sum(i.file_size for i in infos)
            packed = sum(i.compress_size for i in infos)
            if total > MAX_ARCHIVE_UNCOMPRESSED_BYTES:
                raise InputRejected('Arşiv açılınca çok büyük')
            if packed and total / packed > MAX_ARCHIVE_RATIO:
                raise InputRejected('Arşiv sıkıştırma oranı şüpheli')

    # ── MusicXML Parser (en doğru yol) ───────────────────────────

    def _parse_musicxml(self, file_bytes: bytes, suffix: str = '.musicxml') -> dict:
        """
        music21 ile MusicXML parse eder.
        Pitch, duration, tempo, time signature, key hepsini okur.
        """
        try:
            from music21 import converter, tempo as m21tempo, meter, key as m21key

            with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as f:
                f.write(file_bytes)
                tmp_path = f.name
            try:
                score = converter.parse(tmp_path)
            finally:
                os.unlink(tmp_path)  # parse hata verse de geçici dosya silinir

            # Tempo
            tempo_val = 120
            tempos = score.flatten().getElementsByClass(m21tempo.MetronomeMark)
            if tempos:
                t = list(tempos)[0]
                if t.number:
                    tempo_val = int(t.number)

            # Time signature
            time_sig = '4/4'
            meters = score.flatten().getElementsByClass(meter.TimeSignature)
            if meters:
                ts = list(meters)[0]
                time_sig = f'{ts.numerator}/{ts.denominator}'

            # Notalar (sadece treble clef / ilk part)
            notes = []
            target_part = score.parts[0] if score.parts else score
            beat = 1.0
            measure_ql = _measure_quarters(time_sig)

            for element in target_part.flatten().notes:
                # Tekli nota
                if hasattr(element, 'pitch'):
                    pitch = str(element.pitch.name) + str(element.pitch.octave)
                    midi = element.pitch.midi
                    dur = float(element.duration.quarterLength)
                    offset = float(element.offset)
                    beat = (offset % measure_ql) + 1.0

                    notes.append({
                        'pitch': pitch,
                        'midi': midi,
                        'duration': dur,
                        'beat': round(beat, 2),
                        'pos': round(offset, 3),
                    })
                # Akor - en yüksek notayı al (melodi)
                elif hasattr(element, 'pitches') and element.pitches:
                    top = max(element.pitches, key=lambda p: p.midi)
                    pitch = str(top.name) + str(top.octave)
                    midi = top.midi
                    dur = float(element.duration.quarterLength)
                    offset = float(element.offset)
                    beat = (offset % measure_ql) + 1.0

                    notes.append({
                        'pitch': pitch,
                        'midi': midi,
                        'duration': dur,
                        'beat': round(beat, 2),
                        'pos': round(offset, 3),
                    })

            omr_data = {
                'tempo': tempo_val,
                'time_signature': time_sig,
                'key': None,
                'notes': notes,
                'source': 'musicxml',
            }
            return {'music_hash': self._hash(omr_data), 'omr_data': omr_data}

        except Exception as e:
            logger.warning('MusicXML parse hatası: %s', e)
            return self._fallback()

    # ── MIDI Parser ───────────────────────────────────────────────

    def _parse_midi(self, file_bytes: bytes) -> dict:
        """
        music21 ile MIDI parse eder.
        Tempo ve nota sürelerini doğru okur.
        """
        try:
            from music21 import converter, tempo as m21tempo, meter

            with tempfile.NamedTemporaryFile(suffix='.mid', delete=False) as f:
                f.write(file_bytes)
                tmp_path = f.name
            try:
                score = converter.parse(tmp_path)
            finally:
                os.unlink(tmp_path)  # parse hata verse de geçici dosya silinir

            # Tempo
            tempo_val = 120
            tempos = score.flatten().getElementsByClass(m21tempo.MetronomeMark)
            if tempos:
                t = list(tempos)[0]
                if t.number:
                    tempo_val = int(t.number)

            # Time signature
            time_sig = '4/4'
            meters = score.flatten().getElementsByClass(meter.TimeSignature)
            if meters:
                ts = list(meters)[0]
                time_sig = f'{ts.numerator}/{ts.denominator}'

            notes = []
            measure_ql = _measure_quarters(time_sig)
            target_part = score.parts[0] if score.parts else score

            for element in target_part.flatten().notes:
                if hasattr(element, 'pitch'):
                    pitch = str(element.pitch.name) + str(element.pitch.octave)
                    midi = element.pitch.midi
                    dur = float(element.duration.quarterLength)
                    offset = float(element.offset)
                    beat = (offset % measure_ql) + 1.0
                    notes.append({
                        'pitch': pitch, 'midi': midi,
                        'duration': dur, 'beat': round(beat, 2),
                        'pos': round(offset, 3),
                    })
                elif hasattr(element, 'pitches') and element.pitches:
                    top = max(element.pitches, key=lambda p: p.midi)
                    pitch = str(top.name) + str(top.octave)
                    notes.append({
                        'pitch': pitch, 'midi': top.midi,
                        'duration': float(element.duration.quarterLength),
                        'beat': round((float(element.offset) % measure_ql) + 1.0, 2),
                        'pos': round(float(element.offset), 3),
                    })

            omr_data = {
                'tempo': tempo_val, 'time_signature': time_sig,
                'key': None, 'notes': notes, 'source': 'midi',
            }
            return {'music_hash': self._hash(omr_data), 'omr_data': omr_data}

        except Exception as e:
            logger.warning('MIDI parse hatası: %s', e)
            return self._fallback()

    # ── PDF Parser ────────────────────────────────────────────────

    def _parse_svg(self, file_bytes: bytes) -> dict:
        """
        SVG'yi PyMuPDF ile PDF'e çevirip PDF hattından geçirir (ek bağımlılık gerekmez).
        Önbellek anahtarı SVG'nin kendi baytlarından üretilir: PDF dönüşümü her seferinde
        değişebilen meta veri (tarih vb.) içerebildiği için ondan hash alınmaz.
        """
        import fitz
        try:
            doc = fitz.open(stream=file_bytes, filetype='svg')
            pdf_bytes = doc.convert_to_pdf()
            doc.close()
        except Exception as e:
            logger.warning('SVG okunamadı: %s', e)
            return self._fallback()
        result = self._parse_pdf(pdf_bytes)
        if result.get('source') != 'fallback':
            result['music_hash'] = _file_hash(file_bytes)
        return result

    def _parse_pdf_with_homr(self, file_bytes: bytes) -> Optional[dict]:
        """
        FRETFLOW_HOMR_BIN tanımlıysa sayfa 1'i homr ile okur (ayrı süreç, MusicXML çıktısı).
        Başarısız olursa None döner; çağıran taraf mevcut PDF hattına devam eder.
        """
        if homr_binary() is None:
            return None
        import fitz
        doc = fitz.open(stream=file_bytes, filetype='pdf')
        try:
            png = doc[0].get_pixmap(matrix=fitz.Matrix(2.5, 2.5), colorspace=fitz.csGRAY).tobytes('png')
        finally:
            doc.close()
        xml_bytes = run_homr(png)
        if not xml_bytes:
            return None
        result = self._parse_musicxml(xml_bytes, suffix='.musicxml')
        # _parse_musicxml hata durumunda örnek notalı fallback döndürür; yalnızca gerçek okumayı kabul et.
        omr_data = result.get('omr_data', {})
        if omr_data.get('source') != 'musicxml' or not omr_data.get('notes'):
            return None
        omr_data['source'] = 'homr_omr'
        # Önbellek anahtarı PDF baytlarından (PDF hattıyla aynı kural).
        result['music_hash'] = _file_hash(file_bytes)
        return result

    def _parse_pdf(self, file_bytes: bytes) -> dict:
        """
        PDF için gelişmiş multi-staff OMR pipeline.
        PyMuPDF ile 3x zoom, tüm treble staffları okur.
        Önce (etkinse) homr denenir, yoksa mevcut PDF hattı kullanılır.
        """
        try:
            homr_result = self._parse_pdf_with_homr(file_bytes)
            if homr_result:
                return homr_result
        except Exception as e:
            logger.warning('homr hatası, PDF hattına dönülüyor: %s', e)
        try:
            pdf_svc = PDFOMRService()
            result = pdf_svc.process_pdf(file_bytes)
            if result and result['omr_data']['notes']:
                return result
        except Exception as e:
            logger.warning('PDF OMR hatası: %s', e)
        return self._fallback()

    # ── Image / OpenCV OMR Parser ─────────────────────────────────

    def _parse_image(self, image_bytes: bytes) -> dict:
        """
        PNG/JPG için opencv tabanlı OMR pipeline.
        Basit tek sistem notalar için çalışır.
        """
        try:
            import pytesseract
            nparr = np.frombuffer(image_bytes, np.uint8)
            gray_raw = cv2.imdecode(nparr, cv2.IMREAD_GRAYSCALE)
            if gray_raw is None:
                return self._fallback()

            h, w = gray_raw.shape
            if w < 400:
                scale = 400 / w
                gray_raw = cv2.resize(gray_raw, (int(w*scale), int(h*scale)),
                                      interpolation=cv2.INTER_CUBIC)

            gray = cv2.GaussianBlur(gray_raw, (3, 3), 0)

            # Çok satırlı sistemlerde ilk treble staff'ı al
            staff_ys, spacing = self._detect_staff_lines(gray)
            if not staff_ys:
                return self._fallback()

            binary = self._binarize(gray)
            no_stems = self._remove_staff_and_stems(binary, staff_ys, spacing)
            note_heads = self._detect_note_heads(no_stems, staff_ys, spacing)
            tempo = self._detect_tempo(gray_raw, staff_top=min(staff_ys))
            time_sig = self._detect_time_signature(gray_raw, staff_ys)

            omr_data = self._build_music_data(
                note_heads, staff_ys, spacing, tempo, time_sig
            )
            omr_data['source'] = 'opencv_omr'
            return {'music_hash': self._hash(omr_data), 'omr_data': omr_data}

        except Exception as e:
            logger.warning('Image OMR hatası: %s', e)
            return self._fallback()

    # ── OpenCV pipeline metodları ─────────────────────────────────

    def _detect_staff_lines(self, gray):
        edges = cv2.Canny(gray, 30, 100)
        w = gray.shape[1]
        lines = cv2.HoughLinesP(
            edges, 1, np.pi/180,
            threshold=int(w*0.35),
            minLineLength=int(w*0.25),
            maxLineGap=25,
        )
        if lines is None:
            return [], 15

        h_lines = [l[0] for l in lines if abs(int(l[0][1])-int(l[0][3])) < 4]
        if len(h_lines) < 5:
            return [], 15

        raw_ys = sorted(set(int(l[1]) for l in h_lines))
        groups, group = [], [raw_ys[0]]
        for y in raw_ys[1:]:
            if y - group[-1] <= 5:
                group.append(y)
            else:
                groups.append(int(np.mean(group)))
                group = [y]
        groups.append(int(np.mean(group)))
        groups = sorted(groups)

        if len(groups) < 5:
            return [], 15

        staff = groups[:5]
        spacing = int(np.median(np.diff(staff)))
        return staff, max(spacing, 8)

    def _binarize(self, gray):
        _, binary = cv2.threshold(gray, 127, 255, cv2.THRESH_BINARY_INV)
        return binary

    def _remove_staff_and_stems(self, binary, staff_ys, spacing):
        kh = cv2.getStructuringElement(cv2.MORPH_RECT, (max(30, spacing*3), 1))
        no_staff = cv2.subtract(binary, cv2.morphologyEx(binary, cv2.MORPH_OPEN, kh))
        kv = cv2.getStructuringElement(cv2.MORPH_RECT, (1, spacing*2))
        return cv2.subtract(no_staff, cv2.morphologyEx(no_staff, cv2.MORPH_OPEN, kv))

    def _detect_note_heads(self, no_stems, staff_ys, spacing):
        top = min(staff_ys) - spacing*3
        bot = max(staff_ys) + spacing*2

        def find_blobs(min_h_ratio):
            cnts, _ = cv2.findContours(no_stems, cv2.RETR_EXTERNAL,
                                        cv2.CHAIN_APPROX_SIMPLE)
            notes = []
            for cnt in cnts:
                x, y, w, h = cv2.boundingRect(cnt)
                area = cv2.contourArea(cnt)
                cx, cy = x+w//2, y+h//2
                aspect = w/h if h > 0 else 0
                if (area > 15 and top < cy < bot and w > 5
                        and h > spacing*min_h_ratio and 0.6 < aspect < 5.5):
                    notes.append({'cx': cx, 'cy': cy})
            notes.sort(key=lambda n: n['cx'])
            merged, px = [], -999
            for n in notes:
                if n['cx'] - px >= spacing * 0.7:
                    merged.append(n)
                    px = n['cx']
            return merged

        primary = find_blobs(0.5)
        secondary = find_blobs(0.25)
        for n in secondary:
            if not any(abs(n['cx']-p['cx']) < spacing for p in primary):
                primary.append(n)
        primary.sort(key=lambda n: n['cx'])
        return primary

    def _y_to_pitch(self, cy, staff_ys, spacing):
        first_line_y = max(staff_ys)
        step = math.floor((first_line_y - cy) / (spacing / 2))
        step = max(-4, min(12, step))
        if step in TREBLE_MAP:
            name, octave, midi = TREBLE_MAP[step]
            return f'{name}{octave}', midi
        return 'C4', 60

    def _detect_tempo(self, gray_raw, staff_top=80) -> int:
        try:
            import pytesseract
            region = gray_raw[:max(staff_top, 20), :]
            if region.shape[0] < 5:
                return 120
            big = cv2.resize(region, (region.shape[1]*3, region.shape[0]*3),
                             interpolation=cv2.INTER_CUBIC)
            _, thresh = cv2.threshold(big, 0, 255,
                                      cv2.THRESH_BINARY + cv2.THRESH_OTSU)
            text = pytesseract.image_to_string(thresh, config='--psm 6')
            numbers = re.findall(r'\d{2,3}', text)
            valid = [int(n) for n in numbers if 40 <= int(n) <= 240]
            return valid[0] if valid else 120
        except Exception:
            return 120

    def _detect_time_signature(self, gray_raw, staff_ys) -> str:
        try:
            if not staff_ys:
                return '4/4'
            import pytesseract
            top = min(staff_ys) - 5
            bot = max(staff_ys) + 5
            left = gray_raw[max(0,top):bot, :58]
            if left.shape[0] < 5 or left.shape[1] < 5:
                return '4/4'
            big = cv2.resize(left, (left.shape[1]*6, left.shape[0]*3),
                             interpolation=cv2.INTER_CUBIC)
            _, thresh = cv2.threshold(big, 0, 255,
                                      cv2.THRESH_BINARY + cv2.THRESH_OTSU)
            text = pytesseract.image_to_string(
                thresh,
                config='--psm 6 --oem 3 -c tessedit_char_whitelist=0123456789'
            )
            digits = re.findall(r'\d', text)
            if len(digits) >= 2:
                num, den = int(digits[0]), int(digits[1])
                if 2 <= num <= 12 and den in (2, 4, 8, 16):
                    return f'{num}/{den}'
        except Exception:
            pass
        return '4/4'

    def _build_music_data(self, note_heads, staff_ys, spacing,
                          tempo, time_sig) -> dict:
        beats_per_measure = int(time_sig.split('/')[0])
        notes, beat = [], 1.0
        for n in note_heads:
            pitch, midi = self._y_to_pitch(n['cy'], staff_ys, spacing)
            if beat > beats_per_measure:
                beat = 1.0
            notes.append({
                'pitch': pitch, 'midi': midi,
                'duration': 1.0, 'beat': round(beat, 2),
            })
            beat += 1.0
        return {'tempo': tempo, 'time_signature': time_sig,
                'key': None, 'notes': notes}

    # ── Ortak yardımcılar ─────────────────────────────────────────

    def _fallback(self) -> dict:
        omr_data = {
            'tempo': 120, 'time_signature': '4/4', 'key': None,
            'source': 'fallback',
            'notes': [
                {'pitch':'E4','midi':64,'duration':1.0,'beat':1.0},
                {'pitch':'F4','midi':65,'duration':1.0,'beat':2.0},
                {'pitch':'G4','midi':67,'duration':1.0,'beat':3.0},
                {'pitch':'E4','midi':64,'duration':1.0,'beat':4.0},
            ],
        }
        return {'music_hash': self._hash(omr_data), 'omr_data': omr_data}

    def _hash(self, omr_data: dict) -> str:
        seq = [f"{n['pitch']}-{n['duration']}" for n in omr_data.get('notes', [])]
        content = (f"{omr_data.get('tempo')}-"
                   f"{omr_data.get('time_signature')}-"
                   f"{'|'.join(seq)}")
        return hashlib.sha256(f'{OMR_CACHE_VERSION}:{content}'.encode()).hexdigest()[:16]


# ── Guitar Mapping ────────────────────────────────────────────────

class GuitarMappingService:
    """Katman 2: Sistem Üretilen — fingering, string, ritim ↓↑"""
    STRING_OPEN_MIDI = [64, 59, 55, 50, 45, 40]  # e B G D A E

    # Parmak/tel yerleşimi ağırlıkları (tahmini değerlendirme için; değiştirilebilir)
    STRING_STEP_COST = 0.3     # ardışık olaylar arası tel farkı başına
    HAND_MOVE_COST = 0.6       # el pozisyonunun bir perde kayması başına
    STRETCH_COST = 2.0         # 4 perdelik pencereyi aşan her perde başına
    FRET_HEIGHT_COST = 0.03    # perde numarası başına (düşük pozisyon tercihi)
    MAX_CANDIDATES = 3         # nota başına denenecek (tel, perde) adayı
    BEAM_WIDTH = 16
    MAX_FRET = 12

    def map_notes_to_tab(self, omr_data: dict) -> dict:
        notes = omr_data.get('notes', [])
        tempo = omr_data.get('tempo', 120)
        time_sig = omr_data.get('time_signature', '4/4')
        midis = [n.get('midi') or self._pitch_to_midi(n['pitch']) for n in notes]
        placed = self._plan_fingering(notes, midis)

        tab_notes = []
        for note, m in zip(notes, placed):
            tab_notes.append({
                'beat': note['beat'],
                **({'pos': note['pos']} if 'pos' in note else {}),
                'pitch': note['pitch'],
                'duration': note['duration'],
                'string': m['string'],
                'fret': m['fret'],
                'finger': m['finger'],
                'rhythm': self._rhythm(note, time_sig),
                'source': note.get('source', 'system'),
            })

        return {'tempo': tempo, 'time_signature': time_sig, 'notes': tab_notes}

    def _candidates(self, midi):
        """Bir perde için (tel, perde) adayları; düşük perdeliler önce, en fazla MAX_CANDIDATES."""
        out = []
        for i, open_midi in enumerate(self.STRING_OPEN_MIDI):
            fret = midi - open_midi
            if 0 <= fret <= self.MAX_FRET:
                out.append((i + 1, fret))
        out.sort(key=lambda sf: sf[1])
        return out[:self.MAX_CANDIDATES]

    def _plan_fingering(self, notes, midis):
        """Tüm notalar için (tel, perde, parmak) yerleşimini ışın araması ile bulur.

        Aynı pos'ta çalınan notalar bir olay (akor) oluşturur; pos'suz (eski) veride
        her nota ayrı olaydır. Her olayda el pozisyonu p seçilir: parmak 1–4, perde
        p..p+3 aralığında olacak şekilde parmak = perde - p + 1 atanır. Açık tel
        parmak kullanmaz (0). Tel değişimi, el hareketi ve perde yüksekliği birlikte
        minimize edilir. Kesin doğruluk garantisi yoktur; tahmindir.
        """
        placed = [None] * len(notes)
        events = []  # (nota indeksleri, her nota için aday listesi)
        last_key = None
        for i, note in enumerate(notes):
            cands = self._candidates(midis[i])
            if not cands:
                placed[i] = {'string': 1, 'fret': 0, 'finger': 0}  # desteklenmeyen perde
                last_key = None
                continue
            key = ('pos', note['pos']) if 'pos' in note else None
            if key is not None and events and key == last_key:
                events[-1][0].append(i)
                events[-1][1].append(cands)
            else:
                events.append(([i], [cands]))
            last_key = key

        # Beam durumu: (maliyet, el pozisyonu, son tel (ortalama), geri izleme zinciri)
        beam = [(0.0, 1, 3.0, None)]
        for _, cand_lists in events:
            combos = [c for c in itertools.product(*cand_lists)
                      if len({s for s, _ in c}) == len(c)]
            if not combos:  # aynı telde çakışan akor: en düşük perdeli adaylarla devam
                combos = [tuple(c[0] for c in cand_lists)]
            children = {}
            for cost, p, last_s, back in beam:
                for combo in combos:
                    add, p_new = self._event_cost(combo, p, last_s)
                    new_last = sum(s for s, _ in combo) / len(combo)
                    key = (p_new, round(new_last, 2))
                    total = cost + add
                    if key not in children or total < children[key][0]:
                        children[key] = (total, p_new, new_last, (back, combo, p_new))
            beam = sorted(children.values(), key=lambda st: st[0])[:self.BEAM_WIDTH]

        # En iyi yolu geriye doğru izle
        back = min(beam, key=lambda st: st[0])[3]
        for indices, _ in reversed(events):
            prev_back, combo, p_ev = back
            for idx, (s, f) in zip(indices, combo):
                finger = 0 if f == 0 else min(4, f - p_ev + 1)
                placed[idx] = {'string': s, 'fret': f, 'finger': finger}
            back = prev_back
        return placed

    def _event_cost(self, combo, p_prev, last_s):
        """Bir olayın (akor/nota) maliyeti ve olaydaki el pozisyonu."""
        strings = [s for s, _ in combo]
        frets = [f for _, f in combo if f > 0]
        cost = self.STRING_STEP_COST * abs(sum(strings) / len(strings) - last_s)
        cost += self.FRET_HEIGHT_COST * sum(frets)
        if not frets:
            return cost, p_prev  # yalnızca açık teller: el yerinde kalır

        lo, hi = min(frets), max(frets)
        span = hi - lo
        if span > 3:
            cost += self.STRETCH_COST * (span - 3)
        # El pozisyonu zaten pencerede ise yerinde kalır; değilse en düşük
        # notaya indeks parmağı gelecek şekilde kayar.
        if hi - 3 <= p_prev <= lo:
            p = p_prev
        else:
            p = lo
            cost += self.HAND_MOVE_COST * abs(p - p_prev)
        return cost, p

    def _rhythm(self, note, time_sig):
        beat = note.get('beat', 1)
        beats = int(time_sig.split('/')[0])
        return '↓' if (beat in {1, beats//2+1} or beat == int(beat)) else '↑'

    def _pitch_to_midi(self, pitch):
        names = {'C':0,'C#':1,'D':2,'D#':3,'E':4,'F':5,
                 'F#':6,'G':7,'G#':8,'A':9,'A#':10,'B':11}
        try:
            note = pitch[:-1]
            octave = int(pitch[-1])
            return (octave + 1) * 12 + names.get(note, 0)
        except Exception:
            return 60


# ── Trust Score ───────────────────────────────────────────────────

class TrustScoreService:
    LEVEL_WEIGHTS = {'beginner': 1.0, 'intermediate': 1.5, 'advanced': 3.0}

    def compute_trust_score(self, accuracy: float, rate: float) -> float:
        return round(accuracy * 0.7 + rate * 0.3, 3)

    def get_level_weight(self, level: str) -> float:
        return self.LEVEL_WEIGHTS.get(level, 1.0)

    def classify_tab(self, tab) -> str:
        if tab.accuracy_count >= 5:
            return 'verified'
        if tab.rate_score >= 4.0 and tab.vote_count >= 3:
            return 'high_rated'
        return 'new'



class PDFOMRService:
    """
    PDF için geliştirilmiş OMR — PyMuPDF + multi-staff detection.
    Tek sistem yerine tüm treble staffları okur.
    """

    TREBLE_MAP = {
        -4:('A',3,57),-3:('B',3,59),-2:('C',4,60),-1:('D',4,62),
         0:('E',4,64), 1:('F',4,65), 2:('G',4,67), 3:('A',4,69),
         4:('B',4,71), 5:('C',5,72), 6:('D',5,74), 7:('E',5,76),
         8:('F',5,77), 9:('G',5,79),10:('A',5,81),11:('B',5,83),
        12:('C',6,84),
    }

    @staticmethod
    def _pdf_render_zoom(width_pt: float, height_pt: float) -> float:
        """Sayfa boyutuna göre render zoom'u: varsayılan 3x, ama piksel bütçesini aşmaz."""
        area = max(width_pt * height_pt, 1.0)
        limit = math.sqrt(MAX_RENDER_PIXELS / area)
        return min(DEFAULT_RENDER_ZOOM, limit)

    @staticmethod
    def _pdf_render_zoom_limit(width_pt: float, height_pt: float) -> float:
        """Piksel bütçesinin izin verdiği en büyük zoom (3x sınırı olmadan)."""
        area = max(width_pt * height_pt, 1.0)
        return math.sqrt(MAX_RENDER_PIXELS / area)

    def _render_page_gray(self, page, zoom: float):
        """Sayfayı verilen zoom ile gri tonlamalı OpenCV görüntüsüne çevirir."""
        import fitz
        import numpy as np
        pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), colorspace=fitz.csGRAY)
        nparr = np.frombuffer(pix.tobytes('png'), np.uint8)
        return cv2.imdecode(nparr, cv2.IMREAD_GRAYSCALE)

    def _estimate_staff_spacing(self, gray):
        """
        Sayfadaki çizgi aralığını (px) tahmin eder; çizgi bulunamazsa None.
        Yatay çizgi kümelerinin küçük aralıklarının medyanı alınır (nota çizgisi aralığı).
        """
        import numpy as np
        edges = cv2.Canny(gray, 30, 100)
        w = gray.shape[1]
        lines = cv2.HoughLinesP(edges, 1, np.pi/180,
            threshold=int(w*0.5), minLineLength=int(w*0.4), maxLineGap=30)
        if lines is None:
            return None
        raw_ys = sorted(set(int(l[0][1]) for l in lines if abs(int(l[0][1])-int(l[0][3])) < 4))
        if len(raw_ys) < 2:
            return None
        groups, group = [], [raw_ys[0]]
        for y in raw_ys[1:]:
            if y - group[-1] <= 8:
                group.append(y)
            else:
                groups.append(int(np.mean(group)))
                group = [y]
        groups.append(int(np.mean(group)))
        # Sayfada hem notasyon hem TAB olabilir; TAB çizgileri daha geniş aralıklıdır.
        # Tekrarlanan (en az 3 kez, ±2 px) aralıklar arasında en küçüğü alınır:
        # sistemler arası boşluklar ve TAB aralıkları bu seçimde elenir.
        gaps = [b - a for a, b in zip(groups, groups[1:]) if 5 <= b - a <= 120]
        for g_ in sorted(set(gaps)):
            same = [x for x in gaps if abs(x - g_) <= 2]
            if len(same) >= 3:
                return float(np.median(same))
        return None

    def process_pdf(self, file_bytes: bytes) -> dict:
        import fitz, hashlib
        try:
            doc = fitz.open(stream=file_bytes, filetype='pdf')
            rect = doc[0].rect
            zoom = self._pdf_render_zoom(rect.width, rect.height)
            gray_raw = self._render_page_gray(doc[0], zoom)
            # Çizgi aralığı sayfa ölçeğine göre değişir (büyük notasyon 25+ px, küçük 10 px).
            # Tespit kuralı 15–30 px aralık bekler; aralık dışındaysa zoom hedef aralığa göre yeniden ayarlanır.
            spacing_est = self._estimate_staff_spacing(gray_raw)
            if spacing_est:
                limit = self._pdf_render_zoom_limit(rect.width, rect.height)
                zoom2 = min(zoom * TARGET_STAFF_SPACING_PX / spacing_est, limit)
                if abs(zoom2 - zoom) > 0.1 * zoom:
                    zoom = zoom2
                    gray_raw = self._render_page_gray(doc[0], zoom)
            doc.close()

            import numpy as np
            gray = cv2.GaussianBlur(gray_raw, (3,3), 0)

            tempo = self._detect_tempo_pdf(gray_raw)
            time_sig = self._detect_time_sig_pdf(gray_raw)
            treble_staffs = self._detect_treble_staffs(gray)
            
            all_notes = []
            measure_ql = _measure_quarters(time_sig)
            offset = 0.0  # çeyrek nota cinsinden konum; beat ölçü içi konumdan türetilir

            for staff_ys in treble_staffs:
                spacing = int(np.mean(np.diff(staff_ys)))
                notes = self._detect_notes_in_staff(gray_raw, staff_ys, spacing)
                for n in notes:
                    all_notes.append({
                        'pitch': n['pitch'],
                        'midi': n['midi'],
                        'duration': n['duration'],
                        'beat': round((offset % measure_ql) + 1.0, 2),
                        'pos': round(offset, 3),
                    })
                    offset += n['duration']

            omr_data = {
                'tempo': tempo,
                'time_signature': time_sig,
                'key': None,
                'notes': all_notes,
                'source': 'pdf_omr',
            }
            # Hash dosyanın tamamından: yalnızca ilk sayfanın notalarından olsaydı
            # sayfa 2+ farklı iki PDF aynı önbellek kaydını paylaşırdı.
            music_hash = _file_hash(file_bytes)
            return {'music_hash': music_hash, 'omr_data': omr_data}

        except Exception as e:
            logger.warning('PDF OMR hatası: %s', e)
            return None
    
    def _group_staff_lines(self, groups):
        staves = []
        current = []
        for y in groups:
            if not current:
                current = [y]
                continue
            if len(current) < 5:
                avg_gap = np.mean(np.diff(current)) if len(current) > 1 else None
                gap = y - current[-1]
                if avg_gap is None or gap <= avg_gap * 1.6:
                    current.append(y)
                    continue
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
    def _detect_treble_staffs(self, gray):
        """
        Grand staff'ta treble clef'leri tespit eder.
        Treble ve bass arasındaki gap küçük (~200px),
        sistemler arası gap büyük (~300px+).
        """
        import numpy as np
        edges = cv2.Canny(gray, 30, 100)
        w = gray.shape[1]
        lines = cv2.HoughLinesP(edges, 1, np.pi/180,
            threshold=int(w*0.5), minLineLength=int(w*0.4), maxLineGap=30)
        if lines is None:
            return []
        h_lines = [l[0] for l in lines if abs(int(l[0][1])-int(l[0][3]))<4]
        raw_ys = sorted(set(int(l[1]) for l in h_lines))
        if not raw_ys:
            return []
        groups, group = [], [raw_ys[0]]
        for y in raw_ys[1:]:
            if y - group[-1] <= 8:
                group.append(y)
            else:
                groups.append(int(np.mean(group)))
                group = [y]
        groups.append(int(np.mean(group)))

        # 5'li gruplar = stafflar
        all_staffs = self._group_staff_lines(groups)

        # Spacing tutarlı olanları al (15-30px)
        valid = [s for s in all_staffs
                 if 15 <= int(np.mean(np.diff(s))) <= 30]

        if len(valid) < 2:
            return valid

        # Grand staff tespiti:
        # Treble-bass arası gap küçük, sistem arası gap büyük
        # Her çift staffın ilkini (treble) al
        treble_staffs = []
        i = 0
        while i < len(valid):
            treble_staffs.append(valid[i])
            # Sonraki staff bass mi? (gap < spacing*15 ise bass)
            if i+1 < len(valid):
                gap = valid[i+1][0] - valid[i][-1]
                spacing = int(np.mean(np.diff(valid[i])))
                if gap < spacing * 15:  # Bass staff, atla
                    i += 2
                else:
                    i += 1
            else:
                i += 1

        return treble_staffs[:4]

    def _pdf_note_duration(self, binary, stem_bin, x, y, w, h, spacing) -> float:
        """
        Nota başından süre (çeyrek nota cinsinden) tahmini.
        - Dolu baş → çeyrek (1.0). Kuyruklu sekizlikler (bayrak/kiriş) tespit edilmediği için çeyrek kalır.
        - Boş baş + kuyruk → ½ nota (2.0). Boş baş, kuyruk yok → bütün nota (4.0).
        Eşikler sentetik görüntülerle ayarlandı; gerçek ölçüm seti ile doğrulanmalı.
        """
        head = binary[y:y+h, x:x+w]
        fill = float(np.count_nonzero(head)) / max(head.size, 1)
        if fill >= PDF_FILLED_HEAD_RATIO:
            return 1.0
        cx = x + w // 2
        half = int(spacing * 0.8)
        y0, y1 = max(0, y - spacing*3), min(stem_bin.shape[0], y + h + spacing*3)
        band = stem_bin[y0:y1, max(0, cx-half):cx+half+1]
        has_stem = np.count_nonzero(band) >= spacing
        return 2.0 if has_stem else 4.0

    def _staff_note_start_x(self, gray_raw, staff_ys, spacing) -> int:
        """
        Nota aramasının başlayacağı x: sistemin sol kenarı + anahtar/imza payı (~7 aralık).
        Sayfa genişliğine sabit oran, ilk notaları kesebiliyordu. Çizgi bulunamazsa %15 yedek.
        """
        fallback = int(gray_raw.shape[1] * 0.15)
        rows = [y for y in staff_ys if 0 <= y < gray_raw.shape[0]]
        if not rows:
            return fallback
        dark = np.stack([gray_raw[y] < 128 for y in rows])
        line_cols = np.where(dark.sum(axis=0) >= max(3, len(rows) - 1))[0]
        if line_cols.size == 0:
            return fallback
        return int(line_cols.min() + 7 * spacing)

    def _detect_notes_in_staff(self, gray_raw, staff_ys, spacing):
        import numpy as np
        pad = spacing * 3
        y1 = max(0, min(staff_ys) - pad)
        y2 = min(gray_raw.shape[0], max(staff_ys) + pad)
        x_start = self._staff_note_start_x(gray_raw, staff_ys, spacing)
        crop = gray_raw[y1:y2, x_start:]

        _, binary = cv2.threshold(crop, 127, 255, cv2.THRESH_BINARY_INV)
        kh = cv2.getStructuringElement(cv2.MORPH_RECT, (spacing*5, 1))
        no_staff = cv2.subtract(binary, cv2.morphologyEx(binary, cv2.MORPH_OPEN, kh))
        # Nota çizgisi bir başın içinden geçince baş iki parçaya bölünüyordu; dikey kapanış boşluğu kapatır.
        close_k = cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(3, spacing//3)))
        no_staff = cv2.morphologyEx(no_staff, cv2.MORPH_CLOSE, close_k)
        kv = cv2.getStructuringElement(cv2.MORPH_RECT, (1, spacing*2))
        no_stems = cv2.subtract(no_staff, cv2.morphologyEx(no_staff, cv2.MORPH_OPEN, kv))
        # Kuyruk tespiti binary üzerinden: nota çizgileri dikey kuyruğu kesmez (no_staff'ta keser).
        stem_bin = cv2.morphologyEx(binary, cv2.MORPH_OPEN, kv)

        staff_local = [y-y1 for y in staff_ys]
        top = min(staff_local) - spacing*2
        bot = max(staff_local) + spacing*1.5
        first_line_y = max(staff_local)

        def find_blobs(min_h_ratio):
            cnts,_ = cv2.findContours(no_stems, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            notes = []
            for cnt in cnts:
                x,y,w,h = cv2.boundingRect(cnt)
                area = cv2.contourArea(cnt)
                cx,cy = x+w//2, y+h//2
                # Baş merkezi: bbox kapanış kalıntısıyla, ağırlık merkezi sapla kayabiliyor.
                # Sap 1 px genişliğinde olduğu için yalnızca geniş satırların ortalaması alınır.
                cy = _head_center_y(cnt, no_stems, x, y, w, h, cy)
                aspect = w/h if h>0 else 0
                if (area>40 and area<spacing*spacing*3 and top<cy<bot and w>8
                        and h>spacing*min_h_ratio and h<spacing*2.3 and 0.5<aspect<2.5):
                    step = round((first_line_y-cy)/(spacing/2))
                    step = max(-4, min(12, step))
                    nm,oc,midi = self.TREBLE_MAP.get(step, ('C',4,60))
                    dur = self._pdf_note_duration(binary, stem_bin, x, y, w, h, spacing)
                    notes.append({'cx':cx+x_start,'cy':cy,
                                  'pitch':f'{nm}{oc}','midi':midi,'duration':dur})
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

    def _detect_tempo_pdf(self, gray_raw) -> int:
        try:
            import pytesseract, re
            region = gray_raw[:200, :]
            big = cv2.resize(region, (region.shape[1]*2, region.shape[0]*2),
                             interpolation=cv2.INTER_CUBIC)
            _, thresh = cv2.threshold(big, 0, 255, cv2.THRESH_BINARY+cv2.THRESH_OTSU)
            text = pytesseract.image_to_string(thresh, config='--psm 6')
            numbers = re.findall(r'\d{2,3}', text)
            valid = [int(n) for n in numbers if 40<=int(n)<=240]
            return valid[0] if valid else 120
        except Exception:
            return 120

    def _detect_time_sig_pdf(self, gray_raw) -> str:
        try:
            import pytesseract, re
            region = gray_raw[300:600, :150]
            big = cv2.resize(region, (region.shape[1]*4, region.shape[0]*2),
                             interpolation=cv2.INTER_CUBIC)
            _, thresh = cv2.threshold(big, 0, 255, cv2.THRESH_BINARY+cv2.THRESH_OTSU)
            text = pytesseract.image_to_string(thresh,
                config='--psm 6 --oem 3 -c tessedit_char_whitelist=0123456789')
            digits = re.findall(r'\d', text)
            if len(digits)>=2:
                num,den = int(digits[0]),int(digits[1])
                if 2<=num<=12 and den in (2,4,8,16):
                    return f'{num}/{den}'
        except Exception:
            pass
        return '4/4'
