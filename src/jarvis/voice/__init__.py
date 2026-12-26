"""Ears (wake word, speech recognition) and mouth (speech), all local by default.

text.py     words in and out: transcript clean-up, name matching, cutting a streamed reply into sentences
audio.py    levels, chimes, end-of-speech, and the one lock around the sound device
models.py   which engine runs where, and the model downloads
stt.py      speech recognition engines
tts.py      speech engines, and the Mouth that plays them
ears.py     the microphone: wake word, push-to-talk, end of speech
session.py  Voice: ties them to the conversation"""
