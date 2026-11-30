import pytest

from agent_orc.config import DictationConfig
from agent_orc.dictation import (
    DictationServiceError,
    GpuUnavailableError,
    ServiceStatus,
    Transcription,
    UnsupportedAudioError,
    service_status,
    transcribe,
)
from tests.conftest import FakeStt, gpu_worker

AUDIO = b"\x1a\x45\xdf\xa3 not really opus"


def dictation_config(url: str) -> DictationConfig:
    return DictationConfig(stt_url=url, language="de", timeout_seconds=5)


def test_transcribes_with_chosen_device(fake_stt: FakeStt) -> None:
    fake_stt.answer = {"text": " Hallo Welt ", "device": "cuda"}
    result = transcribe(AUDIO, "audio/webm;codecs=opus", "cuda", dictation_config(fake_stt.url))
    assert result == Transcription("Hallo Welt", "cuda")
    body = fake_stt.bodies[0]
    assert b'name="device"\r\n\r\ncuda\r\n' in body
    assert b'name="language"\r\n\r\nde\r\n' in body
    assert b'filename="dictation.webm"\r\nContent-Type: audio/webm\r\n\r\n' + AUDIO in body
    # The engine and its quality are the service's: nothing of them goes along.
    assert b'name="engine"' not in body
    assert b'name="quality"' not in body


def test_auto_reports_the_device_that_really_transcribed(fake_stt: FakeStt) -> None:
    # The service fell back from the full GPU to the CPU: the answer says so.
    fallback = [{"tried": "cuda parakeet fp32", "reason": "no room"}]
    fake_stt.answer = {"text": "Hallo", "device": "cpu", "fallback": fallback}
    result = transcribe(AUDIO, "audio/webm", "auto", dictation_config(fake_stt.url))
    assert result == Transcription("Hallo", "cpu")
    assert b'name="device"\r\n\r\nauto\r\n' in fake_stt.bodies[0]


def test_the_service_settings_show_what_the_engine_uses(fake_stt: FakeStt) -> None:
    # Each device has its own engine: Whisper's size on the GPU, Parakeet's precision on the CPU.
    assert service_status(dictation_config(fake_stt.url)) == ServiceStatus(
        gpu="whisper large-v3",
        cpu="parakeet int8",
        gpu_loaded=False,
        gpu_loaded_any=True,
        cpu_loaded=True,
        gpu_ttl_remaining_seconds=1794,
    )
    assert service_status(dictation_config("http://127.0.0.1:9")) is None


def test_a_gpu_worker_on_another_machine_counts_only_as_loaded_anywhere(fake_stt: FakeStt) -> None:
    fake_stt.gpu_workers = [gpu_worker("Aragon", 90)]
    status = service_status(dictation_config(fake_stt.url))
    assert status is not None
    assert (status.gpu_loaded, status.gpu_loaded_any, status.gpu_ttl_remaining_seconds) == (
        False,
        True,
        90,
    )


def test_the_own_gpu_worker_is_loaded_on_the_machine_of_the_service(fake_stt: FakeStt) -> None:
    fake_stt.gpu_workers = [gpu_worker("Mini", 300)]
    status = service_status(dictation_config(fake_stt.url))
    assert status is not None
    assert (status.gpu_loaded, status.gpu_loaded_any) == (True, True)


def test_the_gpu_ttl_is_the_smallest_over_all_machines_ignoring_never(fake_stt: FakeStt) -> None:
    fake_stt.gpu_workers = [
        gpu_worker("Mini", None),
        gpu_worker("Aragon", 500),
        gpu_worker("Pi", 120),
    ]
    status = service_status(dictation_config(fake_stt.url))
    assert status is not None and status.gpu_ttl_remaining_seconds == 120


def test_no_gpu_ttl_when_no_worker_ever_unloads_or_none_is_loaded(fake_stt: FakeStt) -> None:
    fake_stt.gpu_workers = [gpu_worker("Mini", None), gpu_worker("Aragon", None)]
    status = service_status(dictation_config(fake_stt.url))
    assert status is not None and status.gpu_ttl_remaining_seconds is None
    fake_stt.gpu_workers = []
    status = service_status(dictation_config(fake_stt.url))
    assert status is not None
    assert (status.gpu_loaded, status.gpu_loaded_any, status.gpu_ttl_remaining_seconds) == (
        False,
        False,
        None,
    )


def test_full_gpu_is_reported_not_switched_to_cpu(fake_stt: FakeStt) -> None:
    fake_stt.status = 503
    fake_stt.answer = {"error": "no GPU with enough VRAM"}
    with pytest.raises(GpuUnavailableError, match="VRAM"):
        transcribe(AUDIO, "audio/ogg", "cuda", dictation_config(fake_stt.url))
    assert len(fake_stt.bodies) == 1


def test_service_error(fake_stt: FakeStt) -> None:
    fake_stt.status = 500
    fake_stt.answer = {"error": "kaputt"}
    with pytest.raises(DictationServiceError, match="500"):
        transcribe(AUDIO, "audio/ogg", "cpu", dictation_config(fake_stt.url))


def test_unreachable_service() -> None:
    # Port 9 (discard) has no listener here.
    with pytest.raises(DictationServiceError):
        transcribe(AUDIO, "audio/ogg", "cpu", dictation_config("http://127.0.0.1:9"))


def test_rejects_unknown_audio_format(fake_stt: FakeStt) -> None:
    with pytest.raises(UnsupportedAudioError):
        transcribe(AUDIO, "video/x-msvideo", "cpu", dictation_config(fake_stt.url))
    assert fake_stt.bodies == []


def test_without_stt_service() -> None:
    config = DictationConfig(stt_url=None, language="de", timeout_seconds=5)
    with pytest.raises(DictationServiceError, match="no STT-Suite"):
        transcribe(AUDIO, "audio/ogg", "cpu", config)
