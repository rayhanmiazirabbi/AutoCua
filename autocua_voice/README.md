# AutoCua Voice

Speak, and AutoCua does it. Speech recognition and the voice check run on this computer, and no sound is saved or sent. The
text of a task goes to the agent's model provider, as with any agent's run. Windows only.

The easy way is the **Voice** page of AutoCua Control (`autocua_desktop`): it installs all of this, has you enroll, starts and ends
Voice, and has the settings. They are in `AutoCua_data/voice/settings.json` and count here as well, unless an option says
otherwise. By hand:

```
pip install sounddevice numpy sherpa-onnx psutil python-dotenv
python -m autocua_voice setup       # once: fetches TinyASR with its models (75 MB) and builds it, and the speaker model (28 MB); needs git and Rust
python -m autocua_voice mics        # the microphones; `level` tells how loud the chosen one is
python -m autocua_voice enroll      # if only your voice shall count: read eight sentences, so that it knows your voice
python -m autocua_voice             # listen for the shortcut
```

- Hold **Ctrl+Shift+Space**, speak, let go. Or tap it and speak: it ends when you have finished. Esc cancels.
- `--shortcut Ctrl+Alt+F9` takes another one, `--mic Camo` another microphone (a part of its name).
- The microphone is open only while it listens, unless the wake word is on.
- Presses made by programs do not count, so agents that use SendInput cannot start it. Some remote desktops press keys that
  way too: `--accept-programs` takes them, and then agents' presses also. Input from a driver (Interception) looks like a real
  keyboard and is not told apart.
- `python -m autocua_voice file speech.wav` gives the text of a 16 kHz mono file.

## What you can say

| | |
|---|---|
| "Stop", "stop all agents" | Everything stops, as with Ctrl+Alt+F12. From **any** voice, and without the server. Resume at the icon by the clock: voice cannot |
| "Status" | What is at work |
| "Cancel" | Ends the agent that voice started |
| "Open Chrome" | Opens a program of the Start menu, when it is clear which |
| your own commands | What you chose for them, see below |
| anything else | An agent does it, if a model is set. Its result is shown at the end |

- Until a voice is enrolled any voice counts, for all of this. With the wake word that is anyone in the room, or a television.
- Without a model (`--model ""`), or without a key for it, there are only commands.
- `--ask-first always` asks before every agent. Otherwise a task with a word like send, delete, buy, publish or install is asked about first: Enter. That goes by a list of words, so it can
  miss another way to say it. The agent is also told not to do such things unasked, which is no guarantee. AutoCua's rules
  (`safety/rules.json`) hold as for every agent.
- Agents need the AutoCua server to run, with `/control/run_start` (a server from before voice does not have it), and a provider's
  key in its `.env`. `--home FOLDER` names the server's folder, `--provider`, `--model` and `--mode` choose the agent. One agent
  works at a time.

## Languages

`--language auto` (the default) recognizes English and Bengali. Each has its own model, and TinyASR's language detection (tinylid) says
for each phrase which one was spoken, so you can change between them. `en`, `bn`, `ru` or `uk` recognize that one only.

- It costs more than one language does: both models listen until it is sure, some 2.5 seconds into a phrase.
- Where it is not clear, the language you spoke last counts. A short command counts in either.
- Stop, cancel and status work in Bengali, too (থামো, বাতিল করো, স্ট্যাটাস). Opening programs by name needs their English names.
- An agent's task that is not in English is always asked about first, for the list of risky words is English.
- An installation from before Bengali: `python -m autocua_voice setup --models`, or the button on the Voice page. Until then `auto` is English.

## Your own commands

On the Voice page, or as `commands` in `settings.json`: `{"say": "search for *, look up *", "do": "open", "what": "https://www.google.com/search?q=*", "ask": false}`

- `do` is `open` (a program, file, folder or web address), `keys` (`Ctrl+Shift+T`, `Volume Up`), `type` (a text), `run` (a command line),
  `agent` (a task) or `dictate` (starts dictation, which stays open as after a tap; `what` is `""`). `ask` asks before it is done.
- `*` stands for any words. They can go into a text, a task or a web address, never into a command line.
- Something that is only similar to a command is asked about: "Did you mean". Stop cannot be given another meaning.

## Wake word

`--wake`, and `--wake-word "hey computer"`: say it and then what to do, in one go. The microphone is then open all the time. The sound is
recognized on this computer, at under a tenth of one processor core, and not kept. Common words are heard best; "AutoCua" is often misheard.

## Dictation

Hold **Ctrl+Alt+D** and speak: it is typed where the cursor is, and Esc cancels. Or tap it: then it **stays open** and types phrase after
phrase, until you say "stop listening", press Esc or press the shortcut again. What was said till then stays. It works for any voice,
without a model.

| Say it alone, or as a sentence of its own | |
|---|---|
| "Send" | Presses Enter |
| "Undo", "scratch that" | Takes the last phrase or change back, and the one before |
| "Clear" | Takes back all that was dictated since it was opened or sent |
| "New line", "new paragraph" | Shift+Enter, which sends nothing in a chat |
| "Copy that" | Copies all that was dictated |
| "Stop", "stop listening" | Ends the dictation |

| "Fix that", "make it formal", "make it friendly", "make it shorter", "translate to English", "translate to Bengali" | A model rewrites it, see below |

- All of these can be changed, removed and added to, on the Voice page or as `dictate_words` in `settings.json`:
  `{"say": "next field, tab", "do": "keys", "what": "Tab"}`. `do` is send, undo, clear, line, paragraph, copy, close, keys, type or rewrite.
- Undo and clear take back only what was typed in the window in front, and nothing once you have typed or clicked yourself: the cursor
  could be anywhere then.
- While dictating, "stop" ends the dictation. "Stop all agents" stops the agents.
- `--dictate-close 30` ends it after 30 seconds without speech (3, 10, 30, 60, 300, or never).

- `--dictate-when release` types each phrase when it is over, `live` while you speak, and corrects words that were misheard.
- `--dictate-enter` presses Enter when it ends, `--dictate-copy` copies the text too, `--no-dictate-space` leaves out the space after it.
- `--dictate-shortcut` takes other keys, `""` turns it off.
- Windows does not let it type into programs that run as administrator, unless Voice does, too.

## Glow

`--glow slight`, `strong` or `off`: the edges of the screen light up while it listens, and how loud you are travels along them. Blue is a
command, green a dictation, orange a question. No click reaches it and screenshots do not show it. While a dictation waits, the box
with the text goes away and the glow stays. Without Windows' animation effects it does not move.

## Sounds

Two rising notes when it begins to listen, two falling ones when it stops: for commands, dictation and the wake word. `--no-sounds`
turns them off.

### Names, signs and corrections

- `dictate_names`, "Names and special words": `{"write": "AutoCua", "say": "auto cua, otto qua"}`. The recognizer listens for them, which helps
  with some and not with all. What it still hears wrongly goes into `say`, and is replaced. It counts for commands, too.
- `dictate_signs`: "comma", "question mark", "open bracket", "smiley emoji" and others become signs. "The word comma" stays a word.
- "Replace Tom with Jim", "change five to six", "delete the last two words", "delete the last sentence", "capitalize that". Also "ঢাকার
  বদলে খুলনা লেখো", "শেষ শব্দটা মুছে দাও". Only in what was dictated since you last clicked, typed or sent. Where the words are not in
  it, the sentence is typed as any other. `--no-dictate-edits` turns it off.

### Texts with blanks

A word whose `do` is `type` can have `{blanks}`: `Hi {name}, your order of {date} is ready.` Voice types up to the blank, asks for it, and
goes on with what you say. `{date}`, `{time}` and `{clipboard}` fill themselves.

### A model rewrites it

"Fix that" and the like send what you dictated since the last send, as text, to the provider and model chosen for agents, through the AutoCua server.
"Undo" brings the old text back. `--dictate-polish fix` (formal, friendly, shorter, english, bengali) does it before each text is
sent. When that fails, nothing is sent; say "send" again to send it as it is. With `rewrite`, `what` can also be your own instructions.

### Programs

`dictate_programs`: what is different in some of them, by the name of the program's file:
`{"app": "outlook, olk", "send": "Ctrl+Enter", "line": "Enter", "when": "live", "polish": "formal"}`. What is empty is as everywhere.

### What you dictated

`--history day` (off, week, month): the texts are kept in `AutoCua_data/voice/history.json`, to have one again that got lost. It is a plain
file on this computer and has whatever you dictated, private things too. `off` deletes it. The Voice page lists, copies and deletes them.

## Answers aloud

When an agent has finished, one of Windows' voices says its answer, and is quiet as soon as you speak to Voice. `--no-aloud` turns it off.
Windows has a voice for Bengali only when you add one; without it, it says that there is an answer.

## Only your voice

Once a voice is enrolled, each utterance is compared with it. One that does not sound like you is shown with a question: Enter
uses it, Esc or eight seconds without an answer drop it.

- `--strictness` relaxed, normal or strict: how much a voice must be like yours.
- Enroll with the microphone you will use. `forget` deletes the voice. What is saved, in `AutoCua_data/voice/my_voice.json`, is
  numbers that describe your voice and no sound. Treat that file as personal.
- It is a filter and **not a lock**: a recording or a copy of your voice can pass.
- Speech under 1.5 s ("stop") is turned away more often. Someone else's few words, up to some 1.6 s, within your own longer
  utterance can go unnoticed.
- Measured on LibriSpeech, 20 readers with 7 sentences enrolled: 137 of 140 of their own utterances were taken, and none of 80 by
  others. Those are clean recordings: a real room does worse.

The model is CAM++ (3D-Speaker, trained on VoxCeleb), run by [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx).

## TinyASR's license

[TinyASR](https://github.com/dkaraush/tinyasr) is GPL-3.0 and AutoCua is MIT. It is therefore not in this repository or in
AutoCua's packages: setup fetches one fixed version into `AutoCua_data/voice`, checks the models' SHA-256 and builds it there.
The models are en-ru-uk (English, Russian, Ukrainian), bn (Bengali) and tinylid.

Tests: `python -m pytest tests/voice`, and `tests/voice/server_check.py` against a real server in a folder of its own.
