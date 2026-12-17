# Sample Clip

The bundled sample Clip: the speed command (`voice-for-terminal-speed`) times it, and the tests send it to a Receiver.

## `sample_dictation.wav`

- **Spoken text:** `"Testing local dictation, one, two, three."`
- **Format:** 16 kHz, mono, signed 16-bit PCM WAV (`~5.67 s`: `0.25 s` leading silence, speech, and `2.5 s` trailing silence). The AAC round-trip test explicitly uses a 2.0 s trailing-silence threshold to stop before EOF rather than the default threshold.
- **Provenance & license:** Synthesized locally using [Piper TTS](https://github.com/rhasspy/piper) (MIT License) with the `en_US-ljspeech-medium` voice model from `rhasspy/piper-voices` (MIT License, trained from scratch on the Public Domain [LJ Speech Dataset](https://keithito.com/LJ-Speech-Dataset/)), then padded and resampled to 16 kHz mono with `ffmpeg`.
