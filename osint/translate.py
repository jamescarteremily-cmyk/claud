"""Machine translation of local-language items into English.

Engines (set in config/sources.yaml -> settings.translation.engine):

  argos           Offline, free (Argos Translate). Models for Urdu, Hindi, Persian (also used
                  for Dari) and Chinese download automatically on first use.
                  Install with:  pip install -r requirements-translate.txt
  libretranslate  A LibreTranslate server, e.g. one you run yourself with Docker.
  none            No translation. Local-language items are kept in the original script and
                  classified with the native-script keywords in taxonomy.yaml.

If an engine is missing or fails, items are still stored, untranslated, so nothing is lost.
"""
from __future__ import annotations

import logging
import threading
import time

import requests

log = logging.getLogger("osint.translate")

# Our language code -> engine language code. Dari is written in Persian script and
# the Persian model handles it acceptably; Pashto has no free model.
ENGINE_CODES = {
    "argos": {"ur": "ur", "hi": "hi", "fa": "fa", "prs": "fa", "zh": "zh"},
    "libretranslate": {"ur": "ur", "hi": "hi", "fa": "fa", "prs": "fa", "zh": "zh", "ps": "ps"},
}

LANG_NAMES = {"en": "English", "ur": "Urdu", "hi": "Hindi", "fa": "Persian", "prs": "Dari",
              "ps": "Pashto", "zh": "Chinese"}


class Translator:
    """Base class. `translate` returns English text, or None when it cannot translate."""
    name = "none"

    def supports(self, lang: str) -> bool:
        return False

    def translate(self, text: str, lang: str) -> str | None:
        return None

    def status(self) -> dict:
        return {"engine": self.name, "ok": True, "message": "Translation is off; local-language items stay in the original script.",
                "languages": []}


class ArgosTranslator(Translator):
    name = "argos"

    def __init__(self, auto_install: bool = True):
        self.auto_install = auto_install
        self._lock = threading.Lock()
        self._ready: dict[str, bool] = {}
        self._retry_at: dict[str, float] = {}   # failed model downloads are retried hourly
        self._error = ""
        try:
            import argostranslate.translate  # noqa: F401
            self.available = True
        except Exception as exc:  # noqa: BLE001 - ImportError or a broken torch install
            self.available = False
            self._error = (f"Argos Translate is not installed ({type(exc).__name__}). "
                           "Run: pip install -r requirements-translate.txt")

    def supports(self, lang: str) -> bool:
        return self.available and lang in ENGINE_CODES["argos"]

    def _ensure(self, code: str) -> bool:
        """Make sure the code->en model is installed, downloading it once if needed."""
        if self._ready.get(code):
            return True
        if time.time() < self._retry_at.get(code, 0):
            return False
        import argostranslate.package as pkg
        import argostranslate.translate as tr
        installed = {lang.code for lang in tr.get_installed_languages()}
        ok = False
        try:
            if code in installed and "en" in installed:
                try:  # raises if only the reverse direction (en->code) is installed
                    ok = tr.get_translation_from_codes(code, "en") is not None
                except Exception:  # noqa: BLE001
                    ok = False
            if not ok and self.auto_install:
                log.info("Downloading Argos model %s->en (first use only)…", code)
                pkg.update_package_index()
                match = [p for p in pkg.get_available_packages() if p.from_code == code and p.to_code == "en"]
                if match:
                    pkg.install_from_path(match[0].download())
                    ok = True
                else:
                    self._error = f"No Argos model for {code}->en"
        except Exception as exc:  # noqa: BLE001 - network or model errors
            self._error = f"Argos model {code}->en unavailable: {type(exc).__name__}: {exc}"
            log.warning(self._error)
        self._ready[code] = ok
        if ok:
            self._error = ""
        else:
            self._retry_at[code] = time.time() + 3600
        return ok

    def translate(self, text: str, lang: str) -> str | None:
        code = ENGINE_CODES["argos"].get(lang)
        if not code or not self.available or not text.strip():
            return None
        with self._lock:  # Argos models are not thread-safe
            if not self._ensure(code):
                return None
            import argostranslate.translate as tr
            try:
                return tr.translate(text, code, "en")
            except Exception as exc:  # noqa: BLE001
                self._error = f"Argos failed on {lang}: {exc}"
                return None

    def status(self) -> dict:
        langs = [LANG_NAMES[k] for k, c in ENGINE_CODES["argos"].items() if self._ready.get(c)]
        if not self.available:
            return {"engine": self.name, "ok": False, "message": self._error, "languages": []}
        msg = self._error or "Ready. Models download automatically the first time each language is seen."
        return {"engine": self.name, "ok": not self._error, "message": msg, "languages": langs}


class LibreTranslator(Translator):
    name = "libretranslate"

    def __init__(self, url: str, api_key: str = "", timeout: int = 30):
        self.url = url.rstrip("/")
        self.api_key, self.timeout = api_key, timeout
        self._error = ""

    def supports(self, lang: str) -> bool:
        return bool(self.url) and lang in ENGINE_CODES["libretranslate"]

    def translate(self, text: str, lang: str) -> str | None:
        code = ENGINE_CODES["libretranslate"].get(lang)
        if not code or not text.strip():
            return None
        body = {"q": text, "source": code, "target": "en", "format": "text"}
        if self.api_key:
            body["api_key"] = self.api_key
        try:
            r = requests.post(f"{self.url}/translate", json=body, timeout=self.timeout)
            r.raise_for_status()
            self._error = ""
            return r.json().get("translatedText")
        except Exception as exc:  # noqa: BLE001
            self._error = f"LibreTranslate error: {type(exc).__name__}: {exc}"
            return None

    def status(self) -> dict:
        return {"engine": self.name, "ok": not self._error,
                "message": self._error or f"Using {self.url}", "languages": []}


def make_translator(cfg: dict | None) -> Translator:
    cfg = cfg or {}
    engine = (cfg.get("engine") or "none").lower()
    if engine == "argos":
        return ArgosTranslator(auto_install=cfg.get("auto_install_models", True))
    if engine == "libretranslate":
        return LibreTranslator(cfg.get("libretranslate_url", "http://127.0.0.1:5000"), cfg.get("api_key", ""))
    return Translator()
