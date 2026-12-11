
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
APP_VERSION = "9.0"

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

# Choose your model manually:
MODEL_PATH = ENGLISH_MODEL_PATH

# To use Arabic, change to:
# MODEL_PATH = ARABIC_MODEL_PATH

SAMPLE_RATE = 16000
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

        self.configure(fg_color="#080b12")

        self.audio_queue = queue.Queue()
        self.listening = False
        self.model = None
        self.recognizer = None
        self.stream = None

        self.custom_commands = []
        self.settings = self.load_settings()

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
                "voice_enabled": True,
                "continuous_listening": True
            }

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
            fg_color="#0d1422",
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

        ctk.CTkLabel(
            self.sidebar,
            text="VOICE CONTROL V9",
            font=("Arial", 11),
            text_color="#718096"
        ).pack(pady=(0, 30))

        self.nav_button("Home", self.show_home)
        self.nav_button("Commands", self.show_commands)
        self.nav_button("Settings", self.show_settings)
        self.nav_button("Custom Commands", self.open_custom_file)
        self.nav_button("OCR", self.run_ocr)
        self.nav_button("About", self.show_about)

        self.main = ctk.CTkFrame(
            self,
            fg_color="#080b12",
            corner_radius=0
        )
        self.main.pack(
            side="right",
            fill="both",
            expand=True
        )

        self.header = ctk.CTkFrame(
            self.main,
            fg_color="#0d1422",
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

        self.status_label = ctk.CTkLabel(
            self.header,
            text="● OFFLINE",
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
            fg_color="#05080d",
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
            text=title,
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

    def clear_content(self):

        for widget in self.content.winfo_children():
            widget.destroy()

    def set_page(self, title):

        self.page_title.configure(text=title)
        self.clear_content()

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

        ctk.CTkLabel(
            self.content,
            text="Welcome to BRICKVONO",
            font=("Arial", 30, "bold")
        ).pack(pady=(30, 5))

        ctk.CTkLabel(
            self.content,
            text="Offline Windows Voice Assistant",
            text_color="#718096",
            font=("Arial", 14)
        ).pack(pady=(0, 30))

        model_valid = os.path.isfile(
            os.path.join(MODEL_PATH, "am", "final.mdl")
        )

        ctk.CTkLabel(
            self.content,
            text=(
                "MODEL READY"
                if model_valid
                else "MODEL PATH INVALID"
            ),
            text_color=(
                "#00ff88"
                if model_valid
                else "#ff4444"
            ),
            font=("Arial", 15, "bold")
        ).pack(pady=10)

        ctk.CTkLabel(
            self.content,
            text=MODEL_PATH,
            wraplength=650,
            text_color="#8293a8"
        ).pack(pady=5)

        self.start_button = ctk.CTkButton(
            self.content,
            text="START LISTENING",
            height=55,
            width=250,
            font=("Arial", 16, "bold"),
            fg_color="#0077cc",
            hover_color="#005599",
            command=self.start_listening
        )
        self.start_button.pack(pady=20)

        ctk.CTkButton(
            self.content,
            text="STOP LISTENING",
            height=45,
            width=250,
            fg_color="#8b2222",
            hover_color="#aa3333",
            command=self.stop_listening
        ).pack(pady=5)

        self.recognized_label = ctk.CTkLabel(
            self.content,
            text="Waiting for speech...",
            font=("Arial", 17),
            text_color="#00aaff",
            wraplength=650
        )
        self.recognized_label.pack(pady=25)

    # =====================================================
    # VOSK MODEL
    # =====================================================

    def prepare_voice_engine(self):

        try:

            model_file = os.path.join(
                MODEL_PATH,
                "am",
                "final.mdl"
            )

            if not os.path.isfile(model_file):
                raise FileNotFoundError(
                    "Invalid Vosk model path:\n"
                    + MODEL_PATH
                )

            self.log(
                "Loading Vosk model: " + MODEL_PATH
            )

            self.model = Model(MODEL_PATH)

            self.recognizer = KaldiRecognizer(
                self.model,
                SAMPLE_RATE
            )

            self.after(
                0,
                self.start_microphone_stream
            )

        except Exception as error:

            self.listening = False

            self.after(
                0,
                lambda e=str(error): self.handle_audio_error(e)
            )

    def handle_audio_error(self, error):

        self.status_label.configure(
            text="● ERROR",
            text_color="#ff4444"
        )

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
            self.audio_queue.put(
                bytes(indata)
            )

    def start_listening(self):

        if self.listening:
            return

        self.listening = True

        self.start_button.configure(
            state="disabled"
        )

        self.status_label.configure(
            text="● LOADING",
            text_color="#ffaa00"
        )

        self.log("Starting voice engine...")

        self.microphone_thread = threading.Thread(
            target=self.prepare_voice_engine,
            daemon=True
        )

        self.microphone_thread.start()

    def start_microphone_stream(self):

        try:

            self.stream = sd.RawInputStream(
                samplerate=SAMPLE_RATE,
                blocksize=8000,
                dtype="int16",
                channels=1,
                callback=self.audio_callback
            )

            self.stream.start()

            self.status_label.configure(
                text="● LISTENING",
                text_color="#00ff88"
            )

            self.log("Microphone started.")

            threading.Thread(
                target=self.recognition_loop,
                daemon=True
            ).start()

        except Exception as error:

            self.listening = False
            self.handle_audio_error(str(error))

    def stop_listening(self):

        self.listening = False

        if self.stream:
            try:
                self.stream.stop()
                self.stream.close()
            except Exception:
                pass

            self.stream = None

        self.status_label.configure(
            text="● OFFLINE",
            text_color="#ffaa00"
        )

        if hasattr(self, "start_button"):
            self.start_button.configure(
                state="normal"
            )

        self.log("Listening stopped.")

    # =====================================================
    # SPEECH RECOGNITION
    # =====================================================

    def recognition_loop(self):

        while self.listening:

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

            except queue.Empty:
                continue

            except Exception as error:
                self.log(
                    "Recognition error: " + str(error)
                )

    def on_speech(self, text):

        self.last_command = text

        self.recognized_label.configure(
            text="You said: " + text
        )

        self.log("Recognized: " + text)

        self.execute_command(text)

    # =====================================================
    # COMMAND SYSTEM
    # =====================================================

    def normalize(self, text):

        return re.sub(
            r"\s+",
            " ",
            text.lower().strip()
        )

    def execute_command(self, text):

        command = self.normalize(text)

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
            text="SCREEN OCR",
            font=("Arial", 25, "bold")
        ).pack(pady=20)

        ctk.CTkLabel(
            self.content,
            text="Extract text from your screen using Tesseract OCR.",
            text_color="#8293a8"
        ).pack(pady=5)

        ctk.CTkButton(
            self.content,
            text="CAPTURE SCREEN AND READ",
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

            text = pytesseract.image_to_string(
                screenshot
            )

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

        ctk.CTkLabel(
            self.content,
            text="VOICE SETTINGS",
            font=("Arial", 24, "bold")
        ).pack(pady=20)

        ctk.CTkLabel(
            self.content,
            text="Current model path:",
            font=("Arial", 14)
        ).pack(pady=5)

        ctk.CTkLabel(
            self.content,
            text=MODEL_PATH,
            text_color="#00aaff",
            wraplength=650
        ).pack(pady=5)

        ctk.CTkButton(
            self.content,
            text="OPEN MODEL FOLDER",
            command=lambda: os.startfile(
                os.path.dirname(MODEL_PATH)
            )
        ).pack(pady=15)

        ctk.CTkLabel(
            self.content,
            text="Interface language",
            font=("Arial", 14)
        ).pack(pady=(20, 5))

        self.language_var = ctk.CTkOptionMenu(
            self.content,
            values=["English", "Arabic"],
            command=self.change_language
        )

        self.language_var.set(
            self.settings.get(
                "language", "English"
            )
        )

        self.language_var.pack(pady=5)

        ctk.CTkLabel(
            self.content,
            text=(
                "The interface language does not change "
                "the Vosk model. Change MODEL_PATH manually "
                "at the top of main.py."
            ),
            text_color="#8293a8",
            wraplength=600
        ).pack(pady=20)

        ctk.CTkButton(
            self.content,
            text="SAVE SETTINGS",
            command=self.save_settings
        ).pack(pady=10)

    def change_language(self, value):

        self.settings["language"] = value

        self.save_settings()

        self.log(
            "Interface language setting: " + value
        )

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
            text="Offline Windows Voice Control",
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
