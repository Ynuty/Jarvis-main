"""
============================================================
 STT — faster-whisper, русский. Сначала пробуем CUDA (float16) —
 проверкой в отдельном процессе: без cuDNN ctranslate2 роняет всё
 ядро, — при любой ошибке CPU int8. Модель грузится один раз и
 «прогревается» тишиной, чтобы первая фраза не ждала инициализации.
 hotwords — имена приложений и «Джарвис»: заметно
 поднимает точность имён собственных.
============================================================
"""
from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np

from .. import config

log = logging.getLogger("jarvis.stt")

HOTWORDS = ("Джарвис, таймер, напомни, заметки, почта, задача, Telegram, Chrome")


def _add_cuda_dlls() -> None:
    """pip-пакеты nvidia-cublas/cudnn кладут DLL в site-packages/nvidia/*/bin."""
    if sys.platform != "win32":
        return
    for base in sys.path:
        root = Path(base) / "nvidia"
        if root.is_dir():
            for bin_dir in root.glob("*/bin"):
                try:
                    os.add_dll_directory(str(bin_dir))
                    os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ.get("PATH", "")
                except OSError:
                    pass


def _local_model_dir(name: str) -> Path | None:
    """Папка snapshots с model.bin.

    snapshot_download(local_files_only=True) ищет ревизию в кэше Hugging Face
    и падает с «Cannot find an appropriate cached snapshot folder…», даже когда
    модель уже лежит на диске. Грузим папку напрямую — без сети и без этой ошибки.
    """
    root = config.MODELS / "whisper" / f"models--Systran--faster-whisper-{name}" / "snapshots"
    if not root.is_dir():
        return None
    dirs = [p for p in root.iterdir() if (p / "model.bin").is_file()]
    return max(dirs, key=lambda p: (p / "model.bin").stat().st_mtime) if dirs else None


def _load_model(name: str, device: str, ctype: str):
    from faster_whisper import WhisperModel
    local = _local_model_dir(name)
    if local is None:
        raise FileNotFoundError(f"нет модели «{name}» на диске — скачайте в мастере первого запуска")
    # путь к папке: faster-whisper не ходит в сеть и не сверяет ревизию
    m = WhisperModel(str(local), device=device, compute_type=ctype)
    # Прогрев тем же путём, что и живая фраза: первый настоящий запрос иначе
    # компилирует ядро заново и часто возвращает пусто — команда «не срабатывает».
    silence = np.zeros(16000, dtype="float32")
    common = dict(language="ru", vad_filter=False, condition_on_previous_text=False,
                  without_timestamps=True, hotwords=HOTWORDS)
    list(m.transcribe(silence, beam_size=1, **common)[0])
    list(m.transcribe(silence, beam_size=3, **common)[0])
    return m


def probe_cuda_main(model: str) -> int:
    """Тело дочернего процесса --probe-cuda: 0 — CUDA работает."""
    _add_cuda_dlls()
    try:
        _load_model(model, "cuda", "float16")
    except Exception as e:  # noqa: BLE001
        print(e, file=sys.stderr)
        return 1
    return 0


_cuda_ok: dict[str, bool] = {}


def cuda_works(model: str) -> bool:
    """Без cuDNN/cuBLAS ctranslate2 роняет весь процесс, а не бросает исключение,
    поэтому CUDA сперва пробуем в отдельном процессе. Итог кешируется до перезапуска ядра."""
    if model not in _cuda_ok:
        cmd = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, "-m", "jarvis"]
        try:
            r = subprocess.run(cmd + ["--probe-cuda", model], capture_output=True, timeout=180,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            _cuda_ok[model] = r.returncode == 0
            if r.returncode:
                log.warning("whisper на CUDA не работает (код %s): %s", r.returncode,
                            r.stderr.decode("utf-8", "replace")[-300:].strip())
        except (OSError, subprocess.TimeoutExpired) as e:
            log.warning("проверка CUDA не прошла: %s", e)
            _cuda_ok[model] = False
    return _cuda_ok[model]


class STT:
    def __init__(self, model: str = "small", device: str = "auto") -> None:
        self.model_name = model
        self.device_pref = device
        self.model = None
        self.device = "?"
        self.lock = threading.Lock()
        self.error = ""

    def load(self) -> bool:
        _add_cuda_dlls()
        tries = []
        if self.device_pref in ("auto", "cuda"):
            if cuda_works(self.model_name):
                tries.append(("cuda", "float16"))
            else:
                self.error = "cuda: нет CUDA/cuDNN — распознавание на процессоре"
        if self.device_pref in ("auto", "cpu") or not tries:
            tries.append(("cpu", "int8"))
        for device, ctype in tries:
            try:
                m = _load_model(self.model_name, device, ctype)
                self.model, self.device = m, f"{device}/{ctype}"
                log.info("whisper %s на %s", self.model_name, self.device)
                return True
            except Exception as e:  # noqa: BLE001
                text = str(e)
                if "snapshot" in text or "local_files_only" in text or "outgoing traffic" in text:
                    text = f"нет модели «{self.model_name}» на диске — скачайте в мастере"
                self.error = f"{device}: {text}"
                log.warning("whisper %s на %s не поднялся: %s", self.model_name, device, e)
        return False

    @property
    def ready(self) -> bool:
        return self.model is not None

    def transcribe(self, audio: np.ndarray, hotwords: str = "", fast: bool = False) -> tuple[str, float]:
        """Возвращает (текст, секунды на распознавание)."""
        if not self.model:
            return "", 0.0
        t0 = time.perf_counter()
        with self.lock:
            segs, _info = self.model.transcribe(
                audio, language="ru", task="transcribe",
                beam_size=1 if fast else 3,
                vad_filter=False,
                condition_on_previous_text=False,
                without_timestamps=True,
                hotwords=(HOTWORDS + (", " + hotwords if hotwords else "")) if not fast else None,
                no_speech_threshold=0.6,
            )
            text = " ".join(s.text.strip() for s in segs if s.no_speech_prob < 0.8).strip()
        return _clean(text), time.perf_counter() - t0


# Галлюцинации Whisper на тишине и шуме — известный список.
_HALLUCINATIONS = (
    "продолжение следует", "субтитры", "редактор субтитров", "спасибо за просмотр",
    "подписывайтесь на канал", "dimatorzok", "корректор",
)


def _clean(text: str) -> str:
    low = text.lower()
    if any(h in low for h in _HALLUCINATIONS) and len(low) < 80:
        return ""
    return text
