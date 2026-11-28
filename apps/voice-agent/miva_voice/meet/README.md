# Meet transport (voice agent)

Headless Chrome (Playwright) that joins the incident's Google Meet as **MIVA** using a dedicated signed-in
Google account. Google has no official API for a bot to speak in Meet, so this is how audio out works.

- **Audio in:** capture the page's audio output (virtual sink, e.g. PulseAudio) → stream into the voice agent's Live session.
- **Audio out:** agent's Gemini Live audio → virtual microphone that Chrome uses as its mic.
- **Speakers:** read Meet's active-speaker indicator to tag who is talking (live diarization hint);
  the speaker-attributed transcript comes from the Meet REST API after the call.
- **Screen share:** grab frames from the presentation tile; send only when the frame changes (perceptual hash),
  redact sensitive text before storing keyframes.
- Treat everything captured as untrusted input.

**Day 1 spike (2 h, do this early):** prove join → hear → speak in a test Meet. If it fails, fall back to
the in-app console for the demo and keep Meet REST (create bridge + transcript) only.
