"""
BrickVono Voice Control  v12.0
==============================

Offline voice assistant for Windows (Vosk speech recognition + Tkinter UI).

Install
-------
    pip install vosk sounddevice pyautogui pyperclip psutil pyttsx3
    pip install opencv-python numpy pillow pytesseract        # optional: screen OCR

Download the model "vosk-model-small-en-us-0.15" from https://alphacephei.com/vosk/models
and unzip it next to this file. OCR additionally needs Tesseract-OCR installed.

Highlights
----------
* Command registry with categories, fuzzy matching and spoken confirmation for risky actions
* Wake word (optional), dictation mode with spoken punctuation
* Timers, reminders, stopwatch, notes, to-do list, calculator, unit converter
* Custom commands and macros (JSON) with a visual manager
* Dark / light themes, live system stats, searchable command browser, settings panel
* Rotating log file, persistent settings, thread-safe UI event queue
"""
from __future__ import annotations

import ast
import ctypes
import difflib
import json
import logging
import operator
import os
import platform
import queue
import random
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import quote_plus

import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

try:
    import pyautogui
    import pyperclip
    import sounddevice as sd
    from vosk import KaldiRecognizer, Model, SetLogLevel
except ImportError as exc:  # pragma: no cover
    print(f"Missing dependency: {exc.name}\n"
          "Run: pip install vosk sounddevice pyautogui pyperclip psutil pyttsx3")
    sys.exit(1)

try:
    import psutil
except ImportError:
    psutil = None

try:
    import pyttsx3
except ImportError:
    pyttsx3 = None

try:
    import cv2
    import numpy as np
    import pytesseract
    OCR_AVAILABLE = True
except ImportError:
    OCR_AVAILABLE = False

try:
    SetLogLevel(-1)
except Exception:
    pass


# ============================================================
# CONSTANTS AND PATHS
# ============================================================

APP_NAME = "BrickVono Voice Control"
VERSION = "12.0"
IS_WIN = os.name == "nt"

BASE_DIR = Path(__file__).resolve().parent
DESKTOP = Path.home() / "Desktop"
SETTINGS_FILE = BASE_DIR / "settings.json"
CUSTOM_FILE = BASE_DIR / "custom_commands.json"
NOTES_FILE = BASE_DIR / "notes.txt"
TASKS_FILE = BASE_DIR / "tasks.json"
LOG_DIR = BASE_DIR / "logs"
TESSERACT_PATH = r"C:\Program Files\Tesseract-OCR\tesseract.exe"

SAMPLE_RATE = 16000
BLOCK_SIZE = 4000
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

pyautogui.FAILSAFE = True
pyautogui.PAUSE = 0.05

log = logging.getLogger("brickvono")
ui_events: "queue.Queue[tuple]" = queue.Queue()


# ============================================================
# LOGGING
# ============================================================

class QueueHandler(logging.Handler):
    """Forwards log records to the UI thread through the event queue."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            ui_events.put(("log", self.format(record), record.levelname))
        except Exception:
            pass


def setup_logging() -> None:
    LOG_DIR.mkdir(exist_ok=True)
    log.setLevel(logging.DEBUG)
    log.handlers.clear()

    file_handler = RotatingFileHandler(
        LOG_DIR / "brickvono.log", maxBytes=1_000_000, backupCount=3,
        encoding="utf-8")
    file_handler.setFormatter(logging.Formatter(
        "%(asctime)s | %(levelname)-7s | %(message)s"))
    file_handler.setLevel(logging.DEBUG)

    ui_handler = QueueHandler()
    ui_handler.setFormatter(logging.Formatter("[%(asctime)s] %(message)s", "%H:%M:%S"))
    ui_handler.setLevel(logging.INFO)

    console = logging.StreamHandler()
    console.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
    console.setLevel(logging.WARNING)

    for handler in (file_handler, ui_handler, console):
        log.addHandler(handler)


# ============================================================
# SETTINGS
# ============================================================

@dataclass
class Settings:
    theme: str = "dark"
    tts_enabled: bool = True
    tts_rate: int = 180
    fuzzy_matching: bool = True
    fuzzy_cutoff: float = 0.84
    wake_word_enabled: bool = False
    wake_word: str = "computer"
    input_device: Optional[int] = None
    auto_start_listening: bool = True
    always_on_top: bool = False
    model_dir: str = "vosk-model-small-en-us-0.15"
    mouse_step: int = 100
    scroll_amount: int = 5
    confirm_timeout: int = 15

    @classmethod
    def load(cls) -> "Settings":
        settings = cls()
        try:
            if SETTINGS_FILE.exists():
                data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
                for key, value in data.items():
                    if not hasattr(settings, key):
                        continue
                    current = getattr(settings, key)
                    expected = type(current)
                    if (current is None or isinstance(value, expected)
                            or (expected is float and isinstance(value, int))):
                        setattr(settings, key, value)
        except Exception as exc:
            log.warning("Could not read settings.json: %s", exc)
        return settings

    def save(self) -> None:
        try:
            SETTINGS_FILE.write_text(json.dumps(asdict(self), indent=4), encoding="utf-8")
        except Exception as exc:
            log.error("Could not save settings: %s", exc)


THEMES = {
    "dark": dict(bg="#0b1020", panel="#121a2e", panel2="#1a2540", fg="#e8f0ff",
                 muted="#8aa0c2", accent="#2f80ff", accent2="#5a9bff",
                 good="#19d98b", bad="#ff5c70", warn="#ffb547",
                 entry="#182138", log_bg="#070b16"),
    "light": dict(bg="#eef2f8", panel="#ffffff", panel2="#e1e8f3", fg="#16233b",
                  muted="#5b6b85", accent="#1f6fe5", accent2="#4a8cf0",
                  good="#0f9f66", bad="#d7344a", warn="#c77a00",
                  entry="#f4f7fc", log_bg="#fbfcfe"),
}


# ============================================================
# TEXT UTILITIES
# ============================================================

def normalize(text: Any) -> str:
    text = str(text).lower().strip()
    text = re.sub(r"[^\w\s.-]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


_ONES = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen "
    "fourteen fifteen sixteen seventeen eighteen nineteen".split())}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
         "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}


def words_to_int(text: str) -> Optional[int]:
    """'twenty five' -> 25, '42' -> 42, 'one hundred and ten' -> 110."""
    text = normalize(text).replace("-", " ")
    if not text:
        return None
    total = current = 0
    seen = False
    for token in text.split():
        if token == "and":
            continue
        if token.isdigit():
            current += int(token)
        elif token in _ONES:
            current += _ONES[token]
        elif token in _TENS:
            current += _TENS[token]
        elif token == "hundred":
            current = max(current, 1) * 100
        elif token == "thousand":
            total += max(current, 1) * 1000
            current = 0
        else:
            return None
        seen = True
    return total + current if seen else None


_BIN_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
            ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv,
            ast.Mod: operator.mod, ast.Pow: operator.pow}
_UN_OPS = {ast.USub: operator.neg, ast.UAdd: operator.pos}


def safe_eval(expression: str) -> float:
    """Evaluate arithmetic without eval(): numbers and + - * / // % ** only."""
    def walk(node: ast.AST) -> float:
        if isinstance(node, ast.Expression):
            return walk(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return node.value
        if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
            left, right = walk(node.left), walk(node.right)
            if isinstance(node.op, ast.Pow) and abs(right) > 1000:
                raise ValueError("exponent too large")
            return _BIN_OPS[type(node.op)](left, right)
        if isinstance(node, ast.UnaryOp) and type(node.op) in _UN_OPS:
            return _UN_OPS[type(node.op)](walk(node.operand))
        raise ValueError("unsupported expression")

    return walk(ast.parse(expression, mode="eval"))


def spoken_math_to_expression(text: str) -> str:
    text = " " + text.lower() + " "
    for old, new in [(" multiplied by ", " * "), (" divided by ", " / "),
                     (" to the power of ", " ^ "), (" plus ", " + "),
                     (" minus ", " - "), (" times ", " * "), (" over ", " / "),
                     (" modulo ", " % "), (" squared ", " ^ 2 "), (" cubed ", " ^ 3 "),
                     (" x ", " * ")]:
        text = text.replace(old, new)
    text = text.replace("**", "^")
    text = re.sub(r"[^\w\s.+\-*/()^%]", " ", text)
    text = re.sub(r"([+\-*/()^%])", r" \1 ", text)
    out: list[str] = []
    buffer: list[str] = []

    def flush() -> None:
        if buffer:
            number = words_to_int(" ".join(buffer))
            if number is None:
                raise ValueError(f"cannot understand '{' '.join(buffer)}'")
            out.append(str(number))
            buffer.clear()

    for token in text.split():
        if token in {"+", "-", "*", "/", "(", ")", "%"}:
            flush()
            out.append(token)
        elif token == "^":
            flush()
            out.append("**")
        elif re.fullmatch(r"\d+(\.\d+)?", token):
            flush()
            out.append(token)
        else:
            buffer.append(token)
    flush()
    if not out:
        raise ValueError("empty expression")
    return " ".join(out)


def format_number(value: float) -> str:
    if isinstance(value, float) and value.is_integer() and abs(value) < 1e15:
        return str(int(value))
    return f"{value:.8g}"


UNIT_SECONDS = {"second": 1, "seconds": 1, "sec": 1, "secs": 1,
                "minute": 60, "minutes": 60, "min": 60, "mins": 60,
                "hour": 3600, "hours": 3600, "hr": 3600, "hrs": 3600}


def parse_duration(text: str) -> Optional[int]:
    """'1 hour 30 minutes' / 'ten minutes' / 'an hour' -> seconds."""
    total = 0
    buffer: list[str] = []
    found = False
    for token in normalize(text).split():
        if token in UNIT_SECONDS:
            if not buffer or buffer in (["a"], ["an"]):
                amount = 1
            else:
                amount = words_to_int(" ".join(buffer))
            if amount is None:
                return None
            total += amount * UNIT_SECONDS[token]
            buffer.clear()
            found = True
        else:
            buffer.append(token)
    return total if found and not buffer else (total if found else None)


def format_duration(seconds: float) -> str:
    seconds = int(max(0, seconds))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    parts = []
    if hours:
        parts.append(f"{hours}h")
    if minutes:
        parts.append(f"{minutes}m")
    if secs or not parts:
        parts.append(f"{secs}s")
    return " ".join(parts)


UNIT_TABLE: dict[str, dict[str, float]] = {
    "length": {"m": 1, "meter": 1, "metre": 1, "km": 1000, "kilometer": 1000,
               "kilometre": 1000, "cm": 0.01, "centimeter": 0.01, "mm": 0.001,
               "millimeter": 0.001, "mile": 1609.344, "yard": 0.9144, "foot": 0.3048,
               "feet": 0.3048, "ft": 0.3048, "inch": 0.0254, "inche": 0.0254},
    "mass": {"kg": 1, "kilogram": 1, "g": 0.001, "gram": 0.001, "mg": 1e-6,
             "lb": 0.45359237, "pound": 0.45359237, "oz": 0.028349523,
             "ounce": 0.028349523, "tonne": 1000},
    "volume": {"l": 1, "liter": 1, "litre": 1, "ml": 0.001, "milliliter": 0.001,
               "gallon": 3.785411784, "cup": 0.2365882365, "pint": 0.473176473,
               "quart": 0.946352946, "tablespoon": 0.01478676, "teaspoon": 0.00492892},
    "speed": {"mps": 1, "kmh": 0.277778, "kph": 0.277778, "mph": 0.44704, "knot": 0.514444},
    "data": {"byte": 1, "kb": 1024, "kilobyte": 1024, "mb": 1024 ** 2,
             "megabyte": 1024 ** 2, "gb": 1024 ** 3, "gigabyte": 1024 ** 3,
             "tb": 1024 ** 4, "terabyte": 1024 ** 4},
    "time": {"second": 1, "sec": 1, "minute": 60, "min": 60, "hour": 3600,
             "day": 86400, "week": 604800, "year": 31557600},
}
TEMP_UNITS = {"c": "c", "celsius": "c", "f": "f", "fahrenheit": "f", "k": "k", "kelvin": "k"}


def _clean_unit(unit: str) -> str:
    unit = unit.strip().replace("degrees", "").replace("degree", "").strip()
    known = set(TEMP_UNITS) | {u for table in UNIT_TABLE.values() for u in table}
    if unit not in known and unit.endswith("s"):
        unit = unit[:-1]
    return unit


def convert_units(text: str) -> Optional[str]:
    """'10 km to miles' -> '10 km = 6.21371 mile'."""
    match = re.match(r"^(.+?)\s+(?:to|into|in)\s+(.+)$", normalize(text))
    if not match:
        return None
    left, right = match.groups()
    left_tokens = left.split()
    if len(left_tokens) < 2:
        return None
    unit_from = _clean_unit(left_tokens[-1])
    number_text = " ".join(left_tokens[:-1])
    try:
        value = float(number_text)
    except ValueError:
        parsed = words_to_int(number_text)
        if parsed is None:
            return None
        value = float(parsed)
    unit_to = _clean_unit(right.split()[0] if right.split() else "")

    if unit_from in TEMP_UNITS and unit_to in TEMP_UNITS:
        a, b = TEMP_UNITS[unit_from], TEMP_UNITS[unit_to]
        celsius = value if a == "c" else (value - 32) * 5 / 9 if a == "f" else value - 273.15
        result = celsius if b == "c" else celsius * 9 / 5 + 32 if b == "f" else celsius + 273.15
        return f"{format_number(value)} {unit_from} = {result:.4g} {unit_to}"

    for table in UNIT_TABLE.values():
        if unit_from in table and unit_to in table:
            result = value * table[unit_from] / table[unit_to]
            return f"{format_number(value)} {unit_from} = {result:.6g} {unit_to}"
    return None


LANGUAGES = {"english": "en", "french": "fr", "spanish": "es", "german": "de",
             "arabic": "ar", "italian": "it", "portuguese": "pt", "russian": "ru",
             "chinese": "zh-CN", "japanese": "ja", "korean": "ko", "turkish": "tr",
             "dutch": "nl", "hindi": "hi", "swedish": "sv", "polish": "pl"}

DICTATION_SYMBOLS = {
    "period": ".", "full stop": ".", "comma": ",", "question mark": "?",
    "exclamation mark": "!", "exclamation point": "!", "colon": ":",
    "semicolon": ";", "open bracket": "(", "close bracket": ")",
    "open parenthesis": "(", "close parenthesis": ")", "dash": "-",
    "hyphen": "-", "new line": "\n", "new paragraph": "\n\n",
    "open quote": '"', "close quote": '"', "at sign": "@", "hash sign": "#",
    "percent sign": "%", "dollar sign": "$", "ampersand": "&", "asterisk": "*",
    "slash": "/", "underscore": "_", "plus sign": "+", "equals sign": "=",
}

JOKES = [
    "Why do programmers prefer dark mode? Because light attracts bugs.",
    "There are 10 kinds of people: those who understand binary and those who don't.",
    "A SQL query walks into a bar, goes up to two tables and asks: can I join you?",
    "Why did the developer go broke? He used up all his cache.",
    "I would tell you a UDP joke, but you might not get it.",
    "To understand recursion, you must first understand recursion.",
    "Why do Java developers wear glasses? Because they don't C sharp.",
    "My code never has bugs. It just develops random features.",
]
FACTS = [
    "The first computer bug was a real moth found in a Harvard Mark II relay in 1947.",
    "Python is named after Monty Python, not the snake.",
    "The first 1 GB hard drive, released in 1980, weighed over 200 kilograms.",
    "The QWERTY layout was designed to reduce typewriter jams.",
    "About 90 percent of the world's data was created in the last few years.",
    "The first website is still online at info.cern.ch.",
]
QUOTES = [
    "Talk is cheap. Show me the code. - Linus Torvalds",
    "Simplicity is prerequisite for reliability. - Edsger Dijkstra",
    "First, solve the problem. Then, write the code. - John Johnson",
    "Make it work, make it right, make it fast. - Kent Beck",
    "The best way to predict the future is to invent it. - Alan Kay",
]
EIGHT_BALL = ["It is certain.", "Without a doubt.", "Yes, definitely.", "Most likely.",
              "Ask again later.", "Cannot predict now.", "Don't count on it.",
              "My sources say no.", "Very doubtful."]


# ============================================================
# COMMAND REGISTRY
# ============================================================

@dataclass
class Command:
    name: str
    category: str
    description: str
    handler: Callable[[str], None]
    phrases: tuple[str, ...] = ()
    prefixes: tuple[str, ...] = ()
    dangerous: bool = False

    @property
    def example(self) -> str:
        if self.phrases:
            return self.phrases[0]
        if self.prefixes:
            return self.prefixes[0].strip() + " ..."
        return ""


class Registry:
    def __init__(self) -> None:
        self.commands: list[Command] = []
        self.exact: dict[str, Command] = {}
        self._prefixes: list[tuple[str, Command]] = []
        self._keys: Optional[list[str]] = None

    def add(self, name: str, category: str, description: str,
            handler: Callable[[str], None], phrases=(), prefixes=(),
            dangerous: bool = False) -> Command:
        cmd = Command(name, category, description, handler,
                      tuple(phrases), tuple(prefixes), dangerous)
        self.commands.append(cmd)
        for phrase in cmd.phrases:
            self.exact.setdefault(normalize(phrase), cmd)
        for prefix in cmd.prefixes:
            self._prefixes.append((normalize(prefix) + " ", cmd))
        self._prefixes.sort(key=lambda item: -len(item[0]))
        self._keys = None
        return cmd

    @property
    def categories(self) -> list[str]:
        seen: list[str] = []
        for cmd in self.commands:
            if cmd.category not in seen:
                seen.append(cmd.category)
        return seen

    def phrase_count(self) -> int:
        return len(self.exact) + len(self._prefixes)

    def match(self, clean: str, low: str, fuzzy: bool, cutoff: float
              ) -> Optional[tuple[Command, str, str]]:
        cmd = self.exact.get(low)
        if cmd:
            return cmd, "", "exact"
        lowered = clean.lower()
        for prefix, cmd in self._prefixes:
            if lowered.startswith(prefix) or normalize(lowered).startswith(prefix):
                return cmd, clean[len(prefix):].strip(), "prefix"
        if fuzzy:
            if self._keys is None:
                self._keys = list(self.exact)
            hit = difflib.get_close_matches(low, self._keys, n=1, cutoff=cutoff)
            if hit and not self.exact[hit[0]].dangerous:
                return self.exact[hit[0]], "", f"fuzzy:{hit[0]}"
        return None

    def suggestions(self, low: str) -> list[str]:
        if self._keys is None:
            self._keys = list(self.exact)
        return difflib.get_close_matches(low, self._keys, n=3, cutoff=0.5)


# ============================================================
# CORE ASSISTANT
# ============================================================

CONFIRM_WORDS = {"confirm", "yes", "yes confirm", "do it", "proceed", "go ahead"}
CANCEL_WORDS = {"cancel", "no", "cancel action", "stop", "never mind", "abort"}
CUSTOM_ACTIONS = ["open_url", "type_text", "google", "youtube", "open_app", "open_file",
                  "open_folder", "speak", "press", "hotkey", "screenshot", "ocr",
                  "macro", "run_command", "notify"]


class Assistant:
    """Owns state, audio, recognition and command execution (no GUI code)."""

    def __init__(self) -> None:
        self.settings = Settings.load()
        self.registry = Registry()
        self.running = True
        self.listening = False
        self.model_ready = False
        self.mode = "command"
        self.audio_q: "queue.Queue[bytes]" = queue.Queue(maxsize=60)
        self.stream = None
        self.recognizer = None
        self.pending: Optional[tuple[Callable[[], None], str, object]] = None
        self.history: deque[str] = deque(maxlen=300)
        self.last_command: Optional[tuple[Command, str]] = None
        self.stats = {"commands": 0, "voice": 0, "typed": 0, "errors": 0,
                      "started": time.time()}
        self.timers: dict[int, dict] = {}
        self._timer_seq = 0
        self.stopwatch_start: Optional[float] = None
        self.stopwatch_laps: list[float] = []
        self.cap_next = True
        self.last_char = ""
        self.tts_q: "queue.Queue[str]" = queue.Queue()
        self.custom: dict[str, dict] = {}
        self.valid_keys = set(getattr(pyautogui, "KEYBOARD_KEYS", [])) or set()

        build_registry(self)
        self.reload_custom()
        threading.Thread(target=self._tts_loop, daemon=True).start()
        threading.Thread(target=self._recognition_loop, daemon=True).start()

    # ---------- UI messaging ----------
    def emit(self, kind: str, *payload: Any) -> None:
        ui_events.put((kind, *payload))

    def status(self, text: str) -> None:
        self.emit("status", text)

    def reply(self, text: str) -> None:
        log.info(text)
        self.speak(text)

    def notify(self, title: str, message: str) -> None:
        log.info("%s: %s", title, message)
        self.speak(message)
        self.emit("notify", title, message)

    # ---------- speech output ----------
    def speak(self, text: str) -> None:
        if self.settings.tts_enabled and pyttsx3 is not None:
            self.tts_q.put(text)

    def _tts_loop(self) -> None:
        engine = None
        while self.running:
            try:
                text = self.tts_q.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                if engine is None:
                    engine = pyttsx3.init()
                engine.setProperty("rate", self.settings.tts_rate)
                engine.say(text)
                engine.runAndWait()
            except Exception as exc:
                log.warning("TTS error: %s", exc)
                engine = None

    # ---------- model + microphone ----------
    def load_model_async(self) -> None:
        threading.Thread(target=self._load_model, daemon=True).start()

    def _load_model(self) -> None:
        path = Path(self.settings.model_dir)
        if not path.is_absolute():
            path = BASE_DIR / path
        if not path.is_dir():
            self.status("MODEL MISSING")
            self.emit("error", "Vosk model missing",
                      f"Place the folder next to this script:\n\n{path.name}\n\n"
                      "Download: https://alphacephei.com/vosk/models")
            return
        try:
            self.status("LOADING MODEL")
            log.info("Loading Vosk model...")
            model = Model(str(path))
            self.recognizer = KaldiRecognizer(model, SAMPLE_RATE)
            self.model_ready = True
            log.info("Speech model loaded. %d commands registered.",
                     len(self.registry.commands))
            if self.settings.auto_start_listening:
                self.start_listening()
            else:
                self.status("PAUSED")
        except Exception as exc:
            self.status("MODEL ERROR")
            self.emit("error", "Model error", str(exc))

    def _audio_callback(self, indata, frames, timing, status) -> None:
        data = bytes(indata)
        try:
            self.audio_q.put_nowait(data)
        except queue.Full:
            try:
                self.audio_q.get_nowait()
                self.audio_q.put_nowait(data)
            except queue.Empty:
                pass

    def start_listening(self) -> None:
        if self.listening:
            log.info("Already listening.")
            return
        if not self.model_ready:
            log.warning("Speech model is not loaded yet.")
            return
        try:
            while not self.audio_q.empty():
                self.audio_q.get_nowait()
            self.recognizer.Reset()
            self.stream = sd.RawInputStream(
                samplerate=SAMPLE_RATE, blocksize=BLOCK_SIZE, dtype="int16",
                channels=1, device=self.settings.input_device,
                callback=self._audio_callback)
            self.stream.start()
            self.listening = True
            self.status("LISTENING" if self.mode == "command" else "DICTATION")
            self.emit("listening", True)
            log.info("Microphone started.")
        except Exception as exc:
            log.error("Microphone error: %s", exc)
            self.status("MIC ERROR")

    def stop_listening(self) -> None:
        self.listening = False
        try:
            if self.stream:
                self.stream.stop()
                self.stream.close()
        except Exception as exc:
            log.warning("Microphone stop error: %s", exc)
        self.stream = None
        self.status("PAUSED")
        self.emit("listening", False)
        self.emit("partial", "")
        log.info("Listening stopped.")

    def toggle_listening(self) -> None:
        self.stop_listening() if self.listening else self.start_listening()

    def _recognition_loop(self) -> None:
        while self.running:
            if not self.listening or self.recognizer is None:
                time.sleep(0.1)
                continue
            try:
                data = self.audio_q.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                if self.recognizer.AcceptWaveform(data):
                    text = json.loads(self.recognizer.Result()).get("text", "").strip()
                    self.emit("partial", "")
                    if text:
                        self.handle(text, "voice")
                else:
                    partial = json.loads(self.recognizer.PartialResult()).get("partial", "")
                    self.emit("partial", partial)
            except Exception:
                log.exception("Recognition error")

    def list_input_devices(self) -> list[tuple[int, str]]:
        try:
            return [(i, d["name"]) for i, d in enumerate(sd.query_devices())
                    if d.get("max_input_channels", 0) > 0]
        except Exception:
            return []

    # ---------- settings ----------
    def apply_settings(self, **changes: Any) -> None:
        restart_mic = ("input_device" in changes
                       and changes["input_device"] != self.settings.input_device)
        theme_changed = "theme" in changes and changes["theme"] != self.settings.theme
        for key, value in changes.items():
            if hasattr(self.settings, key):
                setattr(self.settings, key, value)
        self.settings.save()
        if restart_mic and self.listening:
            self.stop_listening()
            self.start_listening()
        self.emit("topmost", self.settings.always_on_top)
        if theme_changed:
            self.emit("theme")
        log.info("Settings saved.")

    def set_mode(self, mode: str) -> None:
        self.mode = mode
        self.cap_next = True
        self.last_char = ""
        self.emit("mode", mode)
        if self.listening:
            self.status("LISTENING" if mode == "command" else "DICTATION")
        self.reply(f"{mode.title()} mode.")

    # ---------- input pipeline ----------
    def submit(self, text: str) -> None:
        """Run a typed command on a worker thread."""
        threading.Thread(target=self.handle, args=(text, "typed"), daemon=True).start()

    def handle(self, raw: str, source: str = "voice") -> None:
        clean = " ".join(str(raw).split())
        if not clean:
            return
        low = normalize(clean)
        self.stats["voice" if source == "voice" else "typed"] += 1
        if source == "voice":
            self.emit("heard", clean)
            log.info("Heard: %s", clean)
        else:
            self.emit("heard", clean)

        if self.pending:
            self._handle_pending(low)
            return

        if source == "voice" and self.mode == "dictation":
            self.dictate(clean)
            return

        if source == "voice" and self.settings.wake_word_enabled:
            wake = normalize(self.settings.wake_word)
            if low == wake:
                self.reply("Yes?")
                return
            if not low.startswith(wake + " "):
                log.debug("Ignored (no wake word): %s", low)
                return
            clean = clean[len(wake):].strip()
            low = normalize(clean)

        self.history.append(clean)
        self.execute_text(clean, low, source)

    def execute_text(self, clean: str, low: str, source: str, depth: int = 0) -> bool:
        item = self.custom.get(low)
        if item:
            self.run_custom(low, item, depth)
            return True
        match = self.registry.match(clean, low, self.settings.fuzzy_matching,
                                    self.settings.fuzzy_cutoff)
        if not match:
            hints = self.registry.suggestions(low)
            log.warning("Unknown command: %s", clean)
            if hints:
                log.info("Did you mean: %s", " | ".join(hints))
            else:
                log.info("Say 'help' to see supported commands.")
            return False
        cmd, arg, kind = match
        if kind.startswith("fuzzy:"):
            log.info("Interpreted as '%s'", kind.split(":", 1)[1])
        self.run_command(cmd, arg, source=source)
        return True

    def run_command(self, cmd: Command, arg: str = "", confirmed: bool = False,
                    source: str = "voice") -> None:
        if cmd.dangerous and not confirmed:
            if source == "macro":
                log.warning("Skipped risky command inside macro: %s", cmd.name)
                return
            self.ask_confirm(cmd.description, lambda: self.run_command(cmd, arg, True))
            return
        try:
            cmd.handler(arg)
            self.stats["commands"] += 1
            if cmd.name not in {"repeat_last", "confirm", "cancel"}:
                self.last_command = (cmd, arg)
        except pyautogui.FailSafeException:
            log.error("PyAutoGUI fail-safe triggered (mouse in corner).")
        except Exception as exc:
            self.stats["errors"] += 1
            log.exception("Command '%s' failed: %s", cmd.name, exc)

    # ---------- confirmation flow ----------
    def ask_confirm(self, description: str, action: Callable[[], None]) -> None:
        token = object()
        self.pending = (action, description, token)
        self.status("WAITING FOR CONFIRMATION")
        self.emit("confirm", description)
        log.warning("Confirm: %s  (say 'confirm' or 'cancel')", description)
        self.speak("Please say confirm or cancel.")
        timer = threading.Timer(self.settings.confirm_timeout, self._expire_pending, args=(token,))
        timer.daemon = True
        timer.start()

    def _expire_pending(self, token: object) -> None:
        if self.pending and self.pending[2] is token:
            self.pending = None
            self.emit("confirm", None)
            self.status("LISTENING" if self.listening else "PAUSED")
            log.info("Confirmation timed out.")

    def resolve_pending(self, accepted: bool) -> None:
        if not self.pending:
            log.info("Nothing is waiting for confirmation.")
            return
        action, _, _ = self.pending
        self.pending = None
        self.emit("confirm", None)
        self.status("LISTENING" if self.listening else "PAUSED")
        if accepted:
            action()
        else:
            log.info("Action cancelled.")

    def _handle_pending(self, low: str) -> None:
        if low in CONFIRM_WORDS:
            self.resolve_pending(True)
        elif low in CANCEL_WORDS:
            self.resolve_pending(False)
        else:
            log.info("Waiting for confirmation. Say 'confirm' or 'cancel'.")

    # ---------- dictation ----------
    def dictate(self, text: str) -> None:
        low = normalize(text)
        if low in {"stop dictation", "command mode", "end dictation"}:
            self.set_mode("command")
            return
        if low in {"scratch that", "undo that"}:
            self.hotkey("ctrl", "z")
            return
        if low == "delete last word":
            self.hotkey("ctrl", "backspace")
            return

        words = low.split()
        pieces: list[tuple[str, str]] = []
        i = 0
        while i < len(words):
            for size in (2, 1):
                phrase = " ".join(words[i:i + size])
                if phrase in DICTATION_SYMBOLS:
                    pieces.append(("sym", DICTATION_SYMBOLS[phrase]))
                    i += size
                    break
            else:
                pieces.append(("word", words[i]))
                i += 1

        result = ""
        for kind, value in pieces:
            if kind == "word":
                if self.cap_next:
                    value = value[:1].upper() + value[1:]
                    self.cap_next = False
                if result and not result.endswith(("\n", "(")):
                    result += " "
                result += value
            else:
                if value in ".,?!:;)%" or value.startswith("\n"):
                    result = result.rstrip(" ") + value
                else:
                    if result and not result.endswith(("\n", "(")):
                        result += " "
                    result += value
                if value in ".?!" or value.startswith("\n"):
                    self.cap_next = True
        if not result:
            return
        if (self.last_char and self.last_char not in "\n(" and result[0] not in ".,?!:;)%\n"):
            result = " " + result
        self.last_char = result[-1]
        self.type_text(result)

    # ---------- primitive actions ----------
    def hotkey(self, *keys: str) -> None:
        try:
            pyautogui.hotkey(*keys)
            log.info("Shortcut: %s", "+".join(keys))
        except pyautogui.FailSafeException:
            raise
        except Exception as exc:
            log.error("Shortcut error: %s", exc)

    def press(self, key: str, presses: int = 1) -> None:
        try:
            pyautogui.press(key, presses=presses, interval=0.02)
            log.info("Pressed: %s%s", key, f" x{presses}" if presses > 1 else "")
        except pyautogui.FailSafeException:
            raise
        except Exception as exc:
            log.error("Key error: %s", exc)

    def press_combo(self, text: str) -> None:
        text = normalize(text)
        count = 1
        match = re.match(r"^(.*?)\s+(\w+)\s+times?$", text)
        if match:
            number = words_to_int(match.group(2))
            if number:
                count, text = min(number, 50), match.group(1)
        for phrase, key in (("page up", "pageup"), ("page down", "pagedown"),
                            ("print screen", "printscreen"), ("caps lock", "capslock"),
                            ("num lock", "numlock"), ("scroll lock", "scrolllock"),
                            ("arrow ", "")):
            text = text.replace(phrase, key if key or phrase != "arrow " else "")
        aliases = {"control": "ctrl", "windows": "win", "window": "win", "escape": "esc",
                   "return": "enter", "plus": "+", "minus": "-", "dot": ".",
                   "period": ".", "comma": ",", "slash": "/", "option": "alt",
                   "del": "delete", "spacebar": "space", "backspace": "backspace"}
        keys = [aliases.get(tok, tok) for tok in text.split()]
        if not keys:
            log.info("Usage: press <key> [<key> ...] [N times]")
            return
        bad = [k for k in keys if self.valid_keys and k not in self.valid_keys]
        if bad:
            log.warning("Unknown key(s): %s", ", ".join(bad))
            return
        for _ in range(count):
            if len(keys) == 1:
                pyautogui.press(keys[0])
            else:
                pyautogui.hotkey(*keys)
        log.info("Pressed: %s%s", "+".join(keys), f" x{count}" if count > 1 else "")

    def type_text(self, text: str) -> None:
        """Paste text through the clipboard (Unicode safe) and restore the clipboard."""
        try:
            try:
                previous = pyperclip.paste()
            except Exception:
                previous = None
            pyperclip.copy(text)
            time.sleep(0.05)
            pyautogui.hotkey("ctrl", "v")
            time.sleep(0.2)
            if previous is not None:
                pyperclip.copy(previous)
            log.info("Typed %d characters.", len(text))
        except Exception as exc:
            log.error("Typing error: %s", exc)

    # ---------- launching ----------
    def launch(self, target: str, label: str = "") -> bool:
        """Open an app name, URI or executable through the Windows shell."""
        try:
            if IS_WIN:
                subprocess.Popen(["cmd", "/c", "start", "", target], creationflags=NO_WINDOW)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", target])
            else:
                subprocess.Popen([shutil.which("xdg-open") or "xdg-open", target])
            log.info("Opened %s.", label or target)
            return True
        except Exception as exc:
            log.error("Could not open %s: %s", label or target, exc)
            return False

    def open_path(self, path: Path | str) -> None:
        path = Path(path)
        if not path.exists():
            log.warning("Not found: %s", path)
            return
        try:
            if IS_WIN:
                os.startfile(str(path))  # type: ignore[attr-defined]
            else:
                self.launch(str(path))
            log.info("Opened %s", path)
        except Exception as exc:
            log.error("Could not open %s: %s", path, exc)

    def open_url(self, url: str) -> None:
        webbrowser.open(url, new=2)
        log.info("Opened %s", url)

    def search_web(self, template: str, query: str, label: str) -> None:
        if not query.strip():
            log.info("Say what to search for.")
            return
        self.open_url(template.format(q=quote_plus(query)))
        log.info("%s search: %s", label, query)

    # ---------- timers ----------
    def add_timer(self, seconds: int, label: str) -> None:
        self._timer_seq += 1
        tid = self._timer_seq
        end = time.time() + seconds

        def fire() -> None:
            self.timers.pop(tid, None)
            self.notify("Timer finished", label)
            if IS_WIN:
                try:
                    import winsound
                    for _ in range(3):
                        winsound.Beep(1000, 250)
                except Exception:
                    pass

        timer = threading.Timer(seconds, fire)
        timer.daemon = True
        self.timers[tid] = {"label": label, "end": end, "timer": timer}
        timer.start()
        self.reply(f"{label} set for {format_duration(seconds)}.")

    def cancel_timers(self) -> None:
        for item in self.timers.values():
            item["timer"].cancel()
        count = len(self.timers)
        self.timers.clear()
        log.info("Cancelled %d timer(s).", count)

    def timer_lines(self) -> list[str]:
        now = time.time()
        return [f"#{tid}  {item['label']}  -  {format_duration(item['end'] - now)} left"
                for tid, item in sorted(self.timers.items())]

    # ---------- tasks & notes ----------
    def load_tasks(self) -> list[dict]:
        try:
            if TASKS_FILE.exists():
                data = json.loads(TASKS_FILE.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    return data
        except Exception as exc:
            log.warning("tasks.json error: %s", exc)
        return []

    def save_tasks(self, tasks: list[dict]) -> None:
        TASKS_FILE.write_text(json.dumps(tasks, indent=2), encoding="utf-8")
        self.emit("tasks")

    def add_note(self, text: str) -> None:
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
        with NOTES_FILE.open("a", encoding="utf-8") as handle:
            handle.write(f"[{stamp}] {text}\n")
        self.emit("tasks")
        log.info("Note saved.")

    # ---------- custom commands ----------
    def _read_custom_items(self) -> list[dict]:
        if not CUSTOM_FILE.exists():
            sample = {"commands": [
                {"command": "open my favorite website", "action": "open_url",
                 "value": "https://youtube.com"},
                {"command": "write my signature", "action": "type_text",
                 "value": "Created by BrickVono"},
                {"command": "start my work", "action": "macro",
                 "value": "open chrome, then open github, then start dictation"},
            ]}
            CUSTOM_FILE.write_text(json.dumps(sample, indent=4), encoding="utf-8")
        try:
            data = json.loads(CUSTOM_FILE.read_text(encoding="utf-8"))
            items = data.get("commands", [])
            if not isinstance(items, list):
                raise ValueError("'commands' must be a list")
            return [i for i in items if isinstance(i, dict)]
        except Exception as exc:
            log.error("custom_commands.json error: %s", exc)
            return []

    def reload_custom(self) -> None:
        self.custom = {}
        for item in self._read_custom_items():
            phrase = normalize(item.get("command", ""))
            action = str(item.get("action", "")).strip().lower()
            if phrase and action:
                self.custom[phrase] = {"action": action, "value": item.get("value", "")}
        self.emit("custom")

    def save_custom_items(self, items: list[dict]) -> None:
        CUSTOM_FILE.write_text(json.dumps({"commands": items}, indent=4), encoding="utf-8")
        self.reload_custom()

    def load_custom_items(self) -> list[dict]:
        return self._read_custom_items()

    def run_custom(self, phrase: str, item: dict, depth: int = 0) -> None:
        action, value = item["action"], item["value"]
        log.info("Custom command: %s", phrase)
        try:
            if action == "open_url":
                url = str(value).strip()
                if url.startswith(("http://", "https://")):
                    self.open_url(url)
                else:
                    log.warning("open_url needs an http(s) URL.")
            elif action == "type_text":
                self.type_text(str(value))
            elif action == "google":
                self.search_web("https://www.google.com/search?q={q}", str(value), "Google")
            elif action == "youtube":
                self.search_web("https://www.youtube.com/results?search_query={q}",
                                str(value), "YouTube")
            elif action == "open_app":
                path = Path(str(value)).expanduser()
                if path.is_file() and path.suffix.lower() in {".exe", ".lnk", ".bat"}:
                    self.open_path(path)
                else:
                    log.warning("open_app needs an existing .exe/.lnk/.bat path.")
            elif action == "open_file":
                self.open_path(Path(str(value)).expanduser())
            elif action == "open_folder":
                self.open_path(Path(str(value)).expanduser())
            elif action == "speak":
                self.speak(str(value))
                log.info("Said: %s", value)
            elif action == "press":
                self.press_combo(str(value))
            elif action == "hotkey":
                keys = [k.strip().lower() for k in str(value).split("+") if k.strip()]
                if keys and all((not self.valid_keys) or k in self.valid_keys for k in keys):
                    self.hotkey(*keys)
                else:
                    log.warning("Invalid hotkey: %s", value)
            elif action == "screenshot":
                self.take_screenshot()
            elif action == "ocr":
                threading.Thread(target=self.analyze_screen, daemon=True).start()
            elif action == "notify":
                self.notify("BrickVono", str(value))
            elif action == "run_command":
                if depth < 3:
                    self.execute_text(str(value), normalize(str(value)), "macro", depth + 1)
            elif action == "macro":
                self.run_macro(value, depth)
            else:
                log.warning("Unsupported custom action: %s", action)
            self.stats["commands"] += 1
        except Exception as exc:
            self.stats["errors"] += 1
            log.exception("Custom command failed: %s", exc)

    def run_macro(self, value: Any, depth: int = 0) -> None:
        if depth >= 3:
            log.warning("Macro nesting too deep.")
            return
        steps = value if isinstance(value, list) else re.split(
            r"\s*(?:,\s*then|\bthen\b|,)\s*", str(value))
        for step in [s.strip() for s in steps if str(s).strip()]:
            wait = re.match(r"^wait (\w+)(?: seconds?)?$", normalize(step))
            if wait:
                seconds = words_to_int(wait.group(1)) or 1
                time.sleep(min(seconds, 30))
                continue
            self.execute_text(step, normalize(step), "macro", depth + 1)
            time.sleep(0.5)

    # ---------- screen ----------
    def take_screenshot(self, region: bool = False) -> None:
        try:
            DESKTOP.mkdir(parents=True, exist_ok=True)
            path = DESKTOP / f"BrickVono_{datetime.now():%Y%m%d_%H%M%S}.png"
            pyautogui.screenshot().save(path)
            log.info("Screenshot saved: %s", path)
        except Exception as exc:
            log.error("Screenshot error: %s", exc)

    def read_screen_text(self) -> Optional[str]:
        if not OCR_AVAILABLE:
            log.warning("OCR packages missing: pip install opencv-python numpy pillow pytesseract")
            return None
        if Path(TESSERACT_PATH).is_file():
            pytesseract.pytesseract.tesseract_cmd = TESSERACT_PATH
        elif not shutil.which("tesseract"):
            log.warning("Tesseract OCR was not found. Install it first.")
            return None
        image = pyautogui.screenshot()
        gray = cv2.cvtColor(np.array(image), cv2.COLOR_RGB2GRAY)
        gray = cv2.resize(gray, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
        gray = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[1]
        text = pytesseract.image_to_string(
            gray, lang="eng", config="--oem 3 --psm 11", timeout=45).strip()
        return text or "No readable text detected."

    def analyze_screen(self, action: str = "show") -> None:
        try:
            text = self.read_screen_text()
            if text is None:
                return
            if action == "copy":
                pyperclip.copy(text)
                log.info("Screen text copied to clipboard.")
            elif action == "speak":
                self.speak(text[:600])
            else:
                (DESKTOP / "BrickVono_OCR.txt").write_text(text, encoding="utf-8")
                log.info("OCR result saved to Desktop/BrickVono_OCR.txt")
                self.emit("analysis", text)
        except Exception as exc:
            log.error("OCR error: %s", exc)

    # ---------- shutdown ----------
    def shutdown(self) -> None:
        self.running = False
        self.cancel_timers()
        self.stop_listening()


# ============================================================
# COMMAND DEFINITIONS (data tables + handlers)
# ============================================================

# (name, category, "key+key", "phrase|phrase|...")
HOTKEYS = [
    # Editing
    ("copy", "Editing", "ctrl+c", "copy|copy selected text|copy selection|copy this"),
    ("cut", "Editing", "ctrl+x", "cut|cut selected text|cut selection"),
    ("paste", "Editing", "ctrl+v", "paste|paste text|paste clipboard"),
    ("paste_plain", "Editing", "ctrl+shift+v", "paste plain text|paste without formatting"),
    ("select_all", "Editing", "ctrl+a", "select all|select everything|highlight all"),
    ("undo", "Editing", "ctrl+z", "undo|undo last action|go back one action"),
    ("redo", "Editing", "ctrl+y", "redo|redo last action"),
    ("save", "Editing", "ctrl+s", "save|save file|save document|save changes"),
    ("save_as", "Editing", "ctrl+shift+s", "save as|save file as"),
    ("open_file_dialog", "Editing", "ctrl+o", "open file dialog|open a file"),
    ("print", "Editing", "ctrl+p", "print|print page|print document"),
    ("find", "Editing", "ctrl+f", "find|find text|find on page|search in page"),
    ("find_next", "Editing", "f3", "find next|next match"),
    ("replace", "Editing", "ctrl+h", "find and replace|replace text"),
    ("bold", "Editing", "ctrl+b", "bold|make bold|bold text"),
    ("italic", "Editing", "ctrl+i", "italic|make italic"),
    ("underline", "Editing", "ctrl+u", "underline|underline text"),
    ("line_start", "Editing", "home", "go to line start|start of line"),
    ("line_end", "Editing", "end", "go to line end|end of line"),
    ("doc_top", "Editing", "ctrl+home", "go to top of document|top of document|go to the top"),
    ("doc_bottom", "Editing", "ctrl+end", "go to bottom of document|bottom of document|go to the bottom"),
    ("sel_to_end", "Editing", "shift+end", "select to end of line"),
    ("sel_to_start", "Editing", "shift+home", "select to start of line"),
    ("sel_word_right", "Editing", "ctrl+shift+right", "select next word"),
    ("sel_word_left", "Editing", "ctrl+shift+left", "select previous word"),
    ("word_right", "Editing", "ctrl+right", "next word|move to next word"),
    ("word_left", "Editing", "ctrl+left", "previous word|move to previous word"),
    ("del_word_back", "Editing", "ctrl+backspace", "delete previous word|delete last word|delete word"),
    ("del_word_fwd", "Editing", "ctrl+delete", "delete next word"),
    ("page_up", "Editing", "pageup", "page up"),
    ("page_down", "Editing", "pagedown", "page down"),
    ("emoji", "Editing", "win+.", "open emoji panel|insert emoji|emoji picker"),
    ("new_document", "Editing", "ctrl+n", "new document|create new document"),
    # Browser
    ("new_tab", "Browser", "ctrl+t", "new tab|open new tab|create new tab"),
    ("close_tab", "Browser", "ctrl+w", "close tab|close current tab|close this tab"),
    ("reopen_tab", "Browser", "ctrl+shift+t", "reopen tab|reopen closed tab|restore tab"),
    ("next_tab", "Browser", "ctrl+tab", "next tab|switch to next tab"),
    ("prev_tab", "Browser", "ctrl+shift+tab", "previous tab|switch to previous tab"),
    ("new_window", "Browser", "ctrl+n", "new window|open new window|create new window"),
    ("private_window", "Browser", "ctrl+shift+n", "private window|incognito window|open incognito"),
    ("address_bar", "Browser", "ctrl+l", "address bar|focus address bar|select address bar"),
    ("bookmark", "Browser", "ctrl+d", "bookmark page|bookmark this|add bookmark"),
    ("history", "Browser", "ctrl+h", "show history|browser history|open history"),
    ("downloads", "Browser", "ctrl+j", "show downloads|browser downloads"),
    ("dev_tools", "Browser", "f12", "developer tools|open dev tools|inspect element"),
    ("hard_refresh", "Browser", "ctrl+shift+r", "hard refresh|force reload|clear cache reload"),
    ("refresh", "Browser", "f5", "refresh|refresh page|reload page|reload window"),
    ("go_back", "Browser", "alt+left", "go back|back page|previous page"),
    ("go_forward", "Browser", "alt+right", "go forward|forward page|next page"),
    ("browser_home", "Browser", "alt+home", "browser home|go to home page"),
    ("stop_loading", "Browser", "esc", "stop loading|stop page"),
    ("zoom_in", "Browser", "ctrl+=", "zoom in|make bigger|increase zoom"),
    ("zoom_out", "Browser", "ctrl+-", "zoom out|make smaller|decrease zoom"),
    ("zoom_reset", "Browser", "ctrl+0", "reset zoom|normal zoom|default zoom"),
    ("fullscreen", "Browser", "f11", "full screen|toggle full screen|exit full screen"),
    ("view_source", "Browser", "ctrl+u", "view source|view page source"),
    ("bookmarks_bar", "Browser", "ctrl+shift+b", "toggle bookmarks bar|show bookmarks bar"),
    ("tab_search", "Browser", "ctrl+shift+a", "search tabs|tab search"),
    ("browser_task_manager", "Browser", "shift+esc", "browser task manager"),
    # Code editor
    ("command_palette", "Code Editor", "ctrl+shift+p", "command palette|open command palette"),
    ("quick_open", "Code Editor", "ctrl+p", "quick open|quick open file|go to file"),
    ("toggle_sidebar", "Code Editor", "ctrl+b", "toggle sidebar|show sidebar|hide sidebar"),
    ("toggle_terminal", "Code Editor", "ctrl+`", "toggle terminal|show terminal|hide terminal"),
    ("toggle_comment", "Code Editor", "ctrl+/", "comment line|toggle comment|comment code"),
    ("format_document", "Code Editor", "shift+alt+f", "format document|format code|beautify code"),
    ("go_to_line", "Code Editor", "ctrl+g", "go to line"),
    ("go_to_definition", "Code Editor", "f12", "go to definition"),
    ("split_editor", "Code Editor", "ctrl+\\", "split editor|split view"),
    ("run_debug", "Code Editor", "f5", "run debugger|start debugging|run code"),
    # Windows
    ("show_desktop", "Windows", "win+d", "show desktop|go to desktop|display desktop|minimize all windows|hide all windows"),
    ("lock", "Windows", "win+l", "lock computer|lock pc|lock my computer|lock windows|lock the screen|lock device"),
    ("task_view", "Windows", "win+tab", "task view|show task view|show open windows"),
    ("snap_left", "Windows", "win+left", "snap left|snap window left|window to the left"),
    ("snap_right", "Windows", "win+right", "snap right|snap window right|window to the right"),
    ("maximize", "Windows", "win+up", "maximize window|maximize this window|maximize current window|make window big|expand window|fill the screen|maximize active window"),
    ("restore", "Windows", "win+down", "restore window|restore this window|restore current window|bring window back|unmaximize window"),
    ("minimize_all", "Windows", "win+m", "minimize everything"),
    ("restore_all", "Windows", "win+shift+m", "restore all windows|restore minimized windows"),
    ("move_next_monitor", "Windows", "win+shift+right", "move to next monitor|send window to next screen"),
    ("move_prev_monitor", "Windows", "win+shift+left", "move to previous monitor|send window to previous screen"),
    ("new_desktop", "Windows", "win+ctrl+d", "new virtual desktop|create virtual desktop|make a new desktop|add desktop"),
    ("next_desktop", "Windows", "win+ctrl+right", "switch desktop|next desktop|go to next desktop|move to next desktop"),
    ("prev_desktop", "Windows", "win+ctrl+left", "previous desktop|go to previous desktop"),
    ("close_desktop", "Windows", "win+ctrl+f4", "close virtual desktop|remove current desktop|close this desktop"),
    ("close_window", "Windows", "alt+f4", "close window|close this window|close active window|exit current window|close current application|close current app|close application"),
    ("switch_window", "Windows", "alt+tab", "switch window|switch to next window|next window|change window|switch applications"),
    ("start_menu", "Windows", "win", "open start menu|start menu|show start menu"),
    ("win_search", "Windows", "win+s", "open windows search|search windows|search my computer"),
    ("run_dialog", "Windows", "win+r", "open run dialog|run dialog|open run"),
    ("quick_settings", "Windows", "win+a", "quick settings|open quick settings|action center"),
    ("notifications", "Windows", "win+n", "show notifications|open notifications|notification center"),
    ("widgets", "Windows", "win+w", "open widgets|show widgets"),
    ("clipboard_history", "Windows", "win+v", "clipboard history|show clipboard history"),
    ("project_screen", "Windows", "win+p", "project screen|display options|connect to projector"),
    ("game_bar", "Windows", "win+g", "open game bar|game bar"),
    ("snip_region", "Screen", "win+shift+s", "screenshot region|snip screen|snip region|select screenshot area"),
    ("screen_record", "Screen", "win+alt+r", "record screen|start screen recording|stop screen recording"),
    ("windows_settings", "Windows", "win+i", "open settings|launch settings|open windows settings"),
    ("file_explorer", "Windows", "win+e", "open file explorer|launch file explorer|open explorer"),
    ("magnifier_on", "Accessibility", "win+=", "turn on magnifier|start magnifier|magnify screen"),
    ("magnifier_off", "Accessibility", "win+esc", "turn off magnifier|close magnifier"),
    ("narrator", "Accessibility", "win+ctrl+enter", "toggle narrator|start narrator|stop narrator"),
    ("voice_typing", "Accessibility", "win+h", "windows voice typing|open voice typing"),
    ("cast_screen", "Windows", "win+k", "cast screen|connect wireless display"),
    ("window_menu", "Windows", "alt+space", "window menu|open window menu"),
    ("snap_layouts", "Windows", "win+z", "snap layouts|show snap layouts"),
    ("task_manager_hotkey", "Windows", "ctrl+shift+esc", "open task manager|launch task manager|show task manager|start task manager"),
    ("hidden_icons", "Windows", "win+b", "show hidden icons|focus system tray"),
    ("copy_screenshot", "Screen", "printscreen", "copy screenshot|screenshot to clipboard"),
    ("window_screenshot", "Screen", "alt+printscreen", "screenshot window|capture active window"),
    # Explorer
    ("rename", "Explorer", "f2", "rename|rename file|rename selected"),
    ("properties", "Explorer", "alt+enter", "properties|show properties|file properties"),
    ("up_folder", "Explorer", "alt+up", "go up one folder|up one folder|parent folder"),
    ("new_folder_here", "Explorer", "ctrl+shift+n", "new folder here|create folder here"),
    ("preview_pane", "Explorer", "alt+p", "toggle preview pane|preview pane"),
    # Media
    ("play_pause", "Media", "playpause", "play music|pause music|play pause|toggle playback|resume music|pause video|play video|pause media"),
    ("next_track", "Media", "nexttrack", "next track|next song|skip song|skip track"),
    ("prev_track", "Media", "prevtrack", "previous track|previous song|last song"),
    ("stop_media", "Media", "stop", "stop music|stop playback|stop media"),
    ("mute", "Media", "volumemute", "mute volume|mute sound|silence sound|turn sound off|mute my computer|unmute volume|unmute sound"),
]

KEY_COMMANDS = [
    ("key_enter", "enter", "press enter|hit enter|press return"),
    ("key_escape", "esc", "press escape|hit escape|press the escape key"),
    ("key_tab", "tab", "press tab|hit tab"),
    ("key_space", "space", "press space|hit space|press spacebar"),
    ("key_backspace", "backspace", "press backspace|hit backspace|delete character"),
    ("key_delete", "delete", "press delete key|hit delete key"),
    ("key_up", "up", "arrow up|press up|press up arrow|go up"),
    ("key_down", "down", "arrow down|press down|press down arrow|go down"),
    ("key_left", "left", "arrow left|press left|press left arrow|go left"),
    ("key_right", "right", "arrow right|press right|press right arrow|go right"),
    ("key_home", "home", "press home|hit home"),
    ("key_end", "end", "press end|hit end"),
]

APPS = {
    "notepad": "notepad.exe", "calculator": "calc.exe", "paint": "mspaint.exe",
    "file explorer": "explorer.exe", "task manager": "taskmgr.exe",
    "command prompt": "cmd.exe", "terminal": "wt.exe", "powershell": "powershell.exe",
    "control panel": "control.exe", "snipping tool": "snippingtool.exe",
    "character map": "charmap.exe", "wordpad": "write.exe",
    "registry editor": "regedit.exe", "services": "services.msc",
    "device manager": "devmgmt.msc", "disk management": "diskmgmt.msc",
    "resource monitor": "resmon.exe", "system information": "msinfo32.exe",
    "event viewer": "eventvwr.msc", "computer management": "compmgmt.msc",
    "disk cleanup": "cleanmgr.exe", "remote desktop": "mstsc.exe",
    "windows security": "windowsdefender:", "magnifier": "magnify.exe",
    "on screen keyboard": "osk.exe", "sticky notes": "ms-stickynotes:",
    "clock": "ms-clock:", "alarms": "ms-clock:", "calendar": "outlookcal:",
    "mail": "outlookmail:", "maps": "bingmaps:", "photos": "ms-photos:",
    "camera": "microsoft.windows.camera:", "microsoft store": "ms-windows-store:",
    "xbox": "xbox:", "voice recorder": "ms-callrecording:",
    "word": "winword", "excel": "excel", "powerpoint": "powerpnt",
    "outlook": "outlook", "onenote": "onenote", "teams": "msteams:",
    "vscode": "code", "visual studio code": "code", "blender": "blender",
    "spotify": "spotify", "discord": "discord", "steam": "steam",
    "obs": "obs64.exe", "epic games": "com.epicgames.launcher://",
    "vlc": "vlc", "whatsapp": "whatsapp:", "telegram": "telegram",
    "zoom": "zoom", "slack": "slack", "notepad plus plus": "notepad++",
    "git bash": "git-bash", "python": "python", "android studio": "studio64",
    "photoshop": "photoshop", "premiere": "premiere", "unity": "unityhub",
}

BROWSERS = {
    "brave": [r"%ProgramFiles%\BraveSoftware\Brave-Browser\Application\brave.exe",
              r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\brave.exe"],
    "chrome": [r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
               r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
               r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"],
    "edge": [r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
             r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"],
    "firefox": [r"%ProgramFiles%\Mozilla Firefox\firefox.exe",
                r"%ProgramFiles(x86)%\Mozilla Firefox\firefox.exe"],
    "opera": [r"%LOCALAPPDATA%\Programs\Opera\opera.exe"],
}

WEBSITES = {
    "google": "https://google.com", "youtube": "https://youtube.com",
    "github": "https://github.com", "chatgpt": "https://chatgpt.com",
    "claude": "https://claude.ai", "gmail": "https://mail.google.com",
    "wikipedia": "https://wikipedia.org", "discord": "https://discord.com/app",
    "reddit": "https://reddit.com", "stackoverflow": "https://stackoverflow.com",
    "modrinth": "https://modrinth.com", "minecraft": "https://minecraft.net",
    "twitch": "https://twitch.tv", "instagram": "https://instagram.com",
    "facebook": "https://facebook.com", "twitter": "https://x.com", "x": "https://x.com",
    "canva": "https://canva.com", "roblox": "https://roblox.com",
    "w3schools": "https://w3schools.com", "python website": "https://python.org",
    "pypi": "https://pypi.org", "hugging face": "https://huggingface.co",
    "curseforge": "https://curseforge.com", "itch io": "https://itch.io",
    "figma": "https://figma.com", "notion": "https://notion.so",
    "linkedin": "https://linkedin.com", "netflix": "https://netflix.com",
    "amazon": "https://amazon.com", "ebay": "https://ebay.com",
    "whatsapp web": "https://web.whatsapp.com", "telegram web": "https://web.telegram.org",
    "google drive": "https://drive.google.com", "google docs": "https://docs.google.com",
    "google sheets": "https://sheets.google.com", "google slides": "https://slides.google.com",
    "google maps": "https://maps.google.com", "google calendar": "https://calendar.google.com",
    "google translate": "https://translate.google.com", "google photos": "https://photos.google.com",
    "outlook web": "https://outlook.live.com", "onedrive": "https://onedrive.live.com",
    "dropbox": "https://dropbox.com", "trello": "https://trello.com",
    "pinterest": "https://pinterest.com", "tiktok": "https://tiktok.com",
    "imdb": "https://imdb.com", "steam store": "https://store.steampowered.com",
    "epic store": "https://store.epicgames.com", "geeksforgeeks": "https://geeksforgeeks.org",
    "mdn": "https://developer.mozilla.org", "kaggle": "https://kaggle.com",
    "leetcode": "https://leetcode.com", "codepen": "https://codepen.io",
    "replit": "https://replit.com", "vercel": "https://vercel.com",
    "npm": "https://npmjs.com", "docker hub": "https://hub.docker.com",
    "openai": "https://openai.com", "anthropic": "https://anthropic.com",
    "spotify web": "https://open.spotify.com", "soundcloud": "https://soundcloud.com",
    "booking": "https://booking.com", "aliexpress": "https://aliexpress.com",
    "speedtest": "https://speedtest.net", "virustotal": "https://virustotal.com",
}

SETTINGS_PAGES = {
    "display": "display", "sound": "sound", "notification": "notifications",
    "power": "powersleep", "storage": "storagesense", "bluetooth": "bluetooth",
    "printer": "printers", "mouse": "mousetouchpad", "typing": "typing",
    "wifi": "network-wifi", "ethernet": "network-ethernet", "vpn": "network-vpn",
    "proxy": "network-proxy", "personalization": "personalization",
    "background": "personalization-background", "color": "personalization-colors",
    "lock screen": "lockscreen", "theme": "themes", "taskbar": "taskbar",
    "start menu": "personalization-start", "apps": "appsfeatures",
    "default apps": "defaultapps", "startup apps": "startupapps",
    "account": "yourinfo", "date and time": "dateandtime", "language": "regionlanguage",
    "gaming": "gaming-gamebar", "accessibility": "easeofaccess",
    "privacy": "privacy", "windows update": "windowsupdate", "about": "about",
    "night light": "nightlight", "clipboard": "clipboard", "multitasking": "multitasking",
    "battery": "batterysaver", "microphone privacy": "privacy-microphone",
    "camera privacy": "privacy-webcam", "recovery": "recovery",
}

SEARCH_ENGINES = [
    ("google", "https://www.google.com/search?q={q}", "Google",
     ("search for", "search", "google", "look up")),
    ("youtube", "https://www.youtube.com/results?search_query={q}", "YouTube",
     ("search youtube for", "search youtube", "youtube search", "play on youtube")),
    ("wikipedia", "https://en.wikipedia.org/w/index.php?search={q}", "Wikipedia",
     ("search wikipedia for", "wikipedia")),
    ("images", "https://www.google.com/search?tbm=isch&q={q}", "Images",
     ("search images of", "image search", "show pictures of")),
    ("maps", "https://www.google.com/maps/search/{q}", "Maps",
     ("show map of", "map of", "navigate to", "directions to", "find on map")),
    ("amazon", "https://www.amazon.com/s?k={q}", "Amazon",
     ("search amazon for", "amazon search")),
    ("github", "https://github.com/search?q={q}", "GitHub",
     ("search github for", "github search")),
    ("stackoverflow", "https://stackoverflow.com/search?q={q}", "Stack Overflow",
     ("search stack overflow for", "stack overflow search")),
    ("reddit", "https://www.reddit.com/search/?q={q}", "Reddit",
     ("search reddit for", "reddit search")),
    ("spotify", "https://open.spotify.com/search/{q}", "Spotify",
     ("search spotify for", "spotify search")),
    ("imdb", "https://www.imdb.com/find?q={q}", "IMDb",
     ("search imdb for", "imdb search")),
    ("ebay", "https://www.ebay.com/sch/i.html?_nkw={q}", "eBay",
     ("search ebay for", "ebay search")),
    ("pypi", "https://pypi.org/search/?q={q}", "PyPI",
     ("search pypi for", "pip search")),
    ("npm", "https://www.npmjs.com/search?q={q}", "npm",
     ("search npm for", "npm search")),
    ("define", "https://www.google.com/search?q=define+{q}", "Dictionary",
     ("define", "meaning of", "definition of")),
    ("weather", "https://www.google.com/search?q=weather+{q}", "Weather",
     ("weather in", "weather for", "forecast for")),
    ("news", "https://news.google.com/search?q={q}", "News",
     ("news about", "latest news on")),
    ("scholar", "https://scholar.google.com/scholar?q={q}", "Scholar",
     ("search scholar for", "research papers on")),
    ("shopping", "https://www.google.com/search?tbm=shop&q={q}", "Shopping",
     ("shop for", "price of", "buy")),
    ("docs", "https://www.google.com/search?q={q}+documentation", "Docs",
     ("documentation for", "docs for")),
    ("mdn", "https://developer.mozilla.org/en-US/search?q={q}", "MDN",
     ("search mdn for",)),
    ("flights", "https://www.google.com/travel/flights?q=flights+to+{q}", "Flights",
     ("flights to",)),
]

SPECIAL_FOLDERS = {
    "desktop": "Desktop", "downloads": "Downloads", "documents": "Documents",
    "pictures": "Pictures", "music": "Music", "videos": "Videos",
}

DOWNLOAD_GROUPS = {
    "Images": {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".svg", ".heic"},
    "Videos": {".mp4", ".mkv", ".avi", ".mov", ".wmv", ".webm"},
    "Audio": {".mp3", ".wav", ".flac", ".aac", ".ogg", ".m4a"},
    "Documents": {".pdf", ".doc", ".docx", ".txt", ".xls", ".xlsx", ".ppt", ".pptx", ".csv", ".md"},
    "Archives": {".zip", ".rar", ".7z", ".tar", ".gz"},
    "Programs": {".exe", ".msi", ".apk"},
    "Code": {".py", ".js", ".html", ".css", ".json", ".java", ".cpp", ".c", ".cs"},
}


def build_registry(core: Assistant) -> None:
    add = core.registry.add

    def S(name: str, cat: str, desc: str, phrases, fn: Callable[[], None],
          dangerous: bool = False) -> None:
        add(name, cat, desc, lambda _arg, f=fn: f(), phrases=phrases, dangerous=dangerous)

    def P(name: str, cat: str, desc: str, prefixes, fn: Callable[[str], None],
          phrases=(), dangerous: bool = False) -> None:
        add(name, cat, desc, fn, phrases=phrases, prefixes=prefixes, dangerous=dangerous)

    # ---------------- hotkey table ----------------
    for name, cat, combo, phrases in HOTKEYS:
        keys = tuple(combo.split("+")) if combo != "ctrl+=" else ("ctrl", "=")
        if combo == "win+=":
            keys = ("win", "=")
        if combo == "win+.":
            keys = ("win", ".")
        if combo == "ctrl+-":
            keys = ("ctrl", "-")
        if combo == "ctrl+/":
            keys = ("ctrl", "/")
        if combo == "ctrl+\\":
            keys = ("ctrl", "\\")
        if combo == "ctrl+`":
            keys = ("ctrl", "`")
        label = "+".join(k.title() if len(k) > 1 else k.upper() for k in keys)
        if len(keys) == 1:
            S(name, cat, f"Press {label}", phrases.split("|"),
              lambda k=keys[0]: core.press(k))
        else:
            S(name, cat, f"Shortcut {label}", phrases.split("|"),
              lambda k=keys: core.hotkey(*k))

    for name, key, phrases in KEY_COMMANDS:
        S(name, "Keyboard", f"Press {key}", phrases.split("|"),
          lambda k=key: core.press(k))

    P("press_keys", "Keyboard", "Press any key or combo: 'press control shift s', 'press f5', 'press down 5 times'",
      ("press", "hit", "tap"), core.press_combo)

    S("minimize_window", "Windows", "Minimize the active window",
      ["minimize window", "minimize this window", "hide window", "hide this window",
       "minimize current window", "send window to taskbar", "minimize active window",
       "make window small", "shrink window"],
      lambda: (core.hotkey("alt", "space"), time.sleep(0.2), core.press("n")))
    S("select_line", "Editing", "Select the current line",
      ["select line", "select this line", "select current line"],
      lambda: (core.press("home"), core.hotkey("shift", "end")))
    S("delete_line", "Editing", "Delete the current line",
      ["delete line", "delete this line", "delete current line"],
      lambda: (core.press("home"), core.hotkey("shift", "end"), core.press("backspace")))
    S("select_word", "Editing", "Select the word under the cursor",
      ["select word", "select this word"],
      lambda: (core.hotkey("ctrl", "left"), core.hotkey("ctrl", "shift", "right")))
    S("delete_selection", "Editing", "Delete the selected items (asks first)",
      ["delete selection", "delete selected", "delete this", "delete selected files"],
      lambda: core.press("delete"), dangerous=True)

    P("switch_to_tab", "Browser", "Jump to browser tab number N (1-8)",
      ("switch to tab", "go to tab", "tab number"),
      lambda a: core.hotkey("ctrl", str(words_to_int(a) or 1)) if (words_to_int(a) or 0) in range(1, 9)
      else log.info("Say a tab number from one to eight."))
    P("taskbar_app", "Windows", "Open the Nth app pinned to the taskbar",
      ("taskbar app", "pinned app"),
      lambda a: core.hotkey("win", str(words_to_int(a) or 1)) if (words_to_int(a) or 0) in range(1, 10)
      else log.info("Say a number from one to nine."))

    # ---------------- mouse ----------------
    def mouse_dir(arg: str, drag: bool = False) -> None:
        tokens = normalize(arg).split()
        direction = next((t for t in tokens if t in {"left", "right", "up", "down"}), None)
        if not direction:
            log.info("Say a direction: left, right, up or down.")
            return
        rest = " ".join(t for t in tokens if t != direction)
        amount = words_to_int(rest) if rest else None
        step = amount if amount else core.settings.mouse_step
        dx = {"left": -step, "right": step}.get(direction, 0)
        dy = {"up": -step, "down": step}.get(direction, 0)
        if drag:
            pyautogui.drag(dx, dy, duration=0.3, button="left")
            log.info("Dragged %s %d px.", direction, step)
        else:
            pyautogui.moveRel(dx, dy, duration=0.15)
            log.info("Mouse moved %s %d px.", direction, step)

    def mouse_to(arg: str) -> None:
        width, height = pyautogui.size()
        margin = 12
        spots = {"center": (width // 2, height // 2),
                 "top left": (margin, margin), "top right": (width - margin, margin),
                 "bottom left": (margin, height - margin),
                 "bottom right": (width - margin, height - margin),
                 "top": (width // 2, margin), "bottom": (width // 2, height - margin),
                 "left": (margin, height // 2), "right": (width - margin, height // 2)}
        spot = spots.get(normalize(arg))
        if not spot:
            log.info("Try: center, top left, top right, bottom left, bottom right.")
            return
        pyautogui.moveTo(*spot, duration=0.2)
        log.info("Mouse moved to %s.", arg)

    def click_action(name: str, fn: Callable[[], None], phrases: list[str]) -> None:
        S(name, "Mouse", name.replace("_", " ").title(), phrases, fn)

    click_action("mouse_click", pyautogui.click,
                 ["mouse click", "click mouse", "left click", "click once", "single click",
                  "left mouse button", "click"])
    click_action("double_click", pyautogui.doubleClick,
                 ["double click", "mouse double click", "double tap", "click twice"])
    click_action("right_click", pyautogui.rightClick,
                 ["right click", "mouse right click", "right mouse button"])
    click_action("middle_click", pyautogui.middleClick, ["middle click", "mouse middle click"])
    click_action("triple_click", pyautogui.tripleClick,
                 ["triple click", "select paragraph", "click three times"])
    click_action("mouse_hold", pyautogui.mouseDown, ["hold mouse", "mouse down", "press and hold"])
    click_action("mouse_release", pyautogui.mouseUp, ["release mouse", "mouse up", "let go"])
    S("scroll_up", "Mouse", "Scroll up", ["scroll up", "mouse scroll up", "scroll upwards", "move page up"],
      lambda: pyautogui.scroll(core.settings.scroll_amount * 60))
    S("scroll_down", "Mouse", "Scroll down", ["scroll down", "mouse scroll down", "scroll downwards", "move page down"],
      lambda: pyautogui.scroll(-core.settings.scroll_amount * 60))
    S("scroll_left", "Mouse", "Scroll left", ["scroll left"],
      lambda: pyautogui.hscroll(-core.settings.scroll_amount * 60))
    S("scroll_right", "Mouse", "Scroll right", ["scroll right"],
      lambda: pyautogui.hscroll(core.settings.scroll_amount * 60))
    S("scroll_top", "Mouse", "Scroll to top", ["scroll to top", "scroll to the top"],
      lambda: core.hotkey("ctrl", "home"))
    S("scroll_bottom", "Mouse", "Scroll to bottom", ["scroll to bottom", "scroll to the bottom"],
      lambda: core.hotkey("ctrl", "end"))
    P("mouse_move", "Mouse", "Move pointer: 'move mouse left 200'",
      ("move mouse", "move cursor", "move pointer", "mouse"), mouse_dir)
    P("mouse_drag", "Mouse", "Drag: 'drag right 300'", ("drag",), lambda a: mouse_dir(a, True))
    P("mouse_to", "Mouse", "Jump pointer: 'mouse to center'", ("mouse to", "cursor to"), mouse_to)
    S("mouse_position", "Mouse", "Report pointer coordinates",
      ["where is the mouse", "mouse position", "cursor position"],
      lambda: core.reply("Mouse is at %d, %d." % tuple(pyautogui.position())))

    def set_mouse_step(arg: str) -> None:
        value = words_to_int(arg)
        if value and 5 <= value <= 1000:
            core.apply_settings(mouse_step=value)
            core.reply(f"Mouse step set to {value} pixels.")
        else:
            log.info("Pick a number between 5 and 1000.")

    P("set_mouse_step", "Mouse", "Set pointer step size", ("set mouse step to", "mouse step"),
      set_mouse_step)

    # ---------------- applications ----------------
    def open_app(name: str) -> None:
        core.launch(APPS[name], name)

    for app in APPS:
        S("app_" + app.replace(" ", "_"), "Apps", f"Open {app}",
          [f"open {app}", f"launch {app}", f"start {app}", f"run {app}"],
          lambda a=app: open_app(a))

    def open_browser(name: str) -> None:
        for template in BROWSERS[name]:
            path = Path(os.path.expandvars(template))
            if path.is_file():
                subprocess.Popen([str(path)])
                log.info("Opened %s.", name)
                return
        log.warning("%s was not found; trying the system launcher.", name.title())
        core.launch(name, name)

    for browser in BROWSERS:
        S("browser_" + browser, "Apps", f"Open {browser.title()}",
          [f"open {browser}", f"launch {browser}", f"start {browser}", f"run {browser}",
           f"open the {browser} browser"] + (
              ["open browser", "launch browser", "start browser", "open my browser"]
              if browser == "brave" else []),
          lambda b=browser: open_browser(b))

    PROCESS_NAMES = {"vscode": "Code.exe", "visual studio code": "Code.exe",
                     "word": "WINWORD.EXE", "excel": "EXCEL.EXE",
                     "powerpoint": "POWERPNT.EXE", "outlook": "OUTLOOK.EXE",
                     "file explorer": "explorer.exe", "calculator": "CalculatorApp.exe",
                     "brave": "brave.exe", "chrome": "chrome.exe", "edge": "msedge.exe",
                     "firefox": "firefox.exe", "opera": "opera.exe"}

    def process_name(arg: str) -> Optional[str]:
        arg = normalize(arg)
        if arg in PROCESS_NAMES:
            return PROCESS_NAMES[arg]
        if arg in APPS and APPS[arg].lower().endswith(".exe"):
            return APPS[arg]
        name = arg.replace(" ", "")
        return name + ".exe" if re.fullmatch(r"[\w.\-]+", name) else None

    def close_app(arg: str, force: bool = False) -> None:
        proc = process_name(arg)
        if not proc or not IS_WIN:
            log.info("Say the app name, for example: close notepad.")
            return
        if proc.lower() == "explorer.exe":
            log.warning("Refusing to close the Windows shell.")
            return
        cmd = ["taskkill", "/IM", proc] + (["/F"] if force else [])
        result = subprocess.run(cmd, capture_output=True, text=True, creationflags=NO_WINDOW)
        log.info("%s", (result.stdout or result.stderr).strip().splitlines()[0]
                 if (result.stdout or result.stderr).strip() else "Done.")

    P("close_app", "Apps", "Close an app politely: 'close notepad'", ("close app", "close", "quit"),
      lambda a: close_app(a))
    P("force_quit", "Apps", "Force kill a process (asks first)", ("force quit", "kill process", "kill"),
      lambda a: close_app(a, True), dangerous=True)

    def close_all_apps() -> None:
        if not IS_WIN:
            log.warning("This action requires Windows.")
            return
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        own_pid = os.getpid()
        skip_titles = {"Program Manager", "Windows Input Experience", "Settings"}
        closed = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def callback(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buffer = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buffer, length + 1)
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value != own_pid and buffer.value not in skip_titles:
                user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
                closed.append(buffer.value)
            return True

        user32.EnumWindows(callback, 0)
        log.info("Sent close request to %d window(s).", len(closed))

    S("close_all", "Apps", "Close every other visible window (asks first)",
      ["close all applications", "close all apps", "close every window", "close all windows"],
      close_all_apps, dangerous=True)

    # ---------------- websites ----------------
    for site, url in WEBSITES.items():
        S("site_" + site.replace(" ", "_"), "Websites", f"Open {url}",
          [f"open {site}", f"visit {site}", f"go to {site}", f"launch {site} website"],
          lambda u=url: core.open_url(u))

    def open_website(arg: str) -> None:
        name = normalize(arg)
        url = WEBSITES.get(name)
        if not url:
            if arg.startswith(("http://", "https://")):
                url = arg
            elif "." in arg and " " not in arg:
                url = "https://" + arg
            else:
                log.warning("Unknown website: %s", arg)
                return
        core.open_url(url)

    P("open_website", "Websites", "Open any website: 'open website example.com'",
      ("open website", "go to website", "visit website"), open_website)

    # ---------------- Windows settings pages ----------------
    for label, page in SETTINGS_PAGES.items():
        S("settings_" + label.replace(" ", "_"), "Settings Pages", f"Open {label} settings",
          [f"open {label} settings", f"show {label} settings"],
          lambda p=page, l=label: core.launch(f"ms-settings:{p}", f"{l} settings"))

    # ---------------- folders and files ----------------
    for key, folder in SPECIAL_FOLDERS.items():
        S("folder_" + key, "Folders & Files", f"Open {folder}",
          [f"open {key}", f"show {key}", f"go to {key} folder", f"open my {key} folder",
           f"open {key} folder"],
          lambda f=folder: core.open_path(Path.home() / f))
    S("folder_home", "Folders & Files", "Open home folder",
      ["open home", "open home folder", "open my home folder"],
      lambda: core.open_path(Path.home()))
    S("folder_project", "Folders & Files", "Open the BrickVono folder",
      ["open project folder", "open brickvono folder"], lambda: core.open_path(BASE_DIR))
    S("folder_logs", "Folders & Files", "Open the log folder", ["open log folder", "open logs"],
      lambda: core.open_path(LOG_DIR))
    S("folder_screenshots", "Folders & Files", "Open the screenshots (Desktop) folder",
      ["open screenshots folder", "open screenshots"], lambda: core.open_path(DESKTOP))
    S("folder_appdata", "Folders & Files", "Open AppData",
      ["open app data", "open appdata"],
      lambda: core.open_path(Path(os.environ.get("APPDATA", str(Path.home())))))
    S("folder_temp", "Folders & Files", "Open the temp folder",
      ["open temp folder", "open temporary files"],
      lambda: core.open_path(Path(os.environ.get("TEMP", str(Path.home())))))
    S("folder_startup", "Folders & Files", "Open the Startup folder",
      ["open startup folder"], lambda: core.launch("shell:startup", "startup folder"))
    S("this_pc", "Folders & Files", "Open This PC",
      ["open this pc", "open my computer"], lambda: core.launch("shell:MyComputerFolder", "This PC"))
    S("recycle_bin_open", "Folders & Files", "Open the Recycle Bin",
      ["open recycle bin", "show recycle bin"],
      lambda: core.launch("shell:RecycleBinFolder", "Recycle Bin"))

    def create_folder(arg: str) -> None:
        name = arg.strip()
        if not name or re.search(r'[<>:"/\\|?*]', name):
            log.warning("Invalid folder name.")
            return
        path = DESKTOP / name
        path.mkdir(parents=True, exist_ok=True)
        log.info("Created folder: %s", path)

    def create_file(arg: str) -> None:
        name = arg.strip()
        if not name or re.search(r'[<>:"/\\|?*]', name):
            log.warning("Invalid file name.")
            return
        DESKTOP.mkdir(parents=True, exist_ok=True)
        path = DESKTOP / name
        path.touch(exist_ok=True)
        log.info("Created file: %s", path)

    P("create_folder", "Folders & Files", "Create a folder on the Desktop",
      ("create folder", "make folder", "new folder"), create_folder)
    P("create_file", "Folders & Files", "Create an empty file on the Desktop",
      ("create file", "make file", "new file"), create_file)

    def list_desktop() -> None:
        items = sorted(p.name for p in DESKTOP.iterdir()) if DESKTOP.exists() else []
        log.info("Desktop (%d items): %s", len(items), ", ".join(items[:25]) or "empty")

    S("list_desktop", "Folders & Files", "List Desktop items",
      ["list desktop files", "what is on my desktop"], list_desktop)

    def organize_downloads() -> None:
        folder = Path.home() / "Downloads"
        moved = 0
        for item in list(folder.iterdir()):
            if not item.is_file() or item.suffix.lower() in {".crdownload", ".part", ".tmp"}:
                continue
            group = next((g for g, exts in DOWNLOAD_GROUPS.items()
                          if item.suffix.lower() in exts), "Other")
            target_dir = folder / group
            target_dir.mkdir(exist_ok=True)
            target = target_dir / item.name
            counter = 1
            while target.exists():
                target = target_dir / f"{item.stem} ({counter}){item.suffix}"
                counter += 1
            try:
                shutil.move(str(item), str(target))
                moved += 1
            except Exception as exc:
                log.warning("Could not move %s: %s", item.name, exc)
        core.reply(f"Organized {moved} file(s) in Downloads.")

    S("organize_downloads", "Folders & Files", "Sort Downloads into type folders (asks first)",
      ["organize downloads", "sort downloads", "clean up downloads"],
      organize_downloads, dangerous=True)

    # ---------------- web search ----------------
    for key, template, label, prefixes in SEARCH_ENGINES:
        P("search_" + key, "Search", f"{label} search", prefixes,
          lambda a, t=template, l=label: core.search_web(t, a, l))

    def translate(arg: str) -> None:
        match = re.match(r"^(.+?)\s+(?:to|into)\s+(\w+)$", arg.strip(), re.I)
        if not match or match.group(2).lower() not in LANGUAGES:
            log.info("Say: translate <text> to <language>. Languages: %s", ", ".join(LANGUAGES))
            return
        text, lang = match.group(1), LANGUAGES[match.group(2).lower()]
        core.open_url(f"https://translate.google.com/?sl=auto&tl={lang}&text={quote_plus(text)}&op=translate")

    P("translate", "Search", "Translate text: 'translate hello to french'", ("translate",), translate)
    S("search_clipboard", "Search", "Google the clipboard text",
      ["search clipboard", "google clipboard", "search what i copied"],
      lambda: core.search_web("https://www.google.com/search?q={q}", pyperclip.paste(), "Google"))

    # ---------------- screen ----------------
    S("screenshot", "Screen", "Save a full screenshot to the Desktop",
      ["screenshot", "take screenshot", "capture screen", "take a screenshot",
       "capture my screen", "save screen image", "screen capture"], core.take_screenshot)
    S("ocr_show", "Screen", "OCR the screen and show the text",
      ["analyze screen", "analyse screen", "read screen", "screen analysis",
       "read text on screen", "scan screen", "extract screen text", "recognize screen text"],
      lambda: threading.Thread(target=core.analyze_screen, daemon=True).start())
    S("ocr_copy", "Screen", "OCR the screen and copy the text",
      ["copy screen text", "copy text from screen"],
      lambda: threading.Thread(target=core.analyze_screen, args=("copy",), daemon=True).start())
    S("ocr_speak", "Screen", "OCR the screen and read it aloud",
      ["read screen aloud", "read the screen out loud"],
      lambda: threading.Thread(target=core.analyze_screen, args=("speak",), daemon=True).start())
    S("screen_size", "Screen", "Report screen resolution",
      ["screen resolution", "what is my screen size"],
      lambda: core.reply("Screen is %d by %d pixels." % tuple(pyautogui.size())))

    # ---------------- audio / brightness ----------------
    def volume_by(direction: str, arg: str = "") -> None:
        percent = words_to_int(arg) if arg else 10
        presses = max(1, min(50, (percent or 10) // 2))
        pyautogui.press(f"volume{direction}", presses=presses, interval=0.01)
        log.info("Volume %s %s%%.", direction, presses * 2)

    S("volume_up", "Media", "Raise volume 10%",
      ["volume up", "increase volume", "raise volume", "make sound louder", "turn volume up"],
      lambda: volume_by("up"))
    S("volume_down", "Media", "Lower volume 10%",
      ["volume down", "decrease volume", "lower volume", "make sound quieter", "turn volume down"],
      lambda: volume_by("down"))
    P("volume_up_n", "Media", "Raise volume by N percent", ("volume up", "increase volume by"),
      lambda a: volume_by("up", a))
    P("volume_down_n", "Media", "Lower volume by N percent", ("volume down", "decrease volume by"),
      lambda a: volume_by("down", a))

    def set_volume(arg: str) -> None:
        level = words_to_int(arg.replace("percent", ""))
        if level is None or not 0 <= level <= 100:
            log.info("Say a level between zero and one hundred.")
            return
        pyautogui.press("volumedown", presses=50, interval=0.005)
        pyautogui.press("volumeup", presses=level // 2, interval=0.005)
        core.reply(f"Volume set to about {level} percent.")

    P("set_volume", "Media", "Set volume: 'set volume to 40'",
      ("set volume to", "volume to", "set sound to"), set_volume)
    S("volume_max", "Media", "Maximum volume", ["maximum volume", "volume max", "full volume"],
      lambda: pyautogui.press("volumeup", presses=50, interval=0.005))
    S("volume_min", "Media", "Minimum volume", ["minimum volume", "volume minimum"],
      lambda: pyautogui.press("volumedown", presses=50, interval=0.005))

    def brightness_set(level: int, relative: bool = False) -> None:
        if not IS_WIN:
            log.warning("Brightness control is only supported on Windows.")
            return
        base = ("$c=(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness).CurrentBrightness;"
                if relative else "$c=0;")
        value = "$c+(%d)" % level if relative else str(level)
        script = (base + f"$n=[Math]::Max(0,[Math]::Min(100,{value}));"
                  "(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods)"
                  ".WmiSetBrightness(1,$n)")
        subprocess.Popen(["powershell.exe", "-NoProfile", "-Command", script],
                         creationflags=NO_WINDOW)
        log.info("Brightness %s %d%% (built-in displays only).",
                 "changed by" if relative else "set to", level)

    S("brightness_up", "Media", "Raise brightness 20%",
      ["brightness up", "increase brightness", "make screen brighter", "turn brightness up"],
      lambda: brightness_set(20, True))
    S("brightness_down", "Media", "Lower brightness 20%",
      ["brightness down", "decrease brightness", "make screen darker", "turn brightness down"],
      lambda: brightness_set(-20, True))
    S("brightness_max", "Media", "Maximum brightness", ["maximum brightness", "brightness max"],
      lambda: brightness_set(100))
    S("brightness_min", "Media", "Minimum brightness", ["minimum brightness", "brightness min"],
      lambda: brightness_set(10))
    P("set_brightness", "Media", "Set brightness: 'set brightness to 60'",
      ("set brightness to", "brightness to"),
      lambda a: brightness_set(words_to_int(a.replace("percent", "")) or 50)
      if (words_to_int(a.replace("percent", "")) or -1) in range(0, 101)
      else log.info("Say a level between zero and one hundred."))

    # ---------------- power ----------------
    def power(args: list[str], label: str) -> None:
        if not IS_WIN:
            log.warning("Power commands require Windows.")
            return
        subprocess.Popen(args, creationflags=NO_WINDOW)
        log.warning("%s", label)

    S("shutdown", "Power", "Shut down the PC in 10 seconds",
      ["shut down", "shut down computer", "turn off computer", "power off"],
      lambda: power(["shutdown", "/s", "/t", "10"], "Shutting down in 10 seconds. Say 'cancel shutdown' to abort."),
      dangerous=True)
    S("restart", "Power", "Restart the PC in 10 seconds",
      ["restart computer", "reboot computer", "restart pc", "reboot"],
      lambda: power(["shutdown", "/r", "/t", "10"], "Restarting in 10 seconds. Say 'cancel shutdown' to abort."),
      dangerous=True)
    S("sleep", "Power", "Put the PC to sleep",
      ["sleep computer", "put computer to sleep", "go to sleep"],
      lambda: power(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"], "Going to sleep."),
      dangerous=True)
    S("hibernate", "Power", "Hibernate the PC", ["hibernate computer", "hibernate"],
      lambda: power(["shutdown", "/h"], "Hibernating."), dangerous=True)
    S("sign_out", "Power", "Sign out of Windows", ["sign out", "log out", "log off"],
      lambda: power(["shutdown", "/l"], "Signing out."), dangerous=True)
    S("cancel_shutdown", "Power", "Abort a pending shutdown or restart",
      ["cancel shutdown", "abort shutdown", "cancel restart"],
      lambda: power(["shutdown", "/a"], "Shutdown cancelled."))

    def shutdown_in(arg: str) -> None:
        seconds = parse_duration(arg)
        if not seconds:
            log.info("Say: shutdown in 30 minutes")
            return
        power(["shutdown", "/s", "/t", str(seconds)], f"Shutting down in {format_duration(seconds)}.")

    P("shutdown_in", "Power", "Schedule a shutdown (asks first)", ("shutdown in", "shut down in"),
      shutdown_in, dangerous=True)

    def empty_recycle() -> None:
        if IS_WIN:
            ctypes.windll.shell32.SHEmptyRecycleBinW(None, None, 0x7)
            core.reply("Recycle bin emptied.")

    S("empty_recycle_bin", "Power", "Empty the Recycle Bin (asks first)",
      ["empty recycle bin", "clear recycle bin", "empty the trash"], empty_recycle, dangerous=True)

    def flush_dns() -> None:
        result = subprocess.run(["ipconfig", "/flushdns"], capture_output=True, text=True,
                                creationflags=NO_WINDOW)
        log.info("%s", result.stdout.strip().splitlines()[-1] if result.stdout.strip() else "Done.")

    S("flush_dns", "Network", "Flush the DNS cache", ["flush dns", "clear dns cache"], flush_dns)

    # ---------------- system information ----------------
    S("time", "System Info", "Current time",
      ["what time is it", "tell me the time", "current time", "show time", "time now"],
      lambda: core.reply(datetime.now().strftime("It is %H:%M.")))
    S("date", "System Info", "Today's date",
      ["what is today's date", "what date is it", "show date", "tell me today's date", "current date"],
      lambda: core.reply(datetime.now().strftime("Today is %A, %d %B %Y.")))
    S("weekday", "System Info", "Day of the week", ["what day is it", "which day is it"],
      lambda: core.reply(datetime.now().strftime("It is %A.")))
    S("week_number", "System Info", "ISO week number", ["what week is it", "week number"],
      lambda: core.reply(f"We are in week {datetime.now().isocalendar()[1]}."))
    S("day_of_year", "System Info", "Day of the year", ["what day of the year is it"],
      lambda: core.reply(f"Day {datetime.now().timetuple().tm_yday} of the year."))

    def battery() -> None:
        info = psutil.sensors_battery() if psutil else None
        if not info:
            log.info("No battery information available.")
            return
        core.reply(f"Battery is at {info.percent:.0f} percent, "
                   f"{'charging' if info.power_plugged else 'on battery'}.")

    def need_psutil(fn: Callable[[], None]) -> Callable[[], None]:
        def wrapper() -> None:
            if psutil is None:
                log.warning("Install psutil for this command: pip install psutil")
                return
            fn()
        return wrapper

    S("battery", "System Info", "Battery level", ["battery level", "how much battery", "battery status", "show battery"],
      need_psutil(battery))
    S("cpu", "System Info", "CPU usage", ["cpu usage", "how busy is my cpu", "processor usage"],
      need_psutil(lambda: core.reply(f"CPU usage is {psutil.cpu_percent(interval=0.6):.0f} percent.")))
    S("ram", "System Info", "Memory usage", ["memory usage", "ram usage", "how much memory is used"],
      need_psutil(lambda: core.reply(
          f"Memory is {psutil.virtual_memory().percent:.0f} percent used, "
          f"{psutil.virtual_memory().available / 1e9:.1f} gigabytes free.")))

    def disk() -> None:
        usage = shutil.disk_usage(Path.home().anchor or "/")
        core.reply(f"Disk is {usage.used / usage.total * 100:.0f} percent used, "
                   f"{usage.free / 1e9:.0f} gigabytes free.")

    S("disk", "System Info", "Disk usage", ["disk usage", "storage usage", "how much disk space is left"], disk)

    def uptime() -> None:
        if IS_WIN:
            seconds = ctypes.windll.kernel32.GetTickCount64() / 1000
        elif psutil:
            seconds = time.time() - psutil.boot_time()
        else:
            return
        core.reply(f"The computer has been on for {format_duration(seconds)}.")

    S("uptime", "System Info", "System uptime", ["system uptime", "how long has my computer been on"], uptime)

    def local_ip() -> str:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(("8.8.8.8", 80))
            return sock.getsockname()[0]
        except OSError:
            return "unavailable"
        finally:
            sock.close()

    S("ip", "Network", "Local IP address", ["what is my ip", "ip address", "show ip address", "my ip address"],
      lambda: core.reply(f"Your local IP address is {local_ip()}."))
    S("hostname", "System Info", "Computer name", ["computer name", "host name", "what is my computer called"],
      lambda: core.reply(f"This computer is called {platform.node()}."))
    S("username", "System Info", "Current user", ["who am i", "user name", "current user"],
      lambda: core.reply(f"You are signed in as {os.environ.get('USERNAME') or os.environ.get('USER', 'unknown')}."))
    S("os_info", "System Info", "Operating system",
      ["system information", "show system information", "computer information", "show pc information",
       "system details", "os version"],
      lambda: core.reply(f"{platform.system()} {platform.release()}, Python {sys.version.split()[0]}, "
                         f"{platform.machine()}."))

    def internet() -> None:
        try:
            socket.create_connection(("1.1.1.1", 53), timeout=3).close()
            core.reply("Internet is connected.")
        except OSError:
            core.reply("No internet connection.")

    S("internet", "Network", "Check internet connection",
      ["check internet", "am i online", "internet status", "is the internet working"],
      lambda: threading.Thread(target=internet, daemon=True).start())

    def wifi_name() -> None:
        if not IS_WIN:
            return
        out = subprocess.run(["netsh", "wlan", "show", "interfaces"], capture_output=True,
                             text=True, creationflags=NO_WINDOW).stdout
        match = re.search(r"^\s*SSID\s*:\s*(.+)$", out, re.M)
        core.reply(f"Connected to {match.group(1).strip()}." if match else "Not connected to Wi-Fi.")

    S("wifi_name", "Network", "Current Wi-Fi network", ["wifi name", "which wifi am i on", "wifi status"], wifi_name)

    def ping(arg: str) -> None:
        host = arg.strip().replace(" dot ", ".").replace(" ", "") or "google.com"
        if not re.fullmatch(r"[\w.\-]+", host):
            log.warning("Invalid host.")
            return

        def run() -> None:
            flag = "-n" if IS_WIN else "-c"
            try:
                out = subprocess.run(["ping", flag, "2", host], capture_output=True, text=True,
                                     timeout=15, creationflags=NO_WINDOW).stdout.strip().splitlines()
                log.info("Ping %s: %s", host, out[-1] if out else "no reply")
            except Exception as exc:
                log.warning("Ping failed: %s", exc)

        threading.Thread(target=run, daemon=True).start()

    P("ping", "Network", "Ping a host: 'ping google.com'", ("ping",), ping)

    def top_processes() -> None:
        procs = []
        for proc in psutil.process_iter(["name", "memory_info"]):
            try:
                procs.append((proc.info["memory_info"].rss, proc.info["name"]))
            except Exception:
                continue
        top = sorted(procs, reverse=True)[:5]
        log.info("Top memory: " + ", ".join(f"{n} ({m / 1e6:.0f} MB)" for m, n in top))

    S("top_processes", "System Info", "Top 5 memory-hungry processes",
      ["top processes", "what is using my memory", "show heavy processes"], need_psutil(top_processes))

    def summary() -> None:
        parts = [datetime.now().strftime("%H:%M")]
        if psutil:
            parts.append(f"CPU {psutil.cpu_percent(interval=0.3):.0f}%")
            parts.append(f"RAM {psutil.virtual_memory().percent:.0f}%")
            info = psutil.sensors_battery()
            if info:
                parts.append(f"Battery {info.percent:.0f}%")
        parts.append(f"IP {local_ip()}")
        core.reply("System summary: " + ", ".join(parts))

    S("system_summary", "System Info", "Time, CPU, RAM, battery and IP at a glance",
      ["system summary", "status report", "how is my computer"], summary)

    # ---------------- productivity ----------------
    def calculate(arg: str) -> None:
        try:
            result = safe_eval(spoken_math_to_expression(arg))
            core.reply(f"{arg.strip()} equals {format_number(result)}.")
        except ZeroDivisionError:
            core.reply("Cannot divide by zero.")
        except Exception as exc:
            log.info("Could not calculate '%s' (%s).", arg, exc)

    P("calculate", "Utilities", "Calculator: 'calculate 12 times 8 plus 3'",
      ("calculate", "compute", "calc", "what is", "how much is"), calculate)

    def convert(arg: str) -> None:
        result = convert_units(arg)
        if result:
            core.reply(result)
        else:
            core.search_web("https://www.google.com/search?q=convert+{q}", arg, "Convert")

    P("convert", "Utilities", "Unit converter: 'convert 10 km to miles'", ("convert",), convert)

    def percent_of(arg: str) -> None:
        match = re.match(r"^(\d+(?:\.\d+)?)\s+(?:percent\s+)?of\s+(\d+(?:\.\d+)?)$", normalize(arg))
        if match:
            core.reply(f"{match.group(1)} percent of {match.group(2)} is "
                       f"{format_number(float(match.group(1)) * float(match.group(2)) / 100)}.")
        else:
            log.info("Say: percent 15 of 200")

    P("percent", "Utilities", "Percentage: 'percent 15 of 200'", ("percent",), percent_of)

    def set_timer(arg: str) -> None:
        seconds = parse_duration(arg)
        if not seconds:
            log.info("Say for example: set timer for 10 minutes")
            return
        core.add_timer(seconds, f"Timer {format_duration(seconds)}")

    P("set_timer", "Productivity", "Start a timer: 'set timer for 5 minutes'",
      ("set timer for", "set a timer for", "start timer for", "timer for", "timer"), set_timer)

    def remind(arg: str) -> None:
        match = re.match(r"^(?:in\s+)?(.+?)\s+(?:to|that|about)\s+(.+)$", arg.strip(), re.I)
        seconds = parse_duration(match.group(1)) if match else None
        if not match or not seconds:
            log.info("Say: remind me in 10 minutes to call mom")
            return
        core.add_timer(seconds, "Reminder: " + match.group(2))

    P("remind", "Productivity", "Reminder: 'remind me in 10 minutes to stretch'",
      ("remind me in", "remind me", "set reminder"), remind)

    def list_timers() -> None:
        lines = core.timer_lines()
        log.info("Active timers:\n  " + "\n  ".join(lines) if lines else "No active timers.")

    S("list_timers", "Productivity", "List timers and reminders",
      ["list timers", "show timers", "how much time is left", "list reminders"], list_timers)
    S("cancel_timers", "Productivity", "Cancel all timers", ["cancel timers", "cancel all timers", "clear timers"],
      core.cancel_timers)

    def stopwatch(action: str) -> None:
        now = time.time()
        if action == "start":
            core.stopwatch_start, core.stopwatch_laps = now, []
            core.reply("Stopwatch started.")
        elif core.stopwatch_start is None:
            log.info("The stopwatch is not running.")
        elif action == "check":
            core.reply(f"Stopwatch: {format_duration(now - core.stopwatch_start)}.")
        elif action == "lap":
            core.stopwatch_laps.append(now - core.stopwatch_start)
            core.reply(f"Lap {len(core.stopwatch_laps)}: {format_duration(core.stopwatch_laps[-1])}.")
        elif action == "stop":
            core.reply(f"Stopped at {format_duration(now - core.stopwatch_start)}.")
            core.stopwatch_start = None

    S("stopwatch_start", "Productivity", "Start the stopwatch", ["start stopwatch", "begin stopwatch"],
      lambda: stopwatch("start"))
    S("stopwatch_check", "Productivity", "Read the stopwatch", ["check stopwatch", "stopwatch time"],
      lambda: stopwatch("check"))
    S("stopwatch_lap", "Productivity", "Record a lap", ["stopwatch lap", "lap time"], lambda: stopwatch("lap"))
    S("stopwatch_stop", "Productivity", "Stop the stopwatch", ["stop stopwatch", "end stopwatch"],
      lambda: stopwatch("stop"))

    def read_notes() -> None:
        if not NOTES_FILE.exists():
            log.info("No notes yet.")
            return
        lines = NOTES_FILE.read_text(encoding="utf-8").strip().splitlines()[-5:]
        log.info("Last notes:\n  " + "\n  ".join(lines))
        core.speak(" ".join(re.sub(r"^\[[^\]]*\]\s*", "", l) for l in lines))

    P("take_note", "Productivity", "Save a note: 'take note buy milk'",
      ("take note", "add note", "write note", "note that", "make a note"),
      lambda a: core.add_note(a) if a.strip() else log.info("What should the note say?"))
    S("read_notes", "Productivity", "Read the last notes", ["read notes", "show notes", "read my notes"], read_notes)
    S("open_notes", "Productivity", "Open notes.txt", ["open notes file", "open my notes"],
      lambda: core.open_path(NOTES_FILE) if NOTES_FILE.exists() else log.info("No notes yet."))

    def clear_notes() -> None:
        NOTES_FILE.write_text("", encoding="utf-8")
        core.emit("tasks")
        log.info("Notes cleared.")

    S("clear_notes", "Productivity", "Erase all notes (asks first)", ["clear notes", "delete all notes"],
      clear_notes, dangerous=True)

    def add_task(arg: str) -> None:
        if not arg.strip():
            log.info("What is the task?")
            return
        tasks = core.load_tasks()
        tasks.append({"text": arg.strip(), "done": False,
                      "created": datetime.now().strftime("%Y-%m-%d %H:%M")})
        core.save_tasks(tasks)
        core.reply(f"Task added: {arg.strip()}")

    def list_tasks() -> None:
        tasks = core.load_tasks()
        if not tasks:
            core.reply("Your task list is empty.")
            return
        log.info("Tasks:\n  " + "\n  ".join(
            f"{i}. [{'x' if t['done'] else ' '}] {t['text']}" for i, t in enumerate(tasks, 1)))
        open_tasks = [t["text"] for t in tasks if not t["done"]]
        core.speak(f"You have {len(open_tasks)} open tasks." if open_tasks else "All tasks are done.")

    def complete_task(arg: str, remove: bool = False) -> None:
        tasks = core.load_tasks()
        index = words_to_int(arg)
        if not index or not 1 <= index <= len(tasks):
            log.info("Say a valid task number.")
            return
        if remove:
            removed = tasks.pop(index - 1)
            core.reply(f"Removed task {index}: {removed['text']}")
        else:
            tasks[index - 1]["done"] = True
            core.reply(f"Completed task {index}.")
        core.save_tasks(tasks)

    P("add_task", "Productivity", "Add a to-do: 'add task call the bank'",
      ("add task", "new task", "add todo", "add to my list"), add_task)
    S("list_tasks", "Productivity", "List to-dos", ["list tasks", "show tasks", "what are my tasks", "show my todo list"],
      list_tasks)
    P("complete_task", "Productivity", "Complete a to-do: 'complete task 2'",
      ("complete task", "finish task", "done task", "mark task"), complete_task)
    P("remove_task", "Productivity", "Remove a to-do: 'remove task 2'", ("remove task", "delete task"),
      lambda a: complete_task(a, True))

    def clear_tasks() -> None:
        core.save_tasks([])
        log.info("All tasks cleared.")

    S("clear_tasks", "Productivity", "Erase all tasks (asks first)", ["clear tasks", "delete all tasks"],
      clear_tasks, dangerous=True)

    # clipboard
    def clip_transform(fn: Callable[[str], str], label: str) -> None:
        text = pyperclip.paste()
        if not text:
            log.info("The clipboard is empty.")
            return
        pyperclip.copy(fn(text))
        log.info("Clipboard %s.", label)

    S("clip_read", "Clipboard", "Read the clipboard aloud", ["read clipboard", "what is in my clipboard"],
      lambda: core.reply((pyperclip.paste() or "The clipboard is empty.")[:400]))
    S("clip_clear", "Clipboard", "Clear the clipboard", ["clear clipboard", "empty clipboard"],
      lambda: (pyperclip.copy(""), log.info("Clipboard cleared.")))
    S("clip_upper", "Clipboard", "UPPERCASE the clipboard", ["uppercase clipboard", "make clipboard uppercase"],
      lambda: clip_transform(str.upper, "uppercased"))
    S("clip_lower", "Clipboard", "lowercase the clipboard", ["lowercase clipboard", "make clipboard lowercase"],
      lambda: clip_transform(str.lower, "lowercased"))
    S("clip_title", "Clipboard", "Title Case the clipboard", ["title case clipboard", "capitalize clipboard"],
      lambda: clip_transform(str.title, "title-cased"))
    S("clip_trim", "Clipboard", "Trim whitespace from the clipboard", ["trim clipboard", "clean clipboard"],
      lambda: clip_transform(lambda t: " ".join(t.split()), "trimmed"))
    S("clip_count", "Clipboard", "Count words in the clipboard", ["count clipboard words", "word count"],
      lambda: core.reply(f"The clipboard has {len(pyperclip.paste().split())} words and "
                         f"{len(pyperclip.paste())} characters."))
    S("clip_sort", "Clipboard", "Sort clipboard lines",
      ["sort clipboard lines", "sort clipboard"],
      lambda: clip_transform(lambda t: "\n".join(sorted(t.splitlines())), "sorted"))

    # ---------------- text helpers ----------------
    P("type_text", "Typing", "Type text: 'type hello world'", ("type", "write", "enter text"),
      lambda a: core.type_text(a) if a.strip() else log.info("What should I type?"))
    P("say", "Typing", "Speak text aloud: 'say good morning'", ("say", "speak", "repeat after me"),
      lambda a: core.reply(a) if a.strip() else None)
    P("spell", "Typing", "Spell a word: 'spell banana'", ("spell",),
      lambda a: core.reply(" ".join(a.upper()) if a.strip() else "Spell what?"))
    S("type_date", "Typing", "Type today's date", ["type date", "type today's date", "insert date"],
      lambda: core.type_text(datetime.now().strftime("%Y-%m-%d")))
    S("type_time", "Typing", "Type the current time", ["type time", "insert time"],
      lambda: core.type_text(datetime.now().strftime("%H:%M")))
    S("type_datetime", "Typing", "Type date and time", ["type date and time", "insert timestamp"],
      lambda: core.type_text(datetime.now().strftime("%Y-%m-%d %H:%M")))
    S("type_email_sig", "Typing", "Type a polite sign-off", ["type sign off", "type best regards"],
      lambda: core.type_text("Best regards,\n"))

    # ---------------- fun ----------------
    S("coin_flip", "Fun", "Flip a coin", ["flip a coin", "coin flip", "heads or tails"],
      lambda: core.reply(random.choice(["Heads.", "Tails."])))

    def roll(arg: str) -> None:
        sides = words_to_int(re.sub(r"[^\w ]", "", arg).replace("sided", "").replace("d", "").strip()) if arg.strip() else 6
        sides = sides if sides and sides >= 2 else 6
        core.reply(f"You rolled a {random.randint(1, sides)} on a {sides} sided die.")

    P("roll_dice", "Fun", "Roll dice: 'roll dice' or 'roll a 20 sided die'", ("roll a", "roll"), roll,
      phrases=["roll dice", "roll the dice", "roll a die"])

    def random_number(arg: str) -> None:
        match = re.match(r"^(?:between\s+)?(.+?)\s+and\s+(.+)$", arg.strip())
        low, high = (words_to_int(match.group(1)), words_to_int(match.group(2))) if match else (1, 100)
        if low is None or high is None or low > high:
            log.info("Say: random number between 1 and 50")
            return
        core.reply(f"Your number is {random.randint(low, high)}.")

    P("random_number", "Fun", "Random number: 'random number between 1 and 10'",
      ("random number", "pick a number"), random_number, phrases=["random number"])
    P("choose", "Fun", "Choose for me: 'choose pizza or burger'", ("choose between", "choose", "pick"),
      lambda a: core.reply("I pick " + random.choice([o.strip() for o in re.split(r"\s+or\s+|,", a) if o.strip()] or ["nothing"])))
    S("joke", "Fun", "Tell a joke", ["tell me a joke", "joke", "make me laugh"],
      lambda: core.reply(random.choice(JOKES)))
    S("fact", "Fun", "Tell a fun fact", ["tell me a fact", "fun fact", "random fact"],
      lambda: core.reply(random.choice(FACTS)))
    S("quote", "Fun", "Tell a quote", ["motivate me", "tell me a quote", "inspire me"],
      lambda: core.reply(random.choice(QUOTES)))
    P("eight_ball", "Fun", "Magic 8-ball: 'magic eight ball will it work'", ("magic eight ball", "ask the ball"),
      lambda a: core.reply(random.choice(EIGHT_BALL)), phrases=["magic eight ball"])

    def smalltalk(name: str, phrases: list[str], answers: list[str]) -> None:
        S("talk_" + name, "Conversation", f"Small talk: {name}", phrases,
          lambda a=answers: core.reply(random.choice(a)))

    smalltalk("hello", ["hello", "hi", "hey", "hello brickvono"], ["Hello! How can I help?", "Hi there!"])
    smalltalk("morning", ["good morning"], ["Good morning! Ready when you are."])
    smalltalk("afternoon", ["good afternoon"], ["Good afternoon!"])
    smalltalk("evening", ["good evening"], ["Good evening!"])
    smalltalk("night", ["good night"], ["Good night! Sleep well."])
    smalltalk("thanks", ["thank you", "thanks"], ["You're welcome!", "Anytime."])
    smalltalk("name", ["what is your name", "who are you"],
              [f"I am BrickVono, version {VERSION}, your offline voice assistant."])
    smalltalk("how", ["how are you"], ["All systems running smoothly."])
    smalltalk("age", ["how old are you"], ["I was compiled recently, but I learn fast."])
    smalltalk("love", ["i love you"], ["That's kind. I'm just code, but I appreciate it."])

    # ---------------- dictation ----------------
    S("dictation", "Dictation", "Type what you say (say 'new line', 'period', ...)",
      ["start dictation", "start typing mode", "listen and type", "dictation mode", "type what i say"],
      lambda: core.set_mode("dictation"))
    S("command_mode", "Dictation", "Return to command mode",
      ["command mode", "stop dictation", "stop typing mode", "switch to commands"],
      lambda: core.set_mode("command"))
    S("dictation_help", "Dictation", "List spoken punctuation", ["dictation help", "punctuation commands"],
      lambda: log.info("Dictation words: " + ", ".join(sorted(DICTATION_SYMBOLS)) +
                       " | scratch that | delete last word | stop dictation"))

    # ---------------- assistant control ----------------
    S("start_listening", "Assistant", "Start the microphone",
      ["start listening", "resume listening", "listen again", "activate microphone"], core.start_listening)
    S("stop_listening", "Assistant", "Pause the microphone",
      ["stop listening", "pause listening", "deactivate microphone"], core.stop_listening)
    S("help", "Assistant", "Open the help window",
      ["help", "show help", "show help menu", "what can you do"], lambda: core.emit("help"))
    S("show_commands", "Assistant", "Open the command browser",
      ["show commands", "list commands", "show all commands"], lambda: core.emit("tab", "Commands"))
    S("count_commands", "Assistant", "How many commands exist",
      ["how many commands", "count commands"],
      lambda: core.reply(f"I know {len(core.registry.commands)} commands and "
                         f"{core.registry.phrase_count()} phrases."))
    S("exit", "Assistant", "Quit BrickVono",
      ["exit program", "close brickvono", "quit assistant", "stop brickvono", "exit assistant", "quit brickvono"],
      lambda: core.emit("quit"))
    S("hide_assistant", "Assistant", "Minimize BrickVono", ["hide assistant", "hide brickvono"],
      lambda: core.emit("window", "hide"))
    S("show_assistant", "Assistant", "Bring BrickVono to the front", ["show assistant", "show brickvono"],
      lambda: core.emit("window", "show"))
    S("confirm", "Assistant", "Confirm a pending action", ["confirm", "yes confirm", "confirm close all apps"],
      lambda: core.resolve_pending(True))
    S("cancel", "Assistant", "Cancel a pending action", ["cancel", "cancel action", "cancel command", "no cancel"],
      lambda: core.resolve_pending(False))

    def repeat_last() -> None:
        if not core.last_command:
            log.info("Nothing to repeat yet.")
            return
        cmd, arg = core.last_command
        log.info("Repeating: %s", cmd.name)
        core.run_command(cmd, arg)

    S("repeat_last", "Assistant", "Run the previous command again",
      ["repeat last command", "do that again", "repeat that", "again"], repeat_last)

    def show_history() -> None:
        items = list(core.history)[-10:]
        log.info("Recent commands:\n  " + "\n  ".join(items) if items else "No history yet.")

    S("history", "Assistant", "Show recent commands", ["show history of commands", "command history", "what did i say"],
      show_history)

    def statistics() -> None:
        s = core.stats
        log.info("Session: %s | commands %d | voice %d | typed %d | errors %d",
                 format_duration(time.time() - s["started"]), s["commands"], s["voice"],
                 s["typed"], s["errors"])

    S("statistics", "Assistant", "Session statistics", ["show statistics", "session stats", "how many commands today"],
      statistics)
    S("clear_log", "Assistant", "Clear the activity log", ["clear log", "clear activity log"],
      lambda: core.emit("clear_log"))

    def toggle(setting: str, value: bool, message: str) -> None:
        core.apply_settings(**{setting: value})
        core.reply(message)

    S("voice_off", "Assistant", "Mute spoken replies", ["mute assistant", "mute assistant voice", "stop talking"],
      lambda: toggle("tts_enabled", False, "Voice replies muted."))
    S("voice_on", "Assistant", "Enable spoken replies", ["unmute assistant", "unmute assistant voice", "start talking"],
      lambda: toggle("tts_enabled", True, "Voice replies enabled."))
    S("wake_on", "Assistant", "Require the wake word", ["enable wake word", "turn on wake word"],
      lambda: toggle("wake_word_enabled", True, f"Wake word enabled. Say {core.settings.wake_word} first."))
    S("wake_off", "Assistant", "Disable the wake word", ["disable wake word", "turn off wake word"],
      lambda: toggle("wake_word_enabled", False, "Wake word disabled."))
    S("fuzzy_on", "Assistant", "Enable fuzzy matching", ["enable fuzzy matching", "turn on smart matching"],
      lambda: toggle("fuzzy_matching", True, "Smart matching enabled."))
    S("fuzzy_off", "Assistant", "Disable fuzzy matching", ["disable fuzzy matching", "turn off smart matching"],
      lambda: toggle("fuzzy_matching", False, "Smart matching disabled."))
    S("theme_dark", "Assistant", "Dark theme", ["dark theme", "enable dark mode", "switch to dark theme"],
      lambda: core.apply_settings(theme="dark"))
    S("theme_light", "Assistant", "Light theme", ["light theme", "enable light mode", "switch to light theme"],
      lambda: core.apply_settings(theme="light"))
    S("on_top_on", "Assistant", "Keep BrickVono above other windows", ["keep on top", "always on top"],
      lambda: toggle("always_on_top", True, "BrickVono stays on top."))
    S("on_top_off", "Assistant", "Stop keeping BrickVono on top", ["stop keeping on top", "disable always on top"],
      lambda: toggle("always_on_top", False, "Always on top disabled."))
    S("reload_custom", "Assistant", "Reload custom_commands.json", ["reload custom commands", "refresh custom commands"],
      lambda: (core.reload_custom(), log.info("Loaded %d custom command(s).", len(core.custom))))
    S("list_custom", "Assistant", "List custom commands", ["show custom commands", "list custom commands", "view custom commands"],
      lambda: log.info("Custom commands:\n  " + "\n  ".join(f"{p} -> {i['action']}" for p, i in core.custom.items())
                       if core.custom else "No custom commands."))
    S("add_custom", "Assistant", "Open the custom command editor",
      ["add custom command", "create custom command", "make custom command"], lambda: core.emit("add_custom"))
    S("open_settings_tab", "Assistant", "Open BrickVono settings", ["open assistant settings", "open brickvono settings"],
      lambda: core.emit("tab", "Settings"))
    S("open_log_tab", "Assistant", "Open the activity log", ["show activity log", "show log"],
      lambda: core.emit("tab", "Activity Log"))


# ============================================================
# USER INTERFACE
# ============================================================

CUSTOM_HINTS = {
    "open_url": "Full URL, e.g. https://github.com",
    "type_text": "Text to paste at the cursor",
    "google": "Search query",
    "youtube": "Search query",
    "open_app": r"Path to .exe / .lnk, e.g. C:\Program Files\App\app.exe",
    "open_file": "Path to any file",
    "open_folder": "Path to a folder",
    "speak": "Text to say aloud",
    "press": "Key or combo, e.g. control shift s",
    "hotkey": "Combo with +, e.g. ctrl+shift+s",
    "screenshot": "(no value needed)",
    "ocr": "(no value needed)",
    "macro": "Steps separated by commas or 'then', e.g. open chrome, then wait 2, then open github",
    "run_command": "Another command phrase, e.g. take screenshot",
    "notify": "Message to show",
}


class CustomDialog(tk.Toplevel):
    def __init__(self, parent: tk.Misc, theme: dict, item: Optional[dict] = None) -> None:
        super().__init__(parent)
        self.title("Custom command")
        self.configure(bg=theme["bg"])
        self.resizable(False, False)
        self.result: Optional[dict] = None
        item = item or {}

        self.phrase = tk.StringVar(value=item.get("command", ""))
        self.action = tk.StringVar(value=item.get("action", "open_url"))
        value = item.get("value", "")
        self.value = tk.StringVar(value=value if isinstance(value, str) else ", then ".join(value))
        self.hint = tk.StringVar()

        frame = ttk.Frame(self, padding=18)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="Voice phrase").grid(row=0, column=0, sticky="w")
        ttk.Entry(frame, textvariable=self.phrase, width=52).grid(row=1, column=0, pady=(2, 10))
        ttk.Label(frame, text="Action").grid(row=2, column=0, sticky="w")
        combo = ttk.Combobox(frame, textvariable=self.action, values=CUSTOM_ACTIONS,
                             state="readonly", width=49)
        combo.grid(row=3, column=0, pady=(2, 10))
        combo.bind("<<ComboboxSelected>>", lambda _e: self.update_hint())
        ttk.Label(frame, text="Value").grid(row=4, column=0, sticky="w")
        ttk.Entry(frame, textvariable=self.value, width=52).grid(row=5, column=0, pady=(2, 4))
        ttk.Label(frame, textvariable=self.hint, style="Muted.TLabel", wraplength=380).grid(
            row=6, column=0, sticky="w", pady=(0, 12))
        buttons = ttk.Frame(frame)
        buttons.grid(row=7, column=0, sticky="e")
        ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side="right", padx=4)
        ttk.Button(buttons, text="Save", style="Accent.TButton", command=self.save).pack(side="right")
        self.update_hint()
        self.transient(parent)
        self.grab_set()
        self.wait_window()

    def update_hint(self) -> None:
        self.hint.set(CUSTOM_HINTS.get(self.action.get(), ""))

    def save(self) -> None:
        phrase = self.phrase.get().strip()
        if not phrase:
            messagebox.showwarning("Custom command", "Enter a voice phrase.", parent=self)
            return
        self.result = {"command": phrase, "action": self.action.get(), "value": self.value.get()}
        self.destroy()


class App:
    TABS = ["Dashboard", "Activity Log", "Commands", "Custom", "Productivity", "Settings"]

    def __init__(self, root: tk.Tk, core: Assistant) -> None:
        self.root = root
        self.core = core
        self.log_buffer: deque[tuple[str, str]] = deque(maxlen=1500)
        self.cmd_history: list[str] = []
        self.cmd_history_index = 0
        self.status = tk.StringVar(value="STARTING")
        self.heard = tk.StringVar(value="Waiting for speech...")
        self.partial = tk.StringVar(value="")
        self.mode_text = tk.StringVar(value="COMMAND MODE")
        self.mic_on = False
        self.confirm_text = tk.StringVar(value="")
        self.autoscroll = tk.BooleanVar(value=True)

        root.title(f"{APP_NAME} v{VERSION}")
        root.geometry("1180x800")
        root.minsize(980, 640)
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.attributes("-topmost", core.settings.always_on_top)
        self.build()
        self.poll()
        self.tick()

    # ---------- theme ----------
    @property
    def t(self) -> dict:
        return THEMES.get(self.core.settings.theme, THEMES["dark"])

    def apply_style(self) -> None:
        t = self.t
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(".", background=t["bg"], foreground=t["fg"], fieldbackground=t["entry"],
                        font=("Segoe UI", 10), bordercolor=t["panel2"], lightcolor=t["panel2"],
                        darkcolor=t["panel2"], troughcolor=t["panel2"])
        style.configure("TFrame", background=t["bg"])
        style.configure("Card.TFrame", background=t["panel"])
        style.configure("TLabel", background=t["bg"], foreground=t["fg"])
        style.configure("Card.TLabel", background=t["panel"], foreground=t["fg"])
        style.configure("Muted.TLabel", background=t["bg"], foreground=t["muted"], font=("Segoe UI", 9))
        style.configure("CardMuted.TLabel", background=t["panel"], foreground=t["muted"], font=("Segoe UI", 9, "bold"))
        style.configure("Title.TLabel", font=("Segoe UI", 24, "bold"), foreground=t["accent"])
        style.configure("Big.TLabel", background=t["panel"], font=("Segoe UI", 22, "bold"), foreground=t["good"])
        style.configure("Heard.TLabel", font=("Segoe UI", 13))
        style.configure("Banner.TLabel", background=t["warn"], foreground="#101010", font=("Segoe UI", 10, "bold"))
        style.configure("Banner.TFrame", background=t["warn"])
        style.configure("TButton", background=t["panel2"], foreground=t["fg"], padding=(12, 8), borderwidth=0)
        style.map("TButton", background=[("active", t["accent2"])], foreground=[("active", "#ffffff")])
        style.configure("Accent.TButton", background=t["accent"], foreground="#ffffff")
        style.map("Accent.TButton", background=[("active", t["accent2"])])
        style.configure("Good.TButton", background=t["good"], foreground="#06150e")
        style.map("Good.TButton", background=[("active", t["good"])])
        style.configure("Bad.TButton", background=t["bad"], foreground="#ffffff")
        style.map("Bad.TButton", background=[("active", t["bad"])])
        style.configure("TNotebook", background=t["bg"], borderwidth=0, tabmargins=(0, 4, 0, 0))
        style.configure("TNotebook.Tab", background=t["panel"], foreground=t["muted"], padding=(18, 9))
        style.map("TNotebook.Tab", background=[("selected", t["accent"])], foreground=[("selected", "#ffffff")])
        style.configure("Treeview", background=t["panel"], fieldbackground=t["panel"],
                        foreground=t["fg"], rowheight=26, borderwidth=0)
        style.configure("Treeview.Heading", background=t["panel2"], foreground=t["fg"], font=("Segoe UI", 9, "bold"))
        style.map("Treeview", background=[("selected", t["accent"])], foreground=[("selected", "#ffffff")])
        style.configure("TEntry", fieldbackground=t["entry"], foreground=t["fg"], insertcolor=t["fg"], padding=6)
        style.configure("TCombobox", fieldbackground=t["entry"], foreground=t["fg"], padding=4)
        style.configure("TCheckbutton", background=t["bg"], foreground=t["fg"])
        style.configure("Horizontal.TProgressbar", background=t["accent"], troughcolor=t["panel2"], thickness=10)
        self.root.configure(bg=t["bg"])

    # ---------- construction ----------
    def build(self) -> None:
        for child in self.root.winfo_children():
            child.destroy()
        self.apply_style()
        t = self.t

        header = ttk.Frame(self.root)
        header.pack(fill="x", padx=22, pady=(16, 6))
        ttk.Label(header, text="BRICKVONO", style="Title.TLabel").pack(side="left")
        ttk.Label(header, text=f"VOICE CONTROL  v{VERSION}", style="Muted.TLabel").pack(
            side="left", padx=14, pady=(14, 0))
        self.clock = ttk.Label(header, text="", style="Muted.TLabel")
        self.clock.pack(side="right", pady=(14, 0))
        self.count_label = ttk.Label(
            header, text=f"{len(self.core.registry.commands)} commands", style="Muted.TLabel")
        self.count_label.pack(side="right", padx=18, pady=(14, 0))
        self.led = tk.Canvas(header, width=18, height=18, bg=t["bg"], highlightthickness=0)
        self.led.pack(side="right", pady=(14, 0))
        self.led_dot = self.led.create_oval(3, 3, 15, 15, fill=t["muted"], outline="")

        self.banner = ttk.Frame(self.root, style="Banner.TFrame")
        ttk.Label(self.banner, textvariable=self.confirm_text, style="Banner.TLabel").pack(
            side="left", padx=14, pady=8)
        ttk.Button(self.banner, text="Cancel", style="Bad.TButton",
                   command=lambda: self.core.resolve_pending(False)).pack(side="right", padx=6, pady=4)
        ttk.Button(self.banner, text="Confirm", style="Good.TButton",
                   command=lambda: self.core.resolve_pending(True)).pack(side="right", pady=4)

        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill="both", expand=True, padx=22, pady=(4, 6))
        self.tab_frames: dict[str, ttk.Frame] = {}
        for name in self.TABS:
            frame = ttk.Frame(self.notebook, padding=14)
            self.tab_frames[name] = frame
            self.notebook.add(frame, text=name)

        self.build_dashboard(self.tab_frames["Dashboard"])
        self.build_log(self.tab_frames["Activity Log"])
        self.build_commands(self.tab_frames["Commands"])
        self.build_custom(self.tab_frames["Custom"])
        self.build_productivity(self.tab_frames["Productivity"])
        self.build_settings(self.tab_frames["Settings"])

        ttk.Label(self.root, text="OFFLINE SPEECH RECOGNITION  |  VOSK  |  BRICKVONO",
                  style="Muted.TLabel").pack(pady=(0, 8))
        self.refresh_status_colors()
        self.set_banner(self.core.pending[1] if self.core.pending else None)
        for text, level in self.log_buffer:
            self.write_log(text, level)

    def card(self, parent: tk.Misc) -> ttk.Frame:
        return ttk.Frame(parent, style="Card.TFrame", padding=14)

    def build_dashboard(self, tab: ttk.Frame) -> None:
        tab.columnconfigure(0, weight=3)
        tab.columnconfigure(1, weight=2)

        mic = self.card(tab)
        mic.grid(row=0, column=0, sticky="nsew", padx=(0, 8), pady=(0, 8))
        ttk.Label(mic, text="MICROPHONE", style="CardMuted.TLabel").pack(anchor="w")
        self.status_label = ttk.Label(mic, textvariable=self.status, style="Big.TLabel")
        self.status_label.pack(anchor="w", pady=(4, 2))
        ttk.Label(mic, textvariable=self.mode_text, style="CardMuted.TLabel").pack(anchor="w")
        row = ttk.Frame(mic, style="Card.TFrame")
        row.pack(anchor="w", pady=(10, 0))
        self.mic_button = ttk.Button(row, text="START LISTENING", style="Good.TButton",
                                     command=self.core.toggle_listening)
        self.mic_button.pack(side="left")
        ttk.Button(row, text="Dictation", command=lambda: self.core.set_mode(
            "command" if self.core.mode == "dictation" else "dictation")).pack(side="left", padx=6)
        ttk.Button(row, text="Help", command=self.show_help).pack(side="left")

        system = self.card(tab)
        system.grid(row=0, column=1, sticky="nsew", pady=(0, 8))
        ttk.Label(system, text="SYSTEM", style="CardMuted.TLabel").pack(anchor="w")
        self.cpu_bar = ttk.Progressbar(system, maximum=100)
        self.ram_bar = ttk.Progressbar(system, maximum=100)
        self.cpu_text = tk.StringVar(value="CPU  -")
        self.ram_text = tk.StringVar(value="RAM  -")
        self.bat_text = tk.StringVar(value="")
        ttk.Label(system, textvariable=self.cpu_text, style="Card.TLabel").pack(anchor="w", pady=(8, 2))
        self.cpu_bar.pack(fill="x")
        ttk.Label(system, textvariable=self.ram_text, style="Card.TLabel").pack(anchor="w", pady=(8, 2))
        self.ram_bar.pack(fill="x")
        ttk.Label(system, textvariable=self.bat_text, style="CardMuted.TLabel").pack(anchor="w", pady=(8, 0))

        heard = self.card(tab)
        heard.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        ttk.Label(heard, text="LAST RECOGNIZED SPEECH", style="CardMuted.TLabel").pack(anchor="w")
        ttk.Label(heard, textvariable=self.heard, style="Card.TLabel",
                  font=("Segoe UI", 13)).pack(anchor="w", pady=(4, 0))
        ttk.Label(heard, textvariable=self.partial, style="CardMuted.TLabel").pack(anchor="w")

        entry_row = self.card(tab)
        entry_row.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        ttk.Label(entry_row, text="TYPE A COMMAND  (Up/Down = history)", style="CardMuted.TLabel").pack(anchor="w")
        line = ttk.Frame(entry_row, style="Card.TFrame")
        line.pack(fill="x", pady=(6, 0))
        self.entry = ttk.Entry(line, font=("Segoe UI", 12))
        self.entry.pack(side="left", fill="x", expand=True)
        self.entry.bind("<Return>", lambda _e: self.run_typed())
        self.entry.bind("<Up>", lambda _e: self.history_step(-1))
        self.entry.bind("<Down>", lambda _e: self.history_step(1))
        ttk.Button(line, text="EXECUTE", style="Accent.TButton", command=self.run_typed).pack(side="left", padx=(8, 0))

        quick = self.card(tab)
        quick.grid(row=3, column=0, sticky="nsew", padx=(0, 8))
        ttk.Label(quick, text="QUICK ACTIONS", style="CardMuted.TLabel").pack(anchor="w", pady=(0, 6))
        grid = ttk.Frame(quick, style="Card.TFrame")
        grid.pack(fill="both", expand=True)
        actions = [("Screenshot", "take screenshot"), ("Read screen", "analyze screen"),
                   ("Show desktop", "show desktop"), ("Mute", "mute volume"),
                   ("What time", "what time is it"), ("System summary", "system summary"),
                   ("Timers", "list timers"), ("Tasks", "list tasks"),
                   ("Statistics", "show statistics"), ("Check internet", "check internet"),
                   ("Joke", "tell me a joke"), ("Repeat last", "repeat last command")]
        for index, (label, phrase) in enumerate(actions):
            ttk.Button(grid, text=label, command=lambda p=phrase: self.core.submit(p)).grid(
                row=index // 4, column=index % 4, padx=3, pady=3, sticky="ew")
        for column in range(4):
            grid.columnconfigure(column, weight=1)

        timers = self.card(tab)
        timers.grid(row=3, column=1, sticky="nsew")
        ttk.Label(timers, text="ACTIVE TIMERS", style="CardMuted.TLabel").pack(anchor="w", pady=(0, 6))
        self.timer_list = tk.Listbox(timers, height=6, bg=self.t["panel"], fg=self.t["fg"],
                                     highlightthickness=0, relief="flat", font=("Consolas", 10),
                                     selectbackground=self.t["accent"])
        self.timer_list.pack(fill="both", expand=True)
        tab.rowconfigure(3, weight=1)

    def build_log(self, tab: ttk.Frame) -> None:
        bar = ttk.Frame(tab)
        bar.pack(fill="x", pady=(0, 8))
        ttk.Button(bar, text="Clear", command=self.clear_log).pack(side="left")
        ttk.Button(bar, text="Export...", command=self.export_log).pack(side="left", padx=6)
        ttk.Button(bar, text="Open log folder", command=lambda: self.core.open_path(LOG_DIR)).pack(side="left")
        ttk.Checkbutton(bar, text="Autoscroll", variable=self.autoscroll).pack(side="right")
        self.output = ScrolledText(tab, bg=self.t["log_bg"], fg=self.t["fg"], insertbackground=self.t["fg"],
                                   font=("Consolas", 10), relief="flat", wrap="word", borderwidth=0)
        self.output.pack(fill="both", expand=True)
        self.output.tag_configure("WARNING", foreground=self.t["warn"])
        self.output.tag_configure("ERROR", foreground=self.t["bad"])
        self.output.tag_configure("CRITICAL", foreground=self.t["bad"])
        self.output.tag_configure("INFO", foreground=self.t["fg"])
        self.output.configure(state="disabled")

    def build_commands(self, tab: ttk.Frame) -> None:
        bar = ttk.Frame(tab)
        bar.pack(fill="x", pady=(0, 8))
        self.search_var = tk.StringVar()
        self.category_var = tk.StringVar(value="All")
        ttk.Label(bar, text="Search").pack(side="left")
        entry = ttk.Entry(bar, textvariable=self.search_var, width=34)
        entry.pack(side="left", padx=6)
        ttk.Label(bar, text="Category").pack(side="left", padx=(12, 0))
        combo = ttk.Combobox(bar, textvariable=self.category_var, state="readonly", width=18,
                             values=["All"] + self.core.registry.categories)
        combo.pack(side="left", padx=6)
        self.cmd_count = ttk.Label(bar, text="", style="Muted.TLabel")
        self.cmd_count.pack(side="right")
        self.search_var.trace_add("write", lambda *_: self.fill_commands())
        combo.bind("<<ComboboxSelected>>", lambda _e: self.fill_commands())

        columns = ("category", "phrase", "description")
        self.cmd_tree = ttk.Treeview(tab, columns=columns, show="headings", selectmode="browse")
        for column, width in zip(columns, (140, 300, 520)):
            self.cmd_tree.heading(column, text=column.title())
            self.cmd_tree.column(column, width=width, anchor="w")
        scroll = ttk.Scrollbar(tab, orient="vertical", command=self.cmd_tree.yview)
        self.cmd_tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.cmd_tree.pack(fill="both", expand=True)
        self.cmd_tree.bind("<Double-1>", lambda _e: self.use_selected_command())
        self.cmd_items: dict[str, Command] = {}
        self.fill_commands()

    def fill_commands(self) -> None:
        self.cmd_tree.delete(*self.cmd_tree.get_children())
        self.cmd_items.clear()
        needle = self.search_var.get().lower().strip()
        category = self.category_var.get()
        shown = 0
        for cmd in self.core.registry.commands:
            if category != "All" and cmd.category != category:
                continue
            haystack = " ".join((cmd.name, cmd.description, *cmd.phrases, *cmd.prefixes)).lower()
            if needle and needle not in haystack:
                continue
            marker = "  (asks to confirm)" if cmd.dangerous else ""
            iid = self.cmd_tree.insert("", "end", values=(cmd.category, cmd.example, cmd.description + marker))
            self.cmd_items[iid] = cmd
            shown += 1
        self.cmd_count.configure(text=f"{shown} of {len(self.core.registry.commands)} commands")

    def use_selected_command(self) -> None:
        selection = self.cmd_tree.selection()
        if not selection:
            return
        cmd = self.cmd_items[selection[0]]
        text = cmd.example.replace(" ...", " ")
        self.notebook.select(self.tab_frames["Dashboard"])
        self.entry.delete(0, "end")
        self.entry.insert(0, text)
        self.entry.focus_set()

    def build_custom(self, tab: ttk.Frame) -> None:
        bar = ttk.Frame(tab)
        bar.pack(fill="x", pady=(0, 8))
        for label, command, style in [("Add", self.custom_add, "Accent.TButton"), ("Edit", self.custom_edit, "TButton"),
                                      ("Delete", self.custom_delete, "Bad.TButton"), ("Test", self.custom_test, "Good.TButton"),
                                      ("Reload", self.core.reload_custom, "TButton"),
                                      ("Import...", self.custom_import, "TButton"), ("Export...", self.custom_export, "TButton")]:
            ttk.Button(bar, text=label, style=style, command=command).pack(side="left", padx=(0, 6))
        columns = ("phrase", "action", "value")
        self.custom_tree = ttk.Treeview(tab, columns=columns, show="headings", selectmode="browse")
        for column, width in zip(columns, (280, 140, 560)):
            self.custom_tree.heading(column, text=column.title())
            self.custom_tree.column(column, width=width, anchor="w")
        self.custom_tree.pack(fill="both", expand=True)
        self.custom_tree.bind("<Double-1>", lambda _e: self.custom_edit())
        ttk.Label(tab, text="Custom commands take priority over built-in ones. Macros can chain commands "
                            "('open chrome, then wait 2, then open github'); risky commands are skipped inside macros.",
                  style="Muted.TLabel", wraplength=1000).pack(anchor="w", pady=(8, 0))
        self.fill_custom()

    def fill_custom(self) -> None:
        if not hasattr(self, "custom_tree"):
            return
        try:
            self.custom_tree.delete(*self.custom_tree.get_children())
            for item in self.core.load_custom_items():
                value = item.get("value", "")
                value = value if isinstance(value, str) else ", then ".join(map(str, value))
                self.custom_tree.insert("", "end", values=(item.get("command", ""), item.get("action", ""), value))
        except tk.TclError:
            pass

    def custom_rows(self) -> list[dict]:
        return [{"command": v[0], "action": v[1], "value": v[2]}
                for v in (self.custom_tree.item(i, "values") for i in self.custom_tree.get_children())]

    def custom_add(self) -> None:
        dialog = CustomDialog(self.root, self.t)
        if dialog.result:
            self.core.save_custom_items(self.custom_rows() + [dialog.result])

    def custom_edit(self) -> None:
        selection = self.custom_tree.selection()
        if not selection:
            return
        index = self.custom_tree.index(selection[0])
        rows = self.custom_rows()
        dialog = CustomDialog(self.root, self.t, rows[index])
        if dialog.result:
            rows[index] = dialog.result
            self.core.save_custom_items(rows)

    def custom_delete(self) -> None:
        selection = self.custom_tree.selection()
        if selection and messagebox.askyesno("Delete", "Delete the selected custom command?"):
            rows = self.custom_rows()
            del rows[self.custom_tree.index(selection[0])]
            self.core.save_custom_items(rows)

    def custom_test(self) -> None:
        selection = self.custom_tree.selection()
        if selection:
            self.core.submit(self.custom_tree.item(selection[0], "values")[0])

    def custom_import(self) -> None:
        path = filedialog.askopenfilename(filetypes=[("JSON", "*.json")])
        if not path:
            return
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            items = data.get("commands", []) if isinstance(data, dict) else data
            self.core.save_custom_items(self.custom_rows() + [i for i in items if isinstance(i, dict)])
        except Exception as exc:
            messagebox.showerror("Import failed", str(exc))

    def custom_export(self) -> None:
        path = filedialog.asksaveasfilename(defaultextension=".json", filetypes=[("JSON", "*.json")])
        if path:
            Path(path).write_text(json.dumps({"commands": self.custom_rows()}, indent=4), encoding="utf-8")

    def build_productivity(self, tab: ttk.Frame) -> None:
        tab.columnconfigure(0, weight=1)
        tab.columnconfigure(1, weight=1)
        tab.rowconfigure(0, weight=1)

        left = self.card(tab)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        ttk.Label(left, text="TO-DO LIST", style="CardMuted.TLabel").pack(anchor="w")
        self.task_list = tk.Listbox(left, bg=self.t["entry"], fg=self.t["fg"], highlightthickness=0,
                                    relief="flat", font=("Segoe UI", 11), selectbackground=self.t["accent"],
                                    activestyle="none")
        self.task_list.pack(fill="both", expand=True, pady=8)
        row = ttk.Frame(left, style="Card.TFrame")
        row.pack(fill="x")
        self.task_entry = ttk.Entry(row)
        self.task_entry.pack(side="left", fill="x", expand=True)
        self.task_entry.bind("<Return>", lambda _e: self.task_add())
        ttk.Button(row, text="Add", style="Accent.TButton", command=self.task_add).pack(side="left", padx=4)
        row2 = ttk.Frame(left, style="Card.TFrame")
        row2.pack(fill="x", pady=(8, 0))
        ttk.Button(row2, text="Toggle done", command=self.task_toggle).pack(side="left")
        ttk.Button(row2, text="Delete", style="Bad.TButton", command=self.task_delete).pack(side="left", padx=6)

        right = self.card(tab)
        right.grid(row=0, column=1, sticky="nsew")
        ttk.Label(right, text="QUICK NOTES", style="CardMuted.TLabel").pack(anchor="w")
        self.notes_text = ScrolledText(right, bg=self.t["entry"], fg=self.t["fg"], insertbackground=self.t["fg"],
                                       relief="flat", font=("Segoe UI", 11), wrap="word", borderwidth=0)
        self.notes_text.pack(fill="both", expand=True, pady=8)
        row3 = ttk.Frame(right, style="Card.TFrame")
        row3.pack(fill="x")
        ttk.Button(row3, text="Save", style="Accent.TButton", command=self.notes_save).pack(side="left")
        ttk.Button(row3, text="Reload", command=self.refresh_productivity).pack(side="left", padx=6)
        self.refresh_productivity()

    def refresh_productivity(self) -> None:
        if not hasattr(self, "task_list"):
            return
        try:
            self.task_list.delete(0, "end")
            for task in self.core.load_tasks():
                self.task_list.insert("end", ("[x]  " if task.get("done") else "[  ]  ") + task.get("text", ""))
            self.notes_text.delete("1.0", "end")
            if NOTES_FILE.exists():
                self.notes_text.insert("1.0", NOTES_FILE.read_text(encoding="utf-8"))
        except tk.TclError:
            pass

    def task_add(self) -> None:
        text = self.task_entry.get().strip()
        if text:
            tasks = self.core.load_tasks()
            tasks.append({"text": text, "done": False, "created": datetime.now().strftime("%Y-%m-%d %H:%M")})
            self.core.save_tasks(tasks)
            self.task_entry.delete(0, "end")

    def task_toggle(self) -> None:
        selection = self.task_list.curselection()
        if selection:
            tasks = self.core.load_tasks()
            tasks[selection[0]]["done"] = not tasks[selection[0]].get("done")
            self.core.save_tasks(tasks)

    def task_delete(self) -> None:
        selection = self.task_list.curselection()
        if selection:
            tasks = self.core.load_tasks()
            del tasks[selection[0]]
            self.core.save_tasks(tasks)

    def notes_save(self) -> None:
        NOTES_FILE.write_text(self.notes_text.get("1.0", "end").rstrip() + "\n", encoding="utf-8")
        log.info("Notes saved.")

    def build_settings(self, tab: ttk.Frame) -> None:
        s = self.core.settings
        self.v_theme = tk.StringVar(value=s.theme)
        self.v_tts = tk.BooleanVar(value=s.tts_enabled)
        self.v_rate = tk.IntVar(value=s.tts_rate)
        self.v_fuzzy = tk.BooleanVar(value=s.fuzzy_matching)
        self.v_cutoff = tk.DoubleVar(value=s.fuzzy_cutoff)
        self.v_wake = tk.BooleanVar(value=s.wake_word_enabled)
        self.v_wake_word = tk.StringVar(value=s.wake_word)
        self.v_auto = tk.BooleanVar(value=s.auto_start_listening)
        self.v_top = tk.BooleanVar(value=s.always_on_top)
        self.v_step = tk.IntVar(value=s.mouse_step)
        self.v_scroll = tk.IntVar(value=s.scroll_amount)
        self.v_confirm = tk.IntVar(value=s.confirm_timeout)
        devices = self.core.list_input_devices()
        self.device_map = {"System default": None, **{f"{i}: {n}": i for i, n in devices}}
        current = next((k for k, v in self.device_map.items() if v == s.input_device), "System default")
        self.v_device = tk.StringVar(value=current)

        grid = self.card(tab)
        grid.pack(fill="x")
        rows = [
            ("Theme", ttk.Combobox(grid, textvariable=self.v_theme, values=list(THEMES), state="readonly", width=22)),
            ("Microphone", ttk.Combobox(grid, textvariable=self.v_device, values=list(self.device_map), state="readonly", width=48)),
            ("Spoken replies", ttk.Checkbutton(grid, variable=self.v_tts, style="TCheckbutton")),
            ("Voice speed (words/min)", ttk.Spinbox(grid, from_=100, to=300, textvariable=self.v_rate, width=8)),
            ("Smart (fuzzy) matching", ttk.Checkbutton(grid, variable=self.v_fuzzy)),
            ("Fuzzy strictness (0.6-1.0)", ttk.Scale(grid, from_=0.6, to=1.0, variable=self.v_cutoff, length=200)),
            ("Require wake word", ttk.Checkbutton(grid, variable=self.v_wake)),
            ("Wake word", ttk.Entry(grid, textvariable=self.v_wake_word, width=24)),
            ("Start listening on launch", ttk.Checkbutton(grid, variable=self.v_auto)),
            ("Always on top", ttk.Checkbutton(grid, variable=self.v_top)),
            ("Mouse step (px)", ttk.Spinbox(grid, from_=5, to=1000, textvariable=self.v_step, width=8)),
            ("Scroll amount", ttk.Spinbox(grid, from_=1, to=30, textvariable=self.v_scroll, width=8)),
            ("Confirmation timeout (s)", ttk.Spinbox(grid, from_=5, to=60, textvariable=self.v_confirm, width=8)),
        ]
        for index, (label, widget) in enumerate(rows):
            ttk.Label(grid, text=label, style="Card.TLabel").grid(row=index, column=0, sticky="w", padx=(0, 24), pady=5)
            widget.grid(row=index, column=1, sticky="w", pady=5)
            if isinstance(widget, ttk.Checkbutton):
                widget.configure(style="Card.TCheckbutton")
        ttk.Style(self.root).configure("Card.TCheckbutton", background=self.t["panel"], foreground=self.t["fg"])

        buttons = ttk.Frame(tab)
        buttons.pack(fill="x", pady=12)
        ttk.Button(buttons, text="Save settings", style="Accent.TButton", command=self.save_settings).pack(side="left")
        ttk.Button(buttons, text="Reload model", command=self.core.load_model_async).pack(side="left", padx=6)
        ttk.Button(buttons, text="Open settings.json", command=lambda: self.core.open_path(SETTINGS_FILE)).pack(side="left")
        ttk.Label(tab, text="Typed commands that send keystrokes act on the focused window - voice is the best way to "
                            "control other apps. Hold the mouse in a screen corner to trigger PyAutoGUI's emergency stop.",
                  style="Muted.TLabel", wraplength=1000).pack(anchor="w")

    def save_settings(self) -> None:
        try:
            self.core.apply_settings(
                theme=self.v_theme.get(), tts_enabled=self.v_tts.get(), tts_rate=int(self.v_rate.get()),
                fuzzy_matching=self.v_fuzzy.get(), fuzzy_cutoff=round(float(self.v_cutoff.get()), 2),
                wake_word_enabled=self.v_wake.get(), wake_word=self.v_wake_word.get().strip() or "computer",
                auto_start_listening=self.v_auto.get(), always_on_top=self.v_top.get(),
                mouse_step=int(self.v_step.get()), scroll_amount=int(self.v_scroll.get()),
                confirm_timeout=int(self.v_confirm.get()),
                input_device=self.device_map.get(self.v_device.get()))
        except (tk.TclError, ValueError) as exc:
            messagebox.showerror("Settings", f"Invalid value: {exc}")

    # ---------- dialogs ----------
    def show_help(self) -> None:
        window = tk.Toplevel(self.root)
        window.title("BrickVono help")
        window.geometry("820x640")
        window.configure(bg=self.t["bg"])
        text = ScrolledText(window, bg=self.t["log_bg"], fg=self.t["fg"], font=("Consolas", 10), wrap="word", relief="flat")
        text.pack(fill="both", expand=True, padx=12, pady=12)
        registry = self.core.registry
        lines = [f"BRICKVONO v{VERSION} - COMMAND GUIDE", "",
                 f"{len(registry.commands)} commands | {registry.phrase_count()} phrases | "
                 f"{len(self.core.custom)} custom commands", "",
                 "Speak commands directly (no wake word unless enabled in Settings).",
                 "Risky commands ask for 'confirm' or 'cancel'.",
                 "Say 'start dictation' to type what you say: 'new line', 'period', 'question mark' ...", ""]
        for category in registry.categories:
            examples = [c.example for c in registry.commands if c.category == category][:6]
            count = sum(1 for c in registry.commands if c.category == category)
            lines.append(f"{category.upper()} ({count})")
            lines.extend(f"    {e}" for e in examples)
            lines.append("")
        lines.append("Use the Commands tab to search every command.")
        text.insert("1.0", "\n".join(lines))
        text.configure(state="disabled")

    def show_analysis(self, content: str) -> None:
        window = tk.Toplevel(self.root)
        window.title("Screen OCR result")
        window.geometry("760x520")
        window.configure(bg=self.t["bg"])
        area = ScrolledText(window, bg=self.t["log_bg"], fg=self.t["fg"], font=("Consolas", 10), wrap="word")
        area.pack(fill="both", expand=True, padx=12, pady=(12, 6))
        area.insert("1.0", content)
        bar = ttk.Frame(window)
        bar.pack(fill="x", padx=12, pady=(0, 12))
        ttk.Button(bar, text="Copy", style="Accent.TButton", command=lambda: pyperclip.copy(content)).pack(side="left")

    # ---------- log ----------
    def write_log(self, text: str, level: str) -> None:
        self.output.configure(state="normal")
        self.output.insert("end", text + "\n", level)
        if self.autoscroll.get():
            self.output.see("end")
        self.output.configure(state="disabled")

    def clear_log(self) -> None:
        self.log_buffer.clear()
        self.output.configure(state="normal")
        self.output.delete("1.0", "end")
        self.output.configure(state="disabled")

    def export_log(self) -> None:
        path = filedialog.asksaveasfilename(defaultextension=".txt", filetypes=[("Text", "*.txt")])
        if path:
            Path(path).write_text(self.output.get("1.0", "end"), encoding="utf-8")

    # ---------- typed commands ----------
    def run_typed(self) -> None:
        text = self.entry.get().strip()
        if not text:
            return
        self.entry.delete(0, "end")
        self.cmd_history.append(text)
        self.cmd_history_index = len(self.cmd_history)
        self.core.submit(text)

    def history_step(self, delta: int) -> None:
        if not self.cmd_history:
            return
        self.cmd_history_index = max(0, min(len(self.cmd_history), self.cmd_history_index + delta))
        self.entry.delete(0, "end")
        if self.cmd_history_index < len(self.cmd_history):
            self.entry.insert(0, self.cmd_history[self.cmd_history_index])

    # ---------- state display ----------
    def refresh_status_colors(self) -> None:
        t, state = self.t, self.status.get()
        color = (t["good"] if state in {"LISTENING", "DICTATION"} else
                 t["warn"] if state in {"PAUSED", "STARTING", "LOADING MODEL"} or "WAITING" in state else t["bad"])
        self.status_label.configure(foreground=color)
        self.led.itemconfigure(self.led_dot, fill=color)

    def set_banner(self, text: Optional[str]) -> None:
        if text:
            self.confirm_text.set(f"Confirm: {text}   (say 'confirm' or 'cancel')")
            self.banner.pack(fill="x", padx=22, pady=4, before=self.notebook)
        else:
            self.banner.pack_forget()

    def tick(self) -> None:
        """Once-per-second refresh for clock, timers and system stats."""
        if not self.core.running:
            return
        try:
            self.clock.configure(text=datetime.now().strftime("%a %d %b  %H:%M:%S"))
            self.timer_list.delete(0, "end")
            for line in self.core.timer_lines() or ["No active timers"]:
                self.timer_list.insert("end", line)
            if psutil:
                cpu, ram = psutil.cpu_percent(interval=None), psutil.virtual_memory().percent
                self.cpu_bar["value"], self.ram_bar["value"] = cpu, ram
                self.cpu_text.set(f"CPU  {cpu:.0f}%")
                self.ram_text.set(f"RAM  {ram:.0f}%")
                battery = psutil.sensors_battery()
                if battery:
                    self.bat_text.set(f"Battery {battery.percent:.0f}% ({'charging' if battery.power_plugged else 'on battery'})")
            else:
                self.cpu_text.set("Install psutil for live stats")
        except tk.TclError:
            pass
        self.root.after(1000, self.tick)

    # ---------- event queue ----------
    def poll(self) -> None:
        try:
            for _ in range(200):
                kind, *payload = ui_events.get_nowait()
                handler = getattr(self, "ev_" + kind, None)
                if handler:
                    try:
                        handler(*payload)
                    except tk.TclError:
                        pass
        except queue.Empty:
            pass
        if self.core.running:
            self.root.after(80, self.poll)

    def ev_log(self, text: str, level: str = "INFO") -> None:
        self.log_buffer.append((text, level))
        self.write_log(text, level)

    def ev_status(self, text: str) -> None:
        self.status.set(text)
        self.refresh_status_colors()

    def ev_heard(self, text: str) -> None:
        self.heard.set(text)

    def ev_partial(self, text: str) -> None:
        self.partial.set(("... " + text) if text else "")

    def ev_mode(self, mode: str) -> None:
        self.mode_text.set(f"{mode.upper()} MODE")

    def ev_listening(self, on: bool) -> None:
        self.mic_on = on
        self.mic_button.configure(text="STOP LISTENING" if on else "START LISTENING",
                                  style="Bad.TButton" if on else "Good.TButton")

    def ev_confirm(self, description: Optional[str]) -> None:
        self.set_banner(description)

    def ev_notify(self, title: str, message: str) -> None:
        self.root.bell()
        messagebox.showinfo(title, message, parent=self.root)

    def ev_error(self, title: str, message: str) -> None:
        messagebox.showerror(title, message, parent=self.root)

    def ev_theme(self) -> None:
        self.build()

    def ev_analysis(self, text: str) -> None:
        self.show_analysis(text)

    def ev_custom(self) -> None:
        self.fill_custom()

    def ev_tasks(self) -> None:
        self.refresh_productivity()

    def ev_topmost(self, value: bool) -> None:
        self.root.attributes("-topmost", bool(value))

    def ev_help(self) -> None:
        self.show_help()

    def ev_add_custom(self) -> None:
        self.notebook.select(self.tab_frames["Custom"])
        self.custom_add()

    def ev_tab(self, name: str) -> None:
        if name in self.tab_frames:
            self.notebook.select(self.tab_frames[name])

    def ev_clear_log(self) -> None:
        self.clear_log()

    def ev_window(self, action: str) -> None:
        if action == "hide":
            self.root.iconify()
        else:
            self.root.deiconify()
            self.root.lift()

    def ev_quit(self) -> None:
        self.close()

    def close(self) -> None:
        self.core.shutdown()
        self.root.destroy()


# ============================================================
# ENTRY POINT
# ============================================================

def main() -> None:
    setup_logging()
    if IS_WIN:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    core = Assistant()
    root = tk.Tk()
    App(root, core)
    log.info("%s v%s ready: %d commands, %d phrases.", APP_NAME, VERSION,
             len(core.registry.commands), core.registry.phrase_count())
    log.info("Say a command, or type one on the Dashboard. Try: 'open brave', 'set timer for 5 minutes'.")
    core.load_model_async()
    root.mainloop()


if __name__ == "__main__":
    main()