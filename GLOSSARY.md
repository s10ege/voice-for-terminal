# /voice for terminal

Speak on an iPhone and read the words in the terminal on your computer: voice input for terminals and AI coding agents.

## Language

**Dictation**:
One press-speak-send cycle on the phone, which ends as exactly one paste on the computer.
_Avoid_: Recording, session, request

**Clip**:
The audio of one **Dictation**.
_Avoid_: Recording, audio file, upload

**Recording**:
The phase of a **Dictation** in which the phone listens, before it sends the **Clip**.
_Avoid_: Listening

**Transcript**:
The text made from a **Clip**, which is pasted where the cursor is. If it is a saved snippet's trigger phrase, the snippet's text is pasted instead.
_Avoid_: Transcription, result, output

**Receiver**:
The program on the computer that takes a **Clip**, makes its **Transcript** and pastes it.
_Avoid_: Server, laptop, daemon, backend

**Pairing**:
Linking a phone to a **Receiver** by scanning the QR code the **Receiver** shows.
_Avoid_: Setup, connecting, login

**Trigger**:
What starts a **Dictation**: the Action Button, a Lock Screen control or widget, the in-app button, or a nudge sent from the computer.
_Avoid_: Shortcut, hotkey, activation
