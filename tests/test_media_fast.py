from desk_assistant.skills import fastpath


def test_media_commands_are_caught_whole_utterance_only():
    yes = {"Pause it.": "pause", "pause": "pause", "pause the music": "pause", "stop the music": "pause",
           "resume": "play", "Resume it.": "play", "play it again": "play", "unpause": "play",
           "next song": "next", "skip this": "next", "previous track": "previous", "mute": "mute",
           "turn it up": "volume_up", "louder please": "volume_up", "volume down": "volume_down"}
    for text, key in yes.items():
        assert (fastpath.media_command(text) or (None,))[0] == key, text
    for text in ("stop", "Stop.", "play some lofi on my laptop", "pause the project", "next week's weather",
                 "what's next on my calendar", "play Interstellar soundtrack", "mute notifications from Bob"):
        assert fastpath.media_command(text) is None, text


def test_media_replies_are_short_and_honest():
    assert fastpath.media_reply("pause", {"ok": True, "message": "nothing is playing"}) == "Nothing is playing."
    assert fastpath.media_reply("pause", {"ok": True, "verified": True, "state": "paused"}) == "Paused."
    assert fastpath.media_reply("play", {"ok": True, "verified": False, "state": "paused"}).startswith("I pressed it")
    assert fastpath.media_reply("next", {"ok": True, "verified": True, "state": "playing", "now": "Song B"}) == \
        "Now playing: Song B."
    assert fastpath.media_reply("volume_up", {"ok": True}) == "Louder."
    assert fastpath.media_reply("pause", {"ok": False, "error": "x"}) == "I couldn't do that: x."


def test_play_requests_go_straight_to_youtube_and_nothing_else_does():
    yes = {"play lofi": "lofi", "play some lofi on my laptop": "lofi",
           "play Hans Zimmer Interstellar.": "Hans Zimmer Interstellar",
           "play me some jazz please": "jazz", "play the Interstellar soundtrack on YouTube": "the Interstellar soundtrack"}
    for text, q in yes.items():
        assert fastpath.play_query(text) == q, text
    for text in ("play", "play it", "play it again", "play music", "play something", "play chess with me",
                 "play my liked songs on Spotify", "play a game", "can you play this tomorrow",
                 "what should I play?", "display the weather", "replay that"):
        assert fastpath.play_query(text) is None, text


def test_play_replies_say_only_what_the_receipt_shows():
    assert fastpath.play_reply({"ok": True, "playing": True, "video": "Lofi Girl radio"}) == "Playing Lofi Girl radio."
    assert "can't see it playing" in fastpath.play_reply({"ok": True, "playing": False, "video": "X"})
    assert fastpath.play_reply({"ok": False, "error": "no YouTube video found for 'zzz'"}).startswith("I couldn't")
