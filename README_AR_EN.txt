BRICKVONO VOICE CONTROL V7
==========================

English
-------
1. Install Python 3.10+.
2. Open CMD in this folder.
3. Install dependencies:
      python -m pip install -r requirements.txt
4. Download and extract the English Vosk model beside voice_control.py:
      https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip
   The extracted folder must be named:
      vosk-model-small-en-us-0.15
5. Run:
      python voice_control.py
   Or double-click run.bat.

Arabic
------
1. Download the Arabic Vosk model:
      https://alphacephei.com/vosk/models/vosk-model-ar-mgb2-0.4.zip
2. Extract it beside voice_control.py. The folder must be named:
      vosk-model-ar-mgb2-0.4
3. Start the app, select العربية in the Language selector.
4. The app loads the Arabic model and then listens in Arabic.

Note: English and Arabic speech recognition use separate Vosk models.
Choose the language matching the language you are speaking. Arabic recognition
quality depends on the model and accent. Moroccan Darija may not be recognized
as accurately as standard Arabic because this is a general Arabic model.

Wake phrase
-----------
Say one of these phrases first:
  Vono listen
  Vono listen to me
  Hey Vono
  فونو استمع
  فونو اسمعني

After the wake phrase, speak your command within 12 seconds.
Example:
  "Vono listen" ... "open Brave"
  "Vono listen, search Minecraft shaders"
  "فونو استمع" ... "افتح يوتيوب"

Custom commands
---------------
Click ADD COMMAND and enter a phrase plus an action.
Examples:
  Phrase: open my coding setup
  Action: open vscode

  Phrase: search for shaders
  Action: search minecraft shaders

Commands are stored in custom_commands.json.

OCR
---
Install Tesseract OCR for Windows separately. The default path in the script is:
  C:\Program Files\Tesseract-OCR\tesseract.exe
For Arabic OCR, install Arabic traineddata and change OCR_LANG = "ara".

Important
---------
- The ZIP contains the program source and setup files, not the Vosk model archives.
  The model archives are large and must be downloaded separately.
- Voice commands are offline after the correct model is installed. Web searches
  and opening websites require an internet connection.
- pyttsx3 is optional. If installed, the helper says a short acknowledgement
  after hearing its wake phrase. A suitable system voice must be installed.
