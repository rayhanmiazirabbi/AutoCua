# AutoCua Voice

Speak, and see what was heard. Speech recognition runs on this computer; no sound is saved or sent. This is the first step
of a voice agent: the text is shown and printed, and **nothing is done with it yet**. Windows only.

```
pip install sounddevice numpy
python -m autocua_voice setup       # once: fetches TinyASR (35 MB) and builds it; needs git and Rust
python -m autocua_voice mics        # the microphones
python -m autocua_voice             # listen for the shortcut
```

- Hold **Ctrl+Shift+Space**, speak, let go. Or tap it and speak: it ends when you have finished. Esc cancels.
- `--shortcut Ctrl+Alt+F9` takes another one, `--mic Camo` another microphone (a part of its name).
- The microphone is open only while it listens.
- Presses made by programs do not count, so agents that use SendInput cannot start it. Some remote desktops press keys that
  way too: `--accept-programs` takes them, and then agents' presses also. Input from a driver (Interception) looks like a real
  keyboard and is not told apart.
- `python -m autocua_voice file speech.wav` gives the text of a 16 kHz mono file.

[TinyASR](https://github.com/dkaraush/tinyasr) is GPL-3.0 and AutoCua is MIT. It is therefore not in this repository or in
AutoCua's packages: setup fetches one fixed version into `AutoCua_data/voice`, checks the models' SHA-256 and builds it there.
The model knows English, Russian and Ukrainian (`--language`).

Tests: `python -m pytest tests/voice`
