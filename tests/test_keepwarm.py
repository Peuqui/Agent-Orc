from agent_orc.cache import CacheState
from agent_orc.config import KeepWarmConfig
from agent_orc.handover import ASKED, DONE, WORKING
from agent_orc.keepwarm import KeepWarmProgress, due

CONFIG = KeepWarmConfig(prompt="Keep-alive", lead_minutes=5)
MAX_PINGS = 3
HOUR = 3600
NOW = 1_000_000.0


def cache_ending_in(seconds: float, window: int = HOUR) -> CacheState:
    return CacheState(last_request=NOW + seconds - window, window_seconds=window)


def test_due_within_the_lead_time_of_a_living_cache() -> None:
    assert due(CONFIG, cache_ending_in(299), NOW, pings=0, max_pings=MAX_PINGS, uncached=False)
    assert not due(CONFIG, cache_ending_in(301), NOW, pings=0, max_pings=MAX_PINGS, uncached=False)


def test_not_due_for_an_expired_cache_or_without_one() -> None:
    # Reading an expired cache in again is what the next message does; no reason to pay it now.
    assert not due(CONFIG, cache_ending_in(-1), NOW, pings=0, max_pings=MAX_PINGS, uncached=False)
    assert not due(CONFIG, None, NOW, pings=0, max_pings=MAX_PINGS, uncached=False)


def test_due_at_once_when_the_context_was_compacted_since_the_last_answer() -> None:
    # Claude compacts a resting agent by itself before its cache expires; the new context is in no
    # cache, so the prompt writes it: also where the old cache is cold or unknown.
    for cache in (cache_ending_in(3000), cache_ending_in(-4000), None):
        assert due(CONFIG, cache, NOW, pings=0, max_pings=MAX_PINGS, uncached=True)
    # Still only so often in a row.
    assert not due(CONFIG, None, NOW, pings=MAX_PINGS, max_pings=MAX_PINGS, uncached=True)


def test_not_due_after_the_pings_in_a_row() -> None:
    assert due(CONFIG, cache_ending_in(100), NOW, pings=2, max_pings=MAX_PINGS, uncached=False)
    assert not due(CONFIG, cache_ending_in(100), NOW, pings=3, max_pings=MAX_PINGS, uncached=False)


def test_not_due_when_the_window_is_no_longer_than_the_lead_time() -> None:
    # Five minutes of window (the account is over its quota): it would be due all the time.
    assert not due(
        CONFIG, cache_ending_in(100, window=300), NOW, pings=0, max_pings=MAX_PINGS, uncached=False
    )


def test_a_short_window_takes_the_short_lead_where_the_profile_has_one() -> None:
    # A local model with five minutes of ttl: asked two minutes before it is unloaded.
    local = KeepWarmConfig(prompt="Keep-alive", lead_minutes=10, short_lead_minutes=2)
    assert due(
        local, cache_ending_in(119, window=300), NOW, pings=0, max_pings=MAX_PINGS, uncached=False
    )
    assert not due(
        local, cache_ending_in(121, window=300), NOW, pings=0, max_pings=MAX_PINGS, uncached=False
    )
    # A long window keeps the long lead.
    assert due(local, cache_ending_in(599), NOW, pings=0, max_pings=MAX_PINGS, uncached=False)
    # A window no longer than the short lead either gets none.
    assert not due(
        local, cache_ending_in(60, window=120), NOW, pings=0, max_pings=MAX_PINGS, uncached=False
    )


def test_a_prompt_runs_its_course_and_the_users_input_ends_the_rest() -> None:
    progress = KeepWarmProgress.typed(2)
    assert progress.progress == ASKED and progress.pings == 2 and not progress.answered
    working = progress.follow(busy=True)
    assert working == KeepWarmProgress(WORKING, 2)
    done = working.follow(busy=False) if working else None
    assert done == KeepWarmProgress(DONE, 2) and done.answered
    # Work after the answer is the user's: the count starts anew.
    assert done.follow(busy=False) == done
    assert done.follow(busy=True) is None
