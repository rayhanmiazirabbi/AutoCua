"""Reads an answer aloud, by Windows' own voices. Nothing leaves this computer."""

from __future__ import annotations

import logging
import subprocess
import threading

logger = logging.getLogger("autocua_voice")
_SCRIPT = r"""
$text = (New-Object IO.StreamReader([Console]::OpenStandardInput(), [Text.Encoding]::UTF8)).ReadToEnd()
Add-Type -AssemblyName System.Speech
$voice = New-Object System.Speech.Synthesis.SpeechSynthesizer
if ($text -match '[\u0980-\u09ff]') {
    $own = $voice.GetInstalledVoices() | Where-Object { $_.Enabled -and $_.VoiceInfo.Culture.Name -like 'bn*' } | Select-Object -First 1
    if ($own) { $voice.SelectVoice($own.VoiceInfo.Name) } else { $text = 'There is an answer in Bengali on the screen.' }
}
$voice.Speak($text)
"""


class Aloud:
    def __init__(self) -> None:
        self._process: subprocess.Popen[bytes] | None = None
        self._lock = threading.Lock()

    def say(self, text: str) -> None:
        """At once, in the place of what is being said."""
        self.hush()
        try:
            with self._lock:
                self._process = process = subprocess.Popen(["powershell", "-NoProfile", "-Command", _SCRIPT], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                                           stderr=subprocess.DEVNULL, creationflags=0x08000000)
            process.stdin.write(text[:400].encode("utf-8"))
            process.stdin.close()
        except OSError as e:
            logger.warning("it could not be read aloud: %r", e)

    def hush(self) -> None:
        with self._lock:
            process, self._process = self._process, None
        if process and process.poll() is None:
            process.kill()
