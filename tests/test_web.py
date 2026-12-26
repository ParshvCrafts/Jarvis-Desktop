"""Weather, world time and search against canned HTTP answers."""
import datetime as dt

import httpx
import pytest

from desk_assistant.config import Assistant, Config, ToolsCfg
from desk_assistant.skills.web import LookupFailed, Web

PLACES = {"results": [
    {"name": "Austin", "admin1": "Minnesota", "country": "United States", "latitude": 43.7, "longitude": -93.0,
     "timezone": "America/Chicago"},
    {"name": "Austin", "admin1": "Texas", "country": "United States", "latitude": 30.3, "longitude": -97.7,
     "timezone": "America/Chicago"}]}
FORECAST = {"current": {"temperature_2m": 20.6, "apparent_temperature": 19.2, "weather_code": 61, "wind_speed_10m": 9.7,
                        "relative_humidity_2m": 70},
            "daily": {"time": ["2026-06-01"], "weather_code": [61], "temperature_2m_max": [23.4],
                      "temperature_2m_min": [12.1], "precipitation_probability_max": [None]}}


def web(handler, tmp_path, home="", **tools):
    calls = []

    def answer(request):
        calls.append(request)
        return handler(request, len(calls))
    cfg = Config(tmp_path, (), assistant=Assistant(home=home), tools=ToolsCfg(**tools), env={"TAVILY_API_KEY": "k"})
    w = Web(cfg, httpx.Client(transport=httpx.MockTransport(answer)), sleep=lambda s: None)
    return w, calls


def meteo(request, n):
    return httpx.Response(200, json=PLACES if "geocoding" in request.url.host else FORECAST)


def test_weather_uses_the_state_the_user_named_and_rounds(tmp_path):
    w, calls = web(meteo, tmp_path)
    out = w.weather("Austin, Texas")
    assert out["place"] == "Austin, Texas, United States" and calls[1].url.params["latitude"] == "30.3"
    assert out["now"]["temp"] == 21 and out["now"]["sky"] == "light rain"
    assert out["days"][0]["rain_chance_pct"] == 0                    # a missing chance is not a crash
    w.weather("Austin, Texas")
    assert len(calls) == 3                                           # the place is remembered


def test_home_and_no_home(tmp_path):
    w, _ = web(meteo, tmp_path, home="Austin, Texas")
    assert w.home_line() == "It's 21 degrees in Austin, light rain. Today 12 to 23, no rain expected."
    with pytest.raises(LookupFailed, match="which city"):
        web(meteo, tmp_path)[0].weather()


def test_world_time_follows_the_time_zone(tmp_path):
    w, _ = web(meteo, tmp_path)
    out = w.world_time("Austin", now=dt.datetime(2026, 1, 15, 3, 0, tzinfo=dt.UTC))
    assert out["time"] == "21:00" and out["date"].startswith("Wednesday") and out["utc_offset"] == "UTC-6"


def test_one_retry_on_a_server_error_none_on_a_refusal(tmp_path):
    w, calls = web(lambda r, n: httpx.Response(503) if n == 1 else httpx.Response(200, json=PLACES), tmp_path)
    assert w.geocode("Austin")["short"] == "Austin" and len(calls) == 2
    w, calls = web(lambda r, n: httpx.Response(404), tmp_path)
    with pytest.raises(LookupFailed, match="HTTP 404"):
        w.geocode("Austin")
    assert len(calls) == 1


def test_tavily_and_searxng_give_the_same_shape(tmp_path):
    rows = {"results": [{"title": "T", "url": "https://t.example", "content": "a\n b"}]}
    want = [{"title": "T", "url": "https://t.example", "text": "a b"}]
    w, calls = web(lambda r, n: httpx.Response(200, json=rows), tmp_path, search="tavily")
    assert w.search("q") == want and calls[0].headers["authorization"] == "Bearer k"
    w, calls = web(lambda r, n: httpx.Response(200, json=rows), tmp_path, search="searxng", searxng_url="http://s:8080/")
    assert w.search("q") == want and str(calls[0].url).startswith("http://s:8080/search?q=q")


def test_an_empty_search_says_so(tmp_path):
    w, _ = web(lambda r, n: httpx.Response(200, json={"results": []}), tmp_path, search="tavily")
    with pytest.raises(LookupFailed, match="found nothing"):
        w.search("q")
