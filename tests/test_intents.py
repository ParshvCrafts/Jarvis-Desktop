import pytest

from jarvis.control import intents
from jarvis.control.intents import EXAMPLES, Cmd, Miss, number, parse, parse_all


@pytest.mark.parametrize("said, want", [
    ("Switch to Code.", Cmd("switch", "Code")),
    ("switch over to the Chrome window", Cmd("switch", "Chrome")),
    ("Go back.", Cmd("switch", how="back")),
    ("previous window", Cmd("switch", how="back")),
    ("Open Chrome", Cmd("open", "Chrome")),
    ("Could you please open the calculator app?", Cmd("open", "calculator")),
    ("open a new Chrome window", Cmd("open", "Chrome", how="new")),
    ("Show numbers.", Cmd("numbers", how="show")),
    ("hide the numbers", Cmd("numbers", how="hide")),
    ("Choose twelve.", Cmd("pick", n=12)),
    ("click on 7", Cmd("pick", n=7)),
    ("twenty-three", Cmd("pick", n=23)),
    ("Number 104", Cmd("pick", n=104)),
    ("choose the second option", Cmd("pick", n=2)),
    ("select 12", Cmd("pick", n=12)),
    ("Scroll down two", Cmd("scroll", n=2, how="down")),
    ("scroll up", Cmd("scroll", how="up")),
    ("scroll down a little", Cmd("scroll", how="down a little")),
    ("scroll down a lot", Cmd("scroll", n=3, how="down")),
    ("page down three times", Cmd("scroll", n=3, how="down")),
    ("go to the top", Cmd("scroll", how="top")),
    ("scroll to the bottom of the page", Cmd("scroll", how="bottom")),
    ("Next tab", Cmd("tab", how="next")),
    ("previous tab two times", Cmd("tab", n=2, how="previous")),
    ("Move this window to the left", Cmd("move", how="left")),
    ("snap that right", Cmd("move", how="right")),
    ("move that window to my other monitor", Cmd("move", how="display", n=0)),
    ("move it to display two", Cmd("move", how="display", n=2)),
    ("Maximise this window", Cmd("size", how="maximize")),
    ("minimize", Cmd("size", how="minimize")),
    ("Find training loss.", Cmd("find", "training loss")),
    ("find the second training loss", Cmd("find", "training loss", 2)),
    ("find the 3rd occurrence of loss", Cmd("find", "loss", 3)),
    ("find next", Cmd("find", how="next")),
    ("Select everything after the second occurrence of training loss", Cmd("select", "training loss", 2, "after")),
    ("select everything after the second training loss", Cmd("select", "training loss", 2, "after")),
    ("select everything before conclusion", Cmd("select", "conclusion", 1, "before")),
    ("select previous sentence", Cmd("select", how="previous sentence")),
    ("select the last line", Cmd("select", how="previous line")),
    ("select this paragraph", Cmd("select", how="this paragraph")),
    ("select all", Cmd("select", how="all")),
    ("what can I say?", Cmd("help")),
    ("never mind", Cmd("stop")),
    ("Stop.", Cmd("stop")),
])
def test_commands(said, want):
    assert parse(said) == want


@pytest.mark.parametrize("said, want", [
    ("Open Chrome, actually Firefox.", Cmd("open", "Firefox")),
    ("Open Chrome actually Firefox", Cmd("open", "Firefox")),
    ("open Chrome, no, Firefox", Cmd("open", "Firefox")),
    ("Actually, don't open Chrome. Open Firefox.", Cmd("open", "Firefox")),
    ("Don't open Chrome, open Firefox", Cmd("open", "Firefox")),
    ("open Chrome. Actually, switch to Code instead.", Cmd("switch", "Code")),
    ("Find training loss, I mean validation loss", Cmd("find", "validation loss")),
    ("Choose twelve, no wait, thirteen", Cmd("pick", n=13)),
    ("open Chrome, wait", Cmd("stop")),
    ("open Chrome, actually never mind", Cmd("stop")),
])
def test_the_last_instruction_wins(said, want):
    assert parse(said) == want


@pytest.mark.parametrize("said", [
    "", "...", "Don't open Chrome.", "open Chrome, actually don't", "please do not scroll down",
    "type open Chrome", "Type stop", "write switch to code",
    "I was going to open Chrome yesterday", "delete", "delete everything", "delete this file", "remove that email", "send it",
    "she said open the door and then we left the house", "close the window",
    "what's the weather", "play lofi",
])
def test_everything_else_does_nothing(said):
    got = parse(said)
    assert isinstance(got, Miss), got


def test_words_you_look_for_are_kept_as_said():
    assert parse("find actually") == Cmd("find", "actually")
    assert parse("find do not repeat") == Cmd("find", "do not repeat")
    assert parse("Find Don't stop") == Cmd("find", "Don't stop")


def test_a_correction_never_turns_into_a_click_or_a_window_move():
    assert isinstance(parse("choose twelve, actually blue"), Miss)
    assert isinstance(parse("move this window left, actually blue"), Miss)


def test_numbers():
    assert [number(s) for s in ("7", "forty two", "forty-two", "ninety", "zero", "3rd", "tenth", "banana", "two forty")] \
        == [7, 42, 42, 90, 0, 3, 10, None, None]


def test_every_example_in_the_help_is_a_real_command():
    assert all(isinstance(parse(e), Cmd) for e in EXAMPLES)


def test_two_heard_as_too_counts_only_after_a_verb():
    assert parse("Scroll down too.").n == 2 and parse("choose to").n == 2 and parse("choose for").n == 4
    assert isinstance(parse("too"), Miss) and isinstance(parse("for"), Miss)


def test_an_ordinal_sentence_is_not_a_search_for_the_word_sentence():
    assert "next" in parse("select the first sentence").why
    assert parse("find the second sentence about loss") == Cmd("find", "sentence about loss", 2)


@pytest.mark.parametrize("text, want", [
    ("next tab twice, then find validation", [Cmd("tab", n=2, how="next"), Cmd("find", "validation")]),
    ("Switch to Code and show numbers.", [Cmd("switch", "Code"), Cmd("numbers", how="show")]),
    ("scroll down three times", [Cmd("scroll", n=3, how="down")]),
    ("open Chrome. Maximize it.", [Cmd("open", "Chrome"), Cmd("size", how="maximize")]),
    ("find loss and accuracy", [Cmd("find", "loss and accuracy")]),            # your words, not a second command
    ("open Chrome, actually open Firefox", [Cmd("open", "Firefox")]),          # a correction is not a row
    ("open Chrome, then wait", [Cmd("stop")]),
    ("find one and two", [Cmd("find", "one and two")]),
    ("School down.", [Cmd("scroll", how="down")]), ("find school down", [Cmd("find", "school down")]),
    ("again", [Cmd("again")]), ("do that again three times", [Cmd("again", n=3)]),
])
def test_a_row_of_commands_only_when_every_part_is_one(text, want):
    assert parse_all(text) == want


@pytest.mark.parametrize("text", ["scroll up, scroll up, scroll up, scroll up, scroll up, scroll up",
                                  "switch to Code and don't open Chrome", "type hello and next tab"])
def test_a_row_that_must_not_run(text):
    assert isinstance(parse_all(text), Miss)


@pytest.mark.parametrize("text, want", [
    ("Replace loss with accuracy.", Cmd("edit", "loss", 0, to="accuracy")),
    ("change the second training loss to validation loss", Cmd("edit", "training loss", 2, to="validation loss")),
    ("replace every loss with accuracy", Cmd("edit", "loss", -1, to="accuracy")),
    ("replace that with x equals 5", Cmd("edit", n=0, to="x equals 5")),
    ("delete that", Cmd("edit", n=0)), ("delete the previous sentence", Cmd("edit", n=0, how="previous sentence")),
    ("delete cats and dogs", Cmd("edit", "cats and dogs", 0)),
    ("change to Chrome", Cmd("switch", "Chrome")), ("make that snake case", Cmd("style", how="snake")),
    ("Select everything. After the second loss.", Cmd("select", "loss", 2, "after")),
    ("undo that", Cmd("undo")), ("line 40", Cmd("line", n=40)), ("lines 10-20", Cmd("line", n=10, how="20")),
    ("next error", Cmd("problem", how="next")), ("what's wrong here", Cmd("problem", how="this")),
    ("open control.py", Cmd("file", "control.py")), ("go to function load", Cmd("symbol", "load")),
    ("rename the variable to batch size", Cmd("rename", "batch size")), ("go to github", Cmd("switch", "github")),
])
def test_editing_and_vs_code(text, want):
    assert parse(text) == want


@pytest.mark.parametrize("want, ways", [
    (Cmd("scroll", how="down"), ["Could you please scroll down on this page for me?", "Can you scroll the page down so I can read the rest?",
                                 "I want you to scroll down now", "keep scrolling down", "would you mind scrolling down?", "scroll down another page", "scroll down to see the comments", "Okay Jarvis, scroll further down please",
                                 "scroll down some more", "I'd like to scroll down", "let's scroll down here", "move down the page"]),
    (Cmd("scroll", how="down a little"), ["scroll a little bit down", "scroll down just a little bit more", "could you go down a bit", "jump down a bit", "scroll down half a page",
                                          "scroll down slightly", "Scroll a tiny bit further down, please"]),
    (Cmd("scroll", n=3, how="down"), ["scroll way down", "go down a few pages", "scroll down like three times", "scroll much further down"]),
    (Cmd("scroll", how="up"), ["please scroll back up", "can we scroll up again", "scroll upwards", "move up a page" ]),
    (Cmd("scroll", how="top"), ["take me back to the top", "scroll all the way to the top", "go all the way up to the top of the page",
                                "scroll back to the very beginning", "scroll right to the top"]),
    (Cmd("scroll", how="bottom"), ["bring me to the bottom of this page", "scroll down to the end of the article"]),
    (Cmd("tab", how="next"), ["go to the next tab please", "could you switch to the next tab", "take me to the next tab", "switch over to the other tab", "go to the tab on the right", "move one tab to the right"]),
    (Cmd("tab", how="previous"), ["can you go back to the previous tab", "jump to the last tab"]),
    (Cmd("key", how="new tab"), ["can you open up a new tab for me", "open another tab", "I need a new tab" , "give me a blank tab", "can I get a new tab?", "can you pull up a new tab?"]),
    (Cmd("key", how="reload"), ["could you refresh this website", "please reload the page for me"]),
    (Cmd("key", how="zoom in"), ["zoom in a little bit", "make the text bigger", "make this page bigger", "can you make everything a bit larger"]),
    (Cmd("size", how="maximize"), ["make this window full screen", "make this full screen", "full screen this window", "could you maximize the window for me"]),
    (Cmd("size", how="minimize"), ["please hide this window"]),
    (Cmd("move", how="left"), ["put the window on the left side", "can you move this window over to the left for me"]),
    (Cmd("numbers", how="show"), ["show me the numbers on everything", "can you put numbers on the buttons"])])
def test_harmless_commands_in_your_own_words(want, ways):
    assert {w: parse(w) for w in ways} == {w: want for w in ways}


@pytest.mark.parametrize("text", [
    "we scrolled down there yesterday", "scroll down to the part about taxes", "don't scroll down any further", "prices will go down",
    "the page went down", "I went up the stairs", "put the milk on the left", "make the budget bigger", "go down to the store",
    "she told me to go to the next one", "refresh my memory", "zoom call in ten minutes", "hide the body", "move it", "tab", "a little bit"])
def test_a_sentence_with_one_word_it_does_not_know_does_nothing(text):
    got = parse(text)
    assert isinstance(got, Miss) or got.verb in ("switch", "open"), got     # those name no app here, and say so


@pytest.mark.parametrize("text", [
    "Scroll down to see the comments and summarize them.", "Scroll down to read the email and reply to it.", "Next tab because I need the doc, and close it.",
    "Scroll down until I see the price.", "Scroll down to find the word refund.", "New tab to check my email.",
    "Scroll down so we're at the price, then click Buy.", "Move up so we can meet earlier.", "Can we move up? Because I'm busy at three.",
    "Let's move up to see the dentist sooner.", "I want to move up because my manager said so.", "Can I go up to see Bob?", "Go down to check on the server.",
    "Send the document to the left.", "Send this file left.", "Send my article to the right.", "Send the chat to the right.", "Move the file down.",
    "Move the document up.", "Put my list on the right.", "Move the screen to the left.", "Can I move up?", "Will we go up?", "Can we go down a lot?",
    "I'd love to move up.", "Move this up.", "Go higher.", "Move down.", "Go down the list.", "Get me to the end.", "Move to the right.",
    "Put it on the left.", "Hide it.", "Reload the file."])
def test_a_request_for_the_model_is_not_taken_for_a_command(text):
    assert not (own := intents._in_your_words(text)), own
    assert isinstance(intents.parse_all(text), Miss), intents.parse_all(text)


def test_free_wording_never_reaches_what_changes_text_or_presses_buttons():
    made = {rx.pattern: make for rx, make in intents.LOOSE}
    assert len(made) == len(intents.LOOSE)
    for said in ("please could you maybe delete that for me", "I want you to press the send button", "can you just submit this"):
        got = parse(said)
        assert isinstance(got, Miss) or got == parse(said.replace("maybe ", "")) and intents._in_your_words(said) is None


@pytest.mark.parametrize("text, verb, words", [("find copy and paste", "find", "copy and paste"),
                                               ("search for salt and paste", "web", "salt and paste")])
def test_words_you_look_for_are_not_a_second_command(text, verb, words):
    assert [(c.verb, c.arg) for c in parse_all(text)] == [(verb, words)]


def test_a_real_second_command_still_counts():
    assert [c.verb for c in parse_all("select this sentence and copy")] == ["select", "key"]
    assert [c.verb for c in parse_all("find salt, then paste")] == ["find", "key"]
