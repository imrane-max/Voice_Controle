
import os
import re
import json
import queue
import threading
import subprocess
import webbrowser
import ctypes
import time
from datetime import datetime
from tkinter import filedialog, messagebox

import customtkinter as ctk
import sounddevice as sd
import pyautogui
import pyperclip

from vosk import Model, KaldiRecognizer


# =========================================================
# CONFIGURATION
# =========================================================

APP_NAME = "BRICKVONO VOICE CONTROL"
APP_VERSION = "10.0"

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MODELS_DIR = os.path.join(BASE_DIR, "models")

# =========================================================
# SET YOUR MODEL PATH HERE
# =========================================================

ENGLISH_MODEL_PATH = os.path.join(
    MODELS_DIR,
    "vosk-model-en-us-0.42-gigaspeech"
)

ARABIC_MODEL_PATH = os.path.join(
    MODELS_DIR,
    "vosk-model-ar-0.22-linto-1.1.0"
)

MODEL_PATHS = {
    "English": ENGLISH_MODEL_PATH,
    "Arabic": ARABIC_MODEL_PATH,
}

THEMES = {
    "Midnight Blue": {"background": "#080b12", "surface": "#0d1422", "accent": "#168cff"},
    "Emerald": {"background": "#08110f", "surface": "#10201b", "accent": "#18b982"},
    "Violet": {"background": "#100c18", "surface": "#1b1428", "accent": "#9b76ff"},
}

SAMPLE_RATE = 16000
AUDIO_BLOCK_SIZE = 4000
CUSTOM_COMMANDS_FILE = os.path.join(
    BASE_DIR, "custom_commands.json"
)

SETTINGS_FILE = os.path.join(BASE_DIR, "settings.json")

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")


# =========================================================
# DEFAULT FILES
# =========================================================

DEFAULT_CUSTOM_COMMANDS = {
    "commands": [
        {
            "phrases": ["hello", "hi vono"],
            "action": "speak",
            "value": "Hello! I am Vono."
        },
        {
            "phrases": ["open google"],
            "action": "url",
            "value": "https://google.com"
        },
        {
            "phrases": ["open youtube"],
            "action": "url",
            "value": "https://youtube.com"
        },
        {
            "phrases": ["open github"],
            "action": "url",
            "value": "https://github.com"
        },
        {
            "phrases": ["open brave"],
            "action": "app",
            "value": "brave"
        },
        {
            "phrases": ["open chrome"],
            "action": "app",
            "value": "chrome"
        },
        {
            "phrases": ["open edge"],
            "action": "app",
            "value": "msedge"
        }
    ]
}


def create_default_files():
    if not os.path.exists(CUSTOM_COMMANDS_FILE):
        with open(
            CUSTOM_COMMANDS_FILE,
            "w",
            encoding="utf-8"
        ) as file:
            json.dump(
                DEFAULT_CUSTOM_COMMANDS,
                file,
                indent=4,
                ensure_ascii=False
            )

    if not os.path.exists(SETTINGS_FILE):
        with open(
            SETTINGS_FILE,
            "w",
            encoding="utf-8"
        ) as file:
            json.dump(
                {
                    "language": "English",
                    "theme": "Midnight Blue",
                    "voice_enabled": True,
                    "continuous_listening": True
                },
                file,
                indent=4
            )


# =========================================================
# APPLICATION
# =========================================================

class BrickVono(ctk.CTk):

    def __init__(self):
        super().__init__()

        create_default_files()

        self.title(APP_NAME)
        self.geometry("1050x700")
        self.minsize(850, 600)

        self.settings = self.load_settings()
        if self.settings.get("language") not in MODEL_PATHS:
            self.settings["language"] = "English"
        if self.settings.get("theme") not in THEMES:
            self.settings["theme"] = "Midnight Blue"
        self.settings.setdefault("language", "English")
        self.settings.setdefault("theme", "Midnight Blue")
        self.model_path = MODEL_PATHS.get(self.settings["language"], ENGLISH_MODEL_PATH)
        self.microphone_options = self.get_microphone_options()
        saved_microphone = self.settings.get("microphone", "Default microphone")
        if saved_microphone not in self.microphone_options:
            saved_microphone = "Default microphone"
        self.settings["microphone"] = saved_microphone
        self.input_device = self.microphone_options[saved_microphone]
        self.configure(fg_color=THEMES.get(self.settings["theme"], THEMES["Midnight Blue"])["background"])

        self.audio_queue = queue.Queue(maxsize=8)
        self.listening = False
        self.listen_session = 0
        self.model = None
        self.loaded_model_path = None
        self.recognizer = None
        self.stream = None

        self.custom_commands = []
        self.last_command = ""
        self.microphone_thread = None

        self.build_interface()
        self.load_custom_commands()
        self.show_home()

        self.protocol(
            "WM_DELETE_WINDOW",
            self.on_close
        )

    # =====================================================
    # SETTINGS
    # =====================================================

    def load_settings(self):
        try:
            with open(
                SETTINGS_FILE,
                "r",
                encoding="utf-8"
            ) as file:
                return json.load(file)
        except Exception:
            return {
                "language": "English",
                "theme": "Midnight Blue",
                "voice_enabled": True,
                "continuous_listening": True
            }

    def get_microphone_options(self):
        options = {"Default microphone": None}
        try:
            devices = sd.query_devices()
            host_apis = sd.query_hostapis()
            for index, device in enumerate(devices):
                if device.get("max_input_channels", 0) < 1:
                    continue
                host_name = host_apis[device["hostapi"]]["name"]
                if host_name not in ("MME", "Windows DirectSound"):
                    continue
                label = f"{device['name']} — {host_name}"
                options[label] = index
        except Exception:
            pass
        return options

    def save_settings(self):
        with open(
            SETTINGS_FILE,
            "w",
            encoding="utf-8"
        ) as file:
            json.dump(
                self.settings,
                file,
                indent=4,
                ensure_ascii=False
            )

    # =====================================================
    # CUSTOM COMMANDS
    # =====================================================

    def load_custom_commands(self):
        try:
            with open(
                CUSTOM_COMMANDS_FILE,
                "r",
                encoding="utf-8"
            ) as file:
                data = json.load(file)

            self.custom_commands = data.get(
                "commands", []
            )

            self.log(
                f"Loaded {len(self.custom_commands)} custom commands."
            )

        except Exception as error:
            self.log(
                f"Custom commands error: {error}"
            )

    # =====================================================
    # INTERFACE
    # =====================================================

    def build_interface(self):

        self.sidebar = ctk.CTkFrame(
            self,
            width=220,
            fg_color=THEMES.get(self.settings["theme"], THEMES["Midnight Blue"])["surface"],
            corner_radius=0
        )
        self.sidebar.pack(
            side="left",
            fill="y"
        )
        self.sidebar.pack_propagate(False)

        ctk.CTkLabel(
            self.sidebar,
            text="BRICKVONO",
            font=("Arial", 25, "bold"),
            text_color="#00aaff"
        ).pack(pady=(35, 5))

        self.brand_subtitle = ctk.CTkLabel(
            self.sidebar,
            text=("تحكّم صوتي V10" if self.settings.get("language") == "Arabic" else "VOICE CONTROL V10"),
            font=("Arial", 11),
            text_color="#718096"
        )
        self.brand_subtitle.pack(pady=(0, 30))

        self.nav_buttons = {}
        self.nav_buttons["Home"] = self.nav_button("Home", self.show_home)
        self.nav_buttons["Commands"] = self.nav_button("Commands", self.show_commands)
        self.nav_buttons["Settings"] = self.nav_button("Settings", self.show_settings)
        self.nav_buttons["Custom Commands"] = self.nav_button("Custom Commands", self.open_custom_file)
        self.nav_buttons["OCR"] = self.nav_button("OCR", self.run_ocr)
        self.nav_buttons["About"] = self.nav_button("About", self.show_about)

        self.main = ctk.CTkFrame(
            self,
            fg_color=THEMES.get(self.settings["theme"], THEMES["Midnight Blue"])["background"],
            corner_radius=0
        )
        self.main.pack(
            side="right",
            fill="both",
            expand=True
        )

        self.header = ctk.CTkFrame(
            self.main,
            fg_color=THEMES.get(self.settings["theme"], THEMES["Midnight Blue"])["surface"],
            height=65,
            corner_radius=12
        )
        self.header.pack(
            fill="x",
            padx=20,
            pady=20
        )

        self.header.pack_propagate(False)

        self.page_title = ctk.CTkLabel(
            self.header,
            text="Dashboard",
            font=("Arial", 20, "bold")
        )
        self.page_title.pack(
            side="left",
            padx=20
        )

        self.status_key = "● OFFLINE"
        self.status_label = ctk.CTkLabel(
            self.header,
            text=self.tr(self.status_key),
            text_color="#ffaa00",
            font=("Arial", 12, "bold")
        )
        self.status_label.pack(
            side="right",
            padx=20
        )

        self.content = ctk.CTkFrame(
            self.main,
            fg_color="transparent"
        )
        self.content.pack(
            fill="both",
            expand=True,
            padx=20,
            pady=(0, 10)
        )

        self.console = ctk.CTkTextbox(
            self.main,
            height=130,
            fg_color=THEMES.get(self.settings["theme"], THEMES["Midnight Blue"])["background"],
            text_color="#00ff88",
            font=("Consolas", 12),
            corner_radius=10
        )
        self.console.pack(
            fill="x",
            padx=20,
            pady=(0, 20)
        )

        self.console.configure(state="disabled")

    def nav_button(self, title, command):

        button = ctk.CTkButton(
            self.sidebar,
            text=self.tr(title),
            height=42,
            corner_radius=8,
            fg_color="transparent",
            hover_color="#15243a",
            anchor="w",
            font=("Arial", 14),
            command=command
        )

        button.pack(
            fill="x",
            padx=15,
            pady=5
        )
        return button

    def clear_content(self):

        for widget in self.content.winfo_children():
            widget.destroy()

    def set_page(self, title):

        self.current_page = title
        self.page_title.configure(text=self.tr(title))
        self.clear_content()

    def tr(self, text):
        if self.settings.get("language") != "Arabic":
            return text
        translations = {
            "Home": "الرئيسية", "Commands": "الأوامر", "Settings": "الإعدادات",
            "Custom Commands": "أوامر مخصصة", "OCR": "استخراج النص", "About": "حول التطبيق",
            "Dashboard": "لوحة التحكم", "Your voice, in control.": "تحكّم بصوتك.",
            "A private, offline voice assistant for Windows": "مساعد صوتي خاص يعمل دون إنترنت على ويندوز",
            "English speech model": "نموذج التعرّف على الإنجليزية", "Arabic speech model": "نموذج التعرّف على العربية",
            "● MODEL READY": "● النموذج جاهز", "● MODEL NOT FOUND": "● النموذج غير موجود",
            "START LISTENING": "ابدأ الاستماع", "STOP LISTENING": "أوقف الاستماع",
            "Waiting for speech...": "بانتظار الكلام...", "● OFFLINE": "● غير متصل",
            "Live guess: ": "تخمين مباشر: ",
            "● LISTENING": "● يستمع الآن", "● LOADING": "● جارٍ التحميل", "● ERROR": "● خطأ",
            "Speech & appearance": "الصوت والمظهر", "App and speech language": "لغة التطبيق والتعرّف على الكلام",
            "Microphone input": "إدخال الميكروفون", "Default microphone": "الميكروفون الافتراضي",
            "Installed model": "النموذج مثبّت", "Model folder not found": "مجلد النموذج غير موجود",
            "OPEN MODELS FOLDER": "افتح مجلد النماذج", "Color theme": "سمة الألوان",
            "VOICE COMMANDS": "الأوامر الصوتية", "SCREEN OCR": "استخراج النص من الشاشة",
            "CAPTURE SCREEN AND READ": "التقط الشاشة واستخرج النص",
            "Extract text from your screen using Tesseract OCR.": "استخرج النص من الشاشة باستخدام Tesseract OCR.",
            "Offline Windows Voice Control": "تحكّم صوتي دون إنترنت لويندوز",
        }
        return translations.get(text, text)

    def refresh_language(self):
        self.brand_subtitle.configure(text=("تحكّم صوتي V10" if self.settings.get("language") == "Arabic" else "VOICE CONTROL V10"))
        for title, button in self.nav_buttons.items():
            button.configure(text=self.tr(title), anchor=("e" if self.settings.get("language") == "Arabic" else "w"))
        self.status_label.configure(text=self.tr(self.status_key))
        self.page_title.configure(text=self.tr(getattr(self, "current_page", "Dashboard")))
        page = getattr(self, "current_page", "Dashboard")
        {"Dashboard": self.show_home, "Settings": self.show_settings,
         "Commands": self.show_commands, "OCR": self.run_ocr,
         "About": self.show_about}.get(page, self.show_home)()

    def set_status(self, key, color):
        self.status_key = key
        self.status_label.configure(text=self.tr(key), text_color=color)

    # =====================================================
    # LOGGING
    # =====================================================

    def log(self, text):

        def update():
            timestamp = datetime.now().strftime(
                "%H:%M:%S"
            )

            self.console.configure(state="normal")

            self.console.insert(
                "end",
                f"[{timestamp}] {text}\n"
            )

            self.console.see("end")
            self.console.configure(state="disabled")

        if threading.current_thread() is threading.main_thread():
            update()
        else:
            self.after(0, update)

    # =====================================================
    # HOME
    # =====================================================

    def show_home(self):

        self.set_page("Dashboard")
        theme = THEMES.get(self.settings.get("theme"), THEMES["Midnight Blue"])
        model_valid = os.path.isfile(os.path.join(self.model_path, "am", "final.mdl"))

        ctk.CTkLabel(
            self.content,
            text=self.tr("Your voice, in control."),
            font=("Arial", 32, "bold")
        ).pack(pady=(24, 5))

        ctk.CTkLabel(
            self.content,
            text=self.tr("A private, offline voice assistant for Windows"),
            text_color="#718096",
            font=("Arial", 14)
        ).pack(pady=(0, 30))

        model_valid = os.path.isfile(
            os.path.join(self.model_path, "am", "final.mdl")
        )

        status_card = ctk.CTkFrame(self.content, fg_color=theme["surface"], corner_radius=16)
        status_card.pack(fill="x", padx=24, pady=14)
        ctk.CTkLabel(
            status_card,
            text=self.tr(f"{self.settings['language']} speech model"),
            font=("Arial", 18, "bold")
        ).pack(anchor="w", padx=20, pady=(16, 4))
        ctk.CTkLabel(
            status_card,
            text=(
                self.tr("● MODEL READY")
                if model_valid
                else self.tr("● MODEL NOT FOUND")
            ),
            text_color=(
                "#00ff88"
                if model_valid
                else "#ff4444"
            ),
            font=("Arial", 15, "bold")
        ).pack(anchor="w", padx=20, pady=4)

        ctk.CTkLabel(
            status_card,
            text=self.model_path,
            wraplength=650,
            text_color="#8293a8"
        ).pack(anchor="w", padx=20, pady=(4, 16))

        self.start_button = ctk.CTkButton(
            self.content,
            text=self.tr("START LISTENING"),
            height=55,
            width=250,
            font=("Arial", 16, "bold"),
            fg_color=theme["accent"],
            hover_color=theme["accent"],
            command=self.start_listening
        )
        self.start_button.pack(pady=20)

        ctk.CTkButton(
            self.content,
            text=self.tr("STOP LISTENING"),
            height=45,
            width=250,
            fg_color="#8b2222",
            hover_color="#aa3333",
            command=self.stop_listening
        ).pack(pady=5)

        self.recognized_label = ctk.CTkLabel(
            self.content,
            text=self.tr("Waiting for speech..."),
            font=("Arial", 17),
            text_color="#00aaff",
            wraplength=650
        )
        self.recognized_label.pack(pady=25)

    # =====================================================
    # VOSK MODEL
    # =====================================================

    def prepare_voice_engine(self, session):

        try:

            model_file = os.path.join(
                self.model_path,
                "am",
                "final.mdl"
            )

            if not os.path.isfile(model_file):
                raise FileNotFoundError(
                    "Invalid Vosk model path:\n"
                    + self.model_path
                )

            model_path = self.model_path
            model = self.model if self.loaded_model_path == model_path else None
            if model is None:
                self.log("Loading Vosk model: " + model_path)
                model = Model(model_path)
            recognizer = KaldiRecognizer(
                model,
                SAMPLE_RATE
            )
            if not self.listening or session != self.listen_session or model_path != self.model_path:
                return
            self.model = model
            self.loaded_model_path = model_path
            self.recognizer = recognizer

            self.after(
                0,
                lambda: self.start_microphone_stream(session)
            )

        except Exception as error:

            if session == self.listen_session:
                self.listening = False
                self.after(0, lambda e=str(error): self.handle_audio_error(e))

    def handle_audio_error(self, error):

        self.set_status("● ERROR", "#ff4444")

        self.log("ERROR: " + error)

        messagebox.showerror(
            "BRICKVONO ERROR",
            error
        )

        self.start_button.configure(
            state="normal"
        )

    # =====================================================
    # MICROPHONE
    # =====================================================

    def audio_callback(
        self,
        indata,
        frames,
        time_info,
        status
    ):

        if status:
            self.log(str(status))

        if self.listening:
            audio_data = bytes(indata)
            try:
                self.audio_queue.put_nowait(audio_data)
            except queue.Full:
                try:
                    self.audio_queue.get_nowait()
                except queue.Empty:
                    pass
                try:
                    self.audio_queue.put_nowait(audio_data)
                except queue.Full:
                    pass

    def start_listening(self):

        if self.listening:
            return

        while not self.audio_queue.empty():
            try:
                self.audio_queue.get_nowait()
            except queue.Empty:
                break

        self.recognizer = None
        self.listen_session += 1
        session = self.listen_session

        self.listening = True

        self.start_button.configure(
            state="disabled"
        )

        self.set_status("● LOADING", "#ffaa00")

        self.log("Starting voice engine...")

        self.microphone_thread = threading.Thread(
            target=self.prepare_voice_engine,
            args=(session,),
            daemon=True
        )

        self.microphone_thread.start()

    def start_microphone_stream(self, session):

        if not self.listening or session != self.listen_session:
            return

        try:

            self.stream = sd.RawInputStream(
                samplerate=SAMPLE_RATE,
                blocksize=AUDIO_BLOCK_SIZE,
                dtype="int16",
                channels=1,
                device=self.input_device,
                callback=self.audio_callback
            )

            self.stream.start()

            self.set_status("● LISTENING", "#00ff88")

            self.log("Microphone started.")

            threading.Thread(
                target=self.recognition_loop,
                args=(self.listen_session,),
                daemon=True
            ).start()

        except Exception as error:

            if session == self.listen_session:
                self.listening = False
                self.handle_audio_error(str(error))

    def stop_listening(self):

        self.listening = False
        self.listen_session += 1

        if self.stream:
            try:
                self.stream.stop()
                self.stream.close()
            except Exception:
                pass

            self.stream = None

        self.set_status("● OFFLINE", "#ffaa00")

        if hasattr(self, "start_button"):
            self.start_button.configure(
                state="normal"
            )

        self.log("Listening stopped.")

    # =====================================================
    # SPEECH RECOGNITION
    # =====================================================

    def recognition_loop(self, session):

        last_partial = ""
        while self.listening and session == self.listen_session:

            try:

                data = self.audio_queue.get(
                    timeout=0.5
                )

                if self.recognizer.AcceptWaveform(data):

                    result = json.loads(
                        self.recognizer.Result()
                    )

                    text = result.get(
                        "text", ""
                    ).strip()

                    if text:
                        self.after(
                            0,
                            lambda t=text: self.on_speech(t)
                        )
                else:
                    partial = json.loads(self.recognizer.PartialResult()).get("partial", "").strip()
                    if partial and partial != last_partial:
                        last_partial = partial
                        self.after(0, lambda t=partial: self.update_partial(t))

            except queue.Empty:
                continue

            except Exception as error:
                self.log(
                    "Recognition error: " + str(error)
                )

    def on_speech(self, text):

        self.last_command = text

        self.recognized_label.configure(
            text=("سمعت: " if self.settings.get("language") == "Arabic" else "You said: ") + text
        )

        self.log("Recognized: " + text)

        self.execute_command(text)

    def update_partial(self, text):
        if self.listening and hasattr(self, "recognized_label"):
            self.recognized_label.configure(text=self.tr("Live guess: ") + text)

    # =====================================================
    # COMMAND SYSTEM
    # =====================================================

    def normalize(self, text):

        text = re.sub(r"[.,!?؛،؟]+$", "", text.lower().strip())
        return re.sub(r"\s+", " ", text)

    def execute_command(self, text):

        command = self.normalize(text)
        arabic_commands = {
            "مرحبا": "hello", "مساعدة": "help", "امسح": "clear",
            "توقف عن الاستماع": "stop listening", "افتح جوجل": "open google",
            "افتح غوغل": "open google", "افتح يوتيوب": "open youtube",
            "افتح جيتهاب": "open github", "افتح الإعدادات": "open settings",
            "افتح الحاسبة": "open calculator", "افتح المفكرة": "open notepad",
            "افتح مدير المهام": "open task manager", "افتح مستكشف الملفات": "open file explorer",
            "خذ لقطة شاشة": "take screenshot", "اقفل الحاسوب": "lock computer",
            "صوت أعلى": "volume up", "اخفض الصوت": "volume down", "اكتم الصوت": "mute volume",
        }
        command = arabic_commands.get(command, command)

        # Custom commands first
        for item in self.custom_commands:

            phrases = item.get(
                "phrases", []
            )

            for phrase in phrases:

                if self.normalize(phrase) == command:

                    self.run_custom_action(item)
                    return

        # Basic commands
        commands = {

            "hello": lambda: self.log(
                "Hello! Vono is ready."
            ),

            "help": self.show_commands,

            "clear": self.clear_console,

            "stop listening": self.stop_listening,

            "minimize window": self.iconify,

            "maximize window": self.state,

            "close window": self.close_window,

            "take screenshot": self.take_screenshot,

            "lock computer": self.lock_windows,

            "open settings": lambda: self.open_app(
                "ms-settings:"
            ),

            "open calculator": lambda: self.open_app(
                "calc"
            ),

            "open notepad": lambda: self.open_app(
                "notepad"
            ),

            "open task manager": lambda: self.open_app(
                "taskmgr"
            ),

            "open file explorer": lambda: self.open_app(
                "explorer"
            ),

            "open command prompt": lambda: self.open_app(
                "cmd"
            ),

            "open paint": lambda: self.open_app(
                "mspaint"
            ),

            "open control panel": lambda: self.open_app(
                "control"
            ),

            "open device manager": lambda: self.open_app(
                "devmgmt.msc"
            ),

            "open downloads": lambda: self.open_folder(
                "Downloads"
            ),

            "open desktop": lambda: self.open_folder(
                "Desktop"
            ),

            "open documents": lambda: self.open_folder(
                "Documents"
            ),

            "open pictures": lambda: self.open_folder(
                "Pictures"
            ),

            "open videos": lambda: self.open_folder(
                "Videos"
            ),

            "open music": lambda: self.open_folder(
                "Music"
            ),

            "volume up": lambda: pyautogui.press(
                "volumeup", presses=5
            ),

            "volume down": lambda: pyautogui.press(
                "volumedown", presses=5
            ),

            "mute volume": lambda: pyautogui.press(
                "volumemute"
            ),

            "play music": lambda: pyautogui.press(
                "playpause"
            ),

            "pause music": lambda: pyautogui.press(
                "playpause"
            ),

            "next song": lambda: pyautogui.press(
                "nexttrack"
            ),

            "previous song": lambda: pyautogui.press(
                "prevtrack"
            ),

            "copy": lambda: pyautogui.hotkey(
                "ctrl", "c"
            ),

            "paste": lambda: pyautogui.hotkey(
                "ctrl", "v"
            ),

            "cut": lambda: pyautogui.hotkey(
                "ctrl", "x"
            ),

            "undo": lambda: pyautogui.hotkey(
                "ctrl", "z"
            ),

            "redo": lambda: pyautogui.hotkey(
                "ctrl", "y"
            ),

            "select all": lambda: pyautogui.hotkey(
                "ctrl", "a"
            ),

            "save": lambda: pyautogui.hotkey(
                "ctrl", "s"
            ),

            "refresh": lambda: pyautogui.press(
                "f5"
            ),

            "new tab": lambda: pyautogui.hotkey(
                "ctrl", "t"
            ),

            "close tab": lambda: pyautogui.hotkey(
                "ctrl", "w"
            ),

            "reopen tab": lambda: pyautogui.hotkey(
                "ctrl", "shift", "t"
            ),

            "switch window": lambda: pyautogui.hotkey(
                "alt", "tab"
            ),

            "show desktop": lambda: pyautogui.hotkey(
                "win", "d"
            ),

            "open task view": lambda: pyautogui.hotkey(
                "win", "tab"
            ),

            "open clipboard": lambda: pyautogui.hotkey(
                "win", "v"
            ),

            "open emoji": lambda: pyautogui.hotkey(
                "win", "."
            ),

            "open search": lambda: pyautogui.hotkey(
                "win", "s"
            ),

            "open run": lambda: pyautogui.hotkey(
                "win", "r"
            ),

            "lock screen": self.lock_windows,

        }

        if command in commands:

            try:
                commands[command]()
                self.log("Executed: " + command)

            except Exception as error:
                self.log(
                    "Command error: " + str(error)
                )

            return

        # URL commands
        if command.startswith("search for "):

            query = command.replace(
                "search for ", "", 1
            )

            webbrowser.open(
                "https://www.google.com/search?q="
                + query.replace(" ", "+")
            )

            return

        if command.startswith("open website "):

            website = command.replace(
                "open website ", "", 1
            )

            if not website.startswith("http"):
                website = "https://" + website

            webbrowser.open(website)
            return

        # Application commands
        if command.startswith("open "):

            app_name = command.replace(
                "open ", "", 1
            ).strip()

            self.open_named_application(app_name)
            return

        # Typing
        if command.startswith("type "):

            content = text[5:]

            pyperclip.copy(content)

            pyautogui.hotkey(
                "ctrl", "v"
            )

            return

        self.log(
            "Unknown command: " + command
        )

    # =====================================================
    # APPLICATIONS
    # =====================================================

    def open_named_application(self, name):

        applications = {

            "brave": [
                "brave.exe",
                r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
                r"C:\Program Files (x86)\BraveSoftware\Brave-Browser\Application\brave.exe"
            ],

            "chrome": [
                "chrome.exe",
                r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"
            ],

            "edge": [
                "msedge.exe"
            ],

            "firefox": [
                "firefox.exe"
            ],

            "notepad": [
                "notepad.exe"
            ],

            "calculator": [
                "calc.exe"
            ],

            "vscode": [
                "code"
            ],

            "visual studio code": [
                "code"
            ],

            "blender": [
                "blender.exe"
            ],

            "steam": [
                "steam.exe"
            ],

            "discord": [
                "Discord.exe"
            ],

            "spotify": [
                "Spotify.exe"
            ],

            "explorer": [
                "explorer.exe"
            ],

            "paint": [
                "mspaint.exe"
            ],

            "cmd": [
                "cmd.exe"
            ],

            "terminal": [
                "wt.exe"
            ]
        }

        candidates = applications.get(
            name.lower(), [name]
        )

        for candidate in candidates:

            try:

                subprocess.Popen(
                    [candidate],
                    shell=False
                )

                self.log(
                    "Opened application: " + name
                )

                return

            except Exception:
                continue

        self.log(
            "Could not open application: " + name
        )

    def open_app(self, application):

        try:
            os.startfile(application)
        except Exception:
            subprocess.Popen(
                application,
                shell=True
            )

    def open_folder(self, folder):

        path = os.path.join(
            os.path.expanduser("~"),
            folder
        )

        if os.path.isdir(path):
            os.startfile(path)
        else:
            self.log(
                "Folder not found: " + path
            )

    # =====================================================
    # WINDOWS CONTROL
    # =====================================================

    def lock_windows(self):

        ctypes.windll.user32.LockWorkStation()

    def shutdown_windows(self):

        answer = messagebox.askyesno(
            "Shutdown",
            "Are you sure you want to shut down Windows?"
        )

        if answer:
            subprocess.Popen(
                ["shutdown", "/s", "/t", "0"]
            )

    def restart_windows(self):

        answer = messagebox.askyesno(
            "Restart",
            "Are you sure you want to restart Windows?"
        )

        if answer:
            subprocess.Popen(
                ["shutdown", "/r", "/t", "0"]
            )

    def close_window(self):

        self.stop_listening()
        self.destroy()

    def take_screenshot(self):

        folder = os.path.join(
            BASE_DIR,
            "screenshots"
        )

        os.makedirs(
            folder,
            exist_ok=True
        )

        filename = os.path.join(
            folder,
            datetime.now().strftime(
                "Screenshot_%Y%m%d_%H%M%S.png"
            )
        )

        pyautogui.screenshot().save(filename)

        self.log(
            "Screenshot saved: " + filename
        )

    # =====================================================
    # OCR
    # =====================================================

    def run_ocr(self):

        self.set_page("OCR")

        ctk.CTkLabel(
            self.content,
            text=self.tr("SCREEN OCR"),
            font=("Arial", 25, "bold")
        ).pack(pady=20)

        ctk.CTkLabel(
            self.content,
            text=self.tr("Extract text from your screen using Tesseract OCR."),
            text_color="#8293a8"
        ).pack(pady=5)

        ctk.CTkButton(
            self.content,
            text=self.tr("CAPTURE SCREEN AND READ"),
            command=self.capture_ocr
        ).pack(pady=20)

        self.ocr_output = ctk.CTkTextbox(
            self.content,
            height=280
        )

        self.ocr_output.pack(
            fill="both",
            expand=True,
            pady=10
        )

    def capture_ocr(self):

        try:

            import pytesseract

            # Change this path if Tesseract is installed elsewhere.
            pytesseract.pytesseract.tesseract_cmd = (
                r"C:\Program Files\Tesseract-OCR\tesseract.exe"
            )

            screenshot = pyautogui.screenshot()

            ocr_language = "ara" if self.settings.get("language") == "Arabic" else "eng"
            text = pytesseract.image_to_string(screenshot, lang=ocr_language)

            self.ocr_output.delete(
                "1.0", "end"
            )

            self.ocr_output.insert(
                "end", text
            )

            self.log("OCR completed.")

        except Exception as error:

            messagebox.showerror(
                "OCR Error",
                str(error)
            )

    # =====================================================
    # CUSTOM ACTIONS
    # =====================================================

    def run_custom_action(self, item):

        action = item.get("action", "")
        value = item.get("value", "")

        try:

            if action == "url":

                webbrowser.open(value)

            elif action == "app":

                self.open_named_application(value)

            elif action == "type":

                pyperclip.copy(value)

                pyautogui.hotkey(
                    "ctrl", "v"
                )

            elif action == "hotkey":

                keys = value.split("+")

                pyautogui.hotkey(*keys)

            elif action == "speak":

                self.log(value)

            elif action == "folder":

                os.startfile(value)

            elif action == "command":

                # Commands from custom_commands.json can execute
                # system commands. Only use commands you trust.
                subprocess.Popen(
                    value,
                    shell=True
                )

            else:

                self.log(
                    "Unknown custom action: " + action
                )

        except Exception as error:

            self.log(
                "Custom action error: " + str(error)
            )

    # =====================================================
    # CONSOLE
    # =====================================================

    def clear_console(self):

        self.console.configure(state="normal")

        self.console.delete(
            "1.0", "end"
        )

        self.console.configure(state="disabled")

    # =====================================================
    # COMMANDS PAGE
    # =====================================================

    def show_commands(self):

        self.set_page("Commands")

        command_text = """
VOICE COMMANDS

GENERAL
hello
help
clear
stop listening

APPLICATIONS
open brave
open chrome
open edge
open firefox
open notepad
open calculator
open vscode
open blender
open discord
open steam
open spotify
open paint
open terminal
open task manager
open file explorer
open command prompt
open control panel
open device manager

WEBSITES
open google
open youtube
open github
open website example.com
search for minecraft mods

WINDOWS
lock computer
lock screen
minimize window
maximize window
close window
show desktop
open task view
open settings
open search
open run
open clipboard
open emoji

FILES
open downloads
open desktop
open documents
open pictures
open videos
open music

KEYBOARD
copy
paste
cut
undo
redo
select all
save
refresh
new tab
close tab
reopen tab
switch window
type your text here

MEDIA
volume up
volume down
mute volume
play music
pause music
next song
previous song

SCREEN
take screenshot

OCR
Open the OCR page and click CAPTURE SCREEN AND READ.
"""

        if self.settings.get("language") == "Arabic":
            command_text = """الأوامر الصوتية

عام
مرحبا | hello
مساعدة | help
امسح | clear
توقف عن الاستماع | stop listening

التطبيقات والمواقع
افتح جوجل | open google
افتح يوتيوب | open youtube
افتح جيتهاب | open github
افتح الحاسبة | open calculator
افتح المفكرة | open notepad
افتح مدير المهام | open task manager
افتح مستكشف الملفات | open file explorer

النظام والوسائط
خذ لقطة شاشة | take screenshot
اقفل الحاسوب | lock computer
صوت أعلى | volume up
اخفض الصوت | volume down
اكتم الصوت | mute volume
"""

        textbox = ctk.CTkTextbox(
            self.content,
            font=("Consolas", 13),
            fg_color="#0d1422"
        )

        textbox.pack(
            fill="both",
            expand=True
        )

        textbox.insert(
            "1.0", command_text
        )

    # =====================================================
    # SETTINGS PAGE
    # =====================================================

    def show_settings(self):

        self.set_page("Settings")
        palette = THEMES.get(self.settings.get("theme"), THEMES["Midnight Blue"])
        ctk.CTkLabel(self.content, text=self.tr("Speech & appearance"), font=("Arial", 26, "bold")).pack(anchor="w", padx=26, pady=(12, 14))

        settings_card = ctk.CTkFrame(self.content, fg_color=palette["surface"], corner_radius=14)
        settings_card.pack(fill="x", padx=22, pady=8)
        ctk.CTkLabel(settings_card, text=self.tr("App and speech language"), font=("Arial", 15, "bold")).pack(anchor="w", padx=20, pady=(16, 5))
        self.language_var = ctk.CTkOptionMenu(settings_card, values=list(MODEL_PATHS), command=self.change_language, width=220)
        self.language_var.set(self.settings.get("language", "English"))
        self.language_var.pack(anchor="w", padx=20, pady=5)
        model_exists = os.path.isfile(os.path.join(self.model_path, "am", "final.mdl"))
        ctk.CTkLabel(settings_card, text=self.tr("Installed model" if model_exists else "Model folder not found"), text_color=("#18b982" if model_exists else "#ff7777")).pack(anchor="w", padx=20, pady=(4, 2))
        ctk.CTkLabel(settings_card, text=self.model_path, text_color="#8293a8", wraplength=680).pack(anchor="w", padx=20, pady=(0, 8))
        ctk.CTkButton(settings_card, text=self.tr("OPEN MODELS FOLDER"), command=lambda: os.startfile(MODELS_DIR)).pack(anchor="w", padx=20, pady=(0, 16))

        ctk.CTkLabel(settings_card, text=self.tr("Microphone input"), font=("Arial", 15, "bold")).pack(anchor="w", padx=20, pady=(4, 5))
        microphone_labels = [self.tr(label) for label in self.microphone_options]
        self.microphone_var = ctk.CTkOptionMenu(settings_card, values=microphone_labels, command=self.change_microphone, width=360)
        self.microphone_var.set(self.tr(self.settings.get("microphone", "Default microphone")))
        self.microphone_var.pack(anchor="w", padx=20, pady=(0, 16))

        ctk.CTkLabel(self.content, text=self.tr("Color theme"), font=("Arial", 15, "bold")).pack(anchor="w", padx=28, pady=(18, 4))
        self.theme_var = ctk.CTkOptionMenu(self.content, values=list(THEMES), command=self.change_theme, width=220)
        self.theme_var.set(self.settings.get("theme", "Midnight Blue"))
        self.theme_var.pack(anchor="w", padx=28, pady=5)

    def change_language(self, value):
        if self.listening:
            self.stop_listening()
        self.settings["language"] = value
        self.model_path = MODEL_PATHS.get(value, ENGLISH_MODEL_PATH)
        self.model = None
        self.loaded_model_path = None
        self.recognizer = None

        self.save_settings()
        self.log(f"Speech model changed to {value}: {self.model_path}")
        if hasattr(self, "page_title"):
            self.refresh_language()

    def change_microphone(self, label):
        option_key = next((key for key in self.microphone_options if self.tr(key) == label), None)
        if option_key is None:
            return
        if self.listening:
            self.stop_listening()
        self.settings["microphone"] = option_key
        self.input_device = self.microphone_options[option_key]
        self.save_settings()
        self.log(f"Microphone input set to {option_key}.")
        if getattr(self, "current_page", None) == "Settings":
            self.show_settings()

    def change_theme(self, value):
        if value not in THEMES:
            return
        self.settings["theme"] = value
        palette = THEMES[value]
        self.configure(fg_color=palette["background"])
        self.main.configure(fg_color=palette["background"])
        self.sidebar.configure(fg_color=palette["surface"])
        self.header.configure(fg_color=palette["surface"])
        self.console.configure(fg_color=palette["background"])
        self.save_settings()
        self.log(f"Theme changed to {value}.")
        self.show_settings()

    # =====================================================
    # CUSTOM COMMANDS PAGE
    # =====================================================

    def open_custom_file(self):

        if not os.path.isfile(
            CUSTOM_COMMANDS_FILE
        ):
            create_default_files()

        os.startfile(
            CUSTOM_COMMANDS_FILE
        )

    # =====================================================
    # ABOUT
    # =====================================================

    def show_about(self):

        self.set_page("About")

        ctk.CTkLabel(
            self.content,
            text="BRICKVONO",
            font=("Arial", 35, "bold"),
            text_color="#00aaff"
        ).pack(pady=(70, 10))

        ctk.CTkLabel(
            self.content,
            text=self.tr("Offline Windows Voice Control"),
            font=("Arial", 18)
        ).pack(pady=5)

        ctk.CTkLabel(
            self.content,
            text=f"Version {APP_VERSION}",
            text_color="#8293a8"
        ).pack(pady=5)

        ctk.CTkLabel(
            self.content,
            text="Python + Vosk + CustomTkinter",
            text_color="#8293a8"
        ).pack(pady=5)

    # =====================================================
    # EXIT
    # =====================================================

    def on_close(self):

        self.stop_listening()
        self.destroy()


# =========================================================
# START
# =========================================================

if __name__ == "__main__":

    app = BrickVono()
    app.mainloop()

