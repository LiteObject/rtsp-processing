"""
Text-to-Speech Service with pyttsx3 and gTTS

This module provides a unified interface for two TTS engines:
- pyttsx3 (Windows SAPI, cross-platform, offline)
- gTTS (Google Text-to-Speech, requires internet)

Usage:
    tts = TTSService()
    audio_file = tts.generate("Hello World", method="pyttsx3", speed=2.0)
    audio_file = tts.generate("Hello World", method="gtts", speed=2.0)
"""

import os
import platform
import tempfile
import time
import logging
from typing import Optional, Union
from enum import Enum
from abc import ABC, abstractmethod

# Set up logging
logger = logging.getLogger(__name__)


class TTSMethod(Enum):
    """Available TTS methods."""
    PYTTSX3 = "pyttsx3"
    GTTS = "gtts"
    AUTO = "auto"  # Automatically choose best available


class TTSEngine(ABC):
    """Abstract base class for TTS engines."""

    @abstractmethod
    def generate_audio(self, text: str, speed: float = 1.0, **kwargs) -> Optional[str]:
        """Generate audio file and return path."""

    @abstractmethod
    def is_available(self) -> bool:
        """Check if this TTS engine is available."""


class PyttsxEngine(TTSEngine):
    """pyttsx3 TTS engine (Windows SAPI, cross-platform)."""

    def __init__(self):
        self.engine = None
        try:
            import pyttsx3
            self.engine = pyttsx3.init()
        except ImportError:
            logger.warning(
                "pyttsx3 not available. Install with: pip install pyttsx3")
        except RuntimeError as e:
            logger.warning("pyttsx3 initialization failed: %s", e)
        except OSError as e:
            logger.warning("pyttsx3 initialization failed: %s", e)

    def is_available(self) -> bool:
        return self.engine is not None

    def generate_audio(
            self,
            text: str,
            speed: float = 1.0,
            voice_id: int = 0,
            **kwargs
    ) -> Optional[str]:
        """Generate audio file using pyttsx3."""
        if not self.is_available():
            return None

        try:
            # Configure engine
            self.engine.setProperty('rate', int(200 * speed))  # Base 200 WPM
            self.engine.setProperty('volume', kwargs.get('volume', 1.0))

            # Set voice if available
            voices = self.engine.getProperty('voices')
            if voices and len(voices) > voice_id:
                self.engine.setProperty('voice', voices[voice_id].id)

            # Generate audio file
            temp_file = tempfile.mktemp(suffix='.wav')
            self.engine.save_to_file(text, temp_file)
            self.engine.runAndWait()

            if os.path.exists(temp_file):
                return temp_file
            else:
                logger.error("pyttsx3 failed to generate audio file")
                return None

        except (OSError, RuntimeError) as e:
            logger.error("pyttsx3 error: %s", e)
            return None

    def get_voices(self) -> list:
        """Get available voices."""
        if not self.is_available():
            return []

        try:
            voices = self.engine.getProperty('voices')
            return [{"id": i, "name": voice.name, "languages": getattr(voice, 'languages', [])}
                    for i, voice in enumerate(voices)] if voices else []
        except (AttributeError, OSError):
            return []


class GTTSEngine(TTSEngine):
    """Google Text-to-Speech engine."""

    def __init__(self):
        try:
            import gtts
            self._gtts = gtts
            self._available = True
        except ImportError:
            logger.warning(
                "gTTS not available. Install with: pip install gtts")
            self._available = False

    def is_available(self) -> bool:
        return self._available

    def generate_audio(
            self,
            text: str,
            speed: float = 1.0,
            lang: str = 'en',
            **kwargs
    ) -> Optional[str]:
        """Generate audio file using gTTS."""
        if not self.is_available():
            return None

        try:
            # Generate TTS
            tts = self._gtts.gTTS(text=text, lang=lang, slow=False)
            temp_file = tempfile.mktemp(suffix='.mp3')
            tts.save(temp_file)

            # Adjust speed if needed
            if speed != 1.0:
                temp_file = self._adjust_speed_with_pydub(temp_file, speed)

            return temp_file

        except (ValueError, OSError, RuntimeError) as e:
            logger.error("gTTS error: %s", e)
            return None

    def _adjust_speed_with_pydub(self, audio_file: str, speed: float) -> str:
        """Adjust audio speed using pydub."""
        try:
            from pydub import AudioSegment
            audio = AudioSegment.from_mp3(audio_file)
            fast_audio = audio.speedup(playback_speed=speed)

            new_file = tempfile.mktemp(suffix='.mp3')
            fast_audio.export(new_file, format="mp3")

            # Clean up original file
            os.remove(audio_file)
            return new_file
        except ImportError:
            logger.warning(
                "pydub not available for speed adjustment. Install with: pip install pydub")
            return audio_file
        except (OSError, RuntimeError, ValueError) as e:
            logger.error("Speed adjustment failed: %s", e)
            return audio_file


class TTSService:
    """Unified TTS service with pyttsx3 and gTTS engines."""

    def __init__(self):
        """Initialize TTS service with available engines."""
        self.engines = {
            TTSMethod.PYTTSX3: PyttsxEngine(),
            TTSMethod.GTTS: GTTSEngine(),
        }

        # Log available engines
        available = [method.value for method,
                     engine in self.engines.items() if engine.is_available()]
        logger.info("Available TTS engines: %s", available)

    def get_available_methods(self) -> list:
        """Get list of available TTS methods."""
        return [method for method, engine in self.engines.items() if engine.is_available()]

    def get_best_method(self) -> Optional[TTSMethod]:
        """Get the best available TTS method for current platform."""
        system = platform.system().lower()

        # Priority order based on platform and quality
        if system == "windows":
            priorities = [TTSMethod.PYTTSX3, TTSMethod.GTTS]
        else:  # Linux, macOS
            priorities = [TTSMethod.GTTS, TTSMethod.PYTTSX3]

        for method in priorities:
            if method in self.engines and self.engines[method].is_available():
                return method

        # Fallback to first available
        available = self.get_available_methods()
        return available[0] if available else None

    def generate(self, text: str, method: Union[TTSMethod, str] = TTSMethod.AUTO,
                 speed: float = 1.0, **kwargs) -> Optional[str]:
        """
        Generate TTS audio file.

        Args:
            text: Text to convert to speech
            method: TTS method to use (auto = best available)
            speed: Speech rate (0.25 to 4.0, 1.0 = normal)
            **kwargs: Engine-specific parameters

        Returns:
            Path to generated audio file or None if failed
        """
        if isinstance(method, str):
            try:
                method = TTSMethod(method)
            except ValueError:
                logger.error("Unknown TTS method: %s", method)
                return None

        if method == TTSMethod.AUTO:
            best_method = self.get_best_method()
            if not best_method:
                logger.error("No TTS engines available")
                return None
            method = best_method

        engine = self.engines.get(method)
        if not engine or not engine.is_available():
            logger.error("TTS engine %s not available", method.value)
            return None

        logger.info("Generating TTS using %s at %sx speed",
                    method.value, speed)
        start_time = time.time()

        result = engine.generate_audio(text, speed, **kwargs)

        if result:
            generation_time = (time.time() - start_time) * 1000
            logger.info("TTS generated in %.1fms: %s", generation_time, result)
        else:
            logger.error("TTS generation failed with %s", method.value)

        return result

    def test_all_engines(self, text: str = "Testing TTS engine", speed: float = 1.5):
        """Test all available TTS engines."""
        print(
            f"\n🧪 Testing all TTS engines with: '{text}' at {speed}x speed\n")

        for method in self.get_available_methods():
            print(f"🔊 Testing {method.value}...")
            start_time = time.time()

            try:
                # Test file generation
                audio_file = self.generate(text, method, speed)
                generation_time = (time.time() - start_time) * 1000

                if audio_file:
                    file_size = os.path.getsize(
                        audio_file) if os.path.exists(audio_file) else 0
                    print(
                        f"  ✅ Generated in {generation_time:.1f}ms, size: {file_size} bytes")
                    print(f"  📁 File: {audio_file}")

                    # Clean up
                    try:
                        os.remove(audio_file)
                    except OSError:
                        pass
                else:
                    print("  ❌ Failed to generate audio")

            except (OSError, RuntimeError, ValueError) as e:
                print(f"  ❌ Error: {e}")

            print()


def main():
    """Example usage and testing."""
    # Initialize TTS service
    tts = TTSService()

    # Show available methods
    print("Available TTS methods:", [
          m.value for m in tts.get_available_methods()])
    best_method = tts.get_best_method()
    print("Best method for this platform:",
          best_method.value if best_method else "None")

    # Test message
    message = "Hello! This is a test of the text-to-speech service."

    # Generate with auto-detection
    print(f"\n🎵 Generating TTS: '{message}'")
    audio_file = tts.generate(message, speed=2.0)

    if audio_file:
        print(f"✅ Generated: {audio_file}")
    else:
        print("❌ TTS generation failed")

    # Test all engines
    tts.test_all_engines()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO,
                        format='%(asctime)s - %(levelname)s - %(message)s')
    main()
