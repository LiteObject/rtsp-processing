# import pyttsx3
# engine = pyttsx3.init()
# engine.setProperty('rate', 350)  # Increase speed
# engine.setProperty('volume', 1.0)  # Max volume
# engine.say("Hello, this is a test.")
# engine.runAndWait()

import sys
import os
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.tts_service import TTSService

tts = TTSService()

# Auto-select best engine
audio_file = tts.generate("Hello World", speed=2.0)

# Specify engine explicitly
audio_file = tts.generate("Hello World", method="pyttsx3", speed=1.5)
audio_file = tts.generate("Hello World", method="gtts", speed=2.0)

# Test all available engines
tts.test_all_engines()
