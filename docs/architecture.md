# Architecture

No server. The app is one process, plus a small one that starts it again after a crash and a small one that watches the
shortcut keys. Each part can be read on its own.

| Part | File | Job |
|---|---|---|
| App | `app.py` | builds everything and connects it |
| Client | `core/llm.py` | streamed chat with failover |
| Agent | `core/agent.py` | the loop: model, tools, model, until it answers |
| Gate | `core/gate.py` | decides whether a tool call runs |
| Tools | `skills/registry.py` | the list of what the model can do |
| Voice | `voice/session.py` | ties ears, recognition and speech to the conversation |
| Voice control | `control/service.py` | commands for the window you are in; [voice-control.md](voice-control.md) |
| Panel | `ui/panel.py`, `ui/conversation.py` | what you see; one turn at a time |

## A spoken turn

1. `Ears` gets 80 ms frames. The wake word fires in the middle of the name, so the utterance starts half a second earlier (the
   pre-roll). Without that, "Hey Jarvis play lofi" in one breath is heard as "lofi".
2. Speech ends after 0.9 s of silence. If the text sounds unfinished ("open YouTube and"), it listens on.
3. The fast path tries to answer locally. A request with several parts runs locally only if every part is local; otherwise
   nothing runs and the whole request goes to the model.
4. The agent streams from the first provider that answers. Complete sentences go to speech as they arrive; the next is
   synthesised while the current one plays.
5. Tool calls pass the gate. Results go back to the model, for up to 10 steps. The same call three times ends the circle.

## Decisions and what they cost

**Threads, not asyncio.** Audio, Qt, Playwright's sync API and Windows UI Automation each want their own thread. Threads meet
in few places: Qt signals towards the panel, one queue for the browser, one lock for the audio library. MCP's SDK is async, so
it gets a loop on its own thread.

**One lock around PortAudio.** Two threads in it at once can crash the process natively. Playback waits by asking whether the
stream is active, because the library's own wait closes the stream outside any lock.

**A supervisor process.** GPU libraries can end the process in a way Python cannot catch. A small parent restarts the app after
crash codes only, at most four times in ten minutes, so quitting stays quitting.

**The keyboard is watched from a process of its own.** Windows makes every key press, in every program, wait for whoever
watches the keyboard. Inside the app that wait would grow whenever Python is busy, most of all while the voice models load. The
small process does nothing else. It passes on only Ctrl, Alt, Shift and the last key of your shortcuts, and only reads:
no key is changed or held back. Voice control adds the command key, Esc, Enter and an unnamed "some other key", so that typing
stops a command. One exception to "only reads": if you choose the Copilot key as the command key, Windows no longer gets it. The cost is one more Python process, about 10 MB.

**Reading the screen as text.** UI Automation gives exact text, works with text-only models and keeps pictures of your screen
out of the conversation. The cost: games, images and custom-drawn apps share nothing, and it says so.

**Browsing by accessibility tree.** The model sees roles and names, not pixels, and answers with one action from a fixed set. The
gate for clicks looks at the real element, never at the page's text, and checks it again after the cursor has moved there.
Search boxes are the only place it types. It uses the Chrome or Edge you have, in a session without your cookies.

**Local commands by pattern.** They match whole sentences only, so "pause the project" is not "pause". The cost is a pattern
file that covers English only; other languages go to the model.

**Voice commands by grammar, not by model.** A command is matched against fixed patterns on this computer, so it is quick, works
offline and can never turn into something nobody wrote down. The cost: phrasing it does not know does nothing, and it is English
only.

**One turn owns the hands.** Every key press, click and window change of voice control asks first whether its turn is still
the current one. Stop, a new command or your own typing ends the turn, so late work cannot act.

**Honest results.** A tool returns what it could confirm. "Playing" means the player reported it. When it cannot tell, the result
says `verified: false` and the model is told to say so.
