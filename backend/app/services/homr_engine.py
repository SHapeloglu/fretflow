"""
homr OMR motoru için ince sarmalayıcı (isteğe bağlı, varsayılan kapalı).

homr (https://github.com/liebharc/homr) AGPL-3.0 lisanslı bir ayrı programdır.
Burada kodu içe aktarmıyoruz; yalnızca ayrı bir süreç olarak çalıştırıp çıktısını
(MusicXML) alırız. homr kaynağına dokunulmaz, FretFlow kodu onun içinde derlenmez.

Etkinleştirme: FRETFLOW_HOMR_BIN ortam değişkenine homr çalıştırılabilir dosyasının
yolu verilir. Tanımlı değilse ya da çalışmazsa None döner ve çağıran taraf mevcut
PDF hattına devam eder.
"""

import logging
import os
import shutil
import subprocess
import tempfile
from typing import Optional

logger = logging.getLogger(__name__)

HOMR_BIN_ENV = 'FRETFLOW_HOMR_BIN'
DEFAULT_TIMEOUT_SECONDS = 180


def homr_binary() -> Optional[str]:
    """Etkinse homr yolunu döndürür; kapalıysa ya da dosya yoksa None."""
    path = os.environ.get(HOMR_BIN_ENV, '').strip()
    if not path:
        return None
    if not (os.path.isfile(path) and os.access(path, os.X_OK)):
        logger.warning('%s tanımlı ama çalıştırılabilir değil: %s', HOMR_BIN_ENV, path)
        return None
    return path


def run_homr(image_png: bytes, timeout: int = DEFAULT_TIMEOUT_SECONDS) -> Optional[bytes]:
    """
    PNG sayfa görüntüsünü homr'a verir, üretilen MusicXML baytlarını döndürür.
    Herhangi bir hata (kapalı motor, zaman aşımı, çıkış kodu, eksik çıktı) None üretir.
    """
    binary = homr_binary()
    if binary is None:
        return None

    workdir = tempfile.mkdtemp(prefix='homr_')
    try:
        in_path = os.path.join(workdir, 'page.png')
        with open(in_path, 'wb') as f:
            f.write(image_png)
        try:
            proc = subprocess.run(
                [binary, in_path],
                cwd=workdir,
                capture_output=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            logger.warning('homr %d sn içinde bitmedi', timeout)
            return None
        except OSError as e:
            logger.warning('homr başlatılamadı: %s', e)
            return None

        if proc.returncode != 0:
            logger.warning('homr çıkış kodu %d', proc.returncode)
            return None

        out_path = os.path.join(workdir, 'page.musicxml')
        if not os.path.isfile(out_path):
            logger.warning('homr MusicXML üretmedi')
            return None
        with open(out_path, 'rb') as f:
            return f.read()
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
