import base64
import io
import wave
import pytest
from koda_verify.verifier import TaskVerifier
from koda_verify.models import VerificationStatus


def verify_audio(raw):
    verifier = TaskVerifier()
    return verifier.verify(verifier.create_task("singing:produce_audio"),
                           {"singing_audio_produced": True, "audio_base64": base64.b64encode(raw).decode()}).verification


def wav_bytes(width=2, silent=False):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(width)
        wav.setframerate(16000)
        if width == 1:
            frames = bytes([128] * 16000) if silent else bytes([96, 160]) * 8000
        else:
            sample = (0 if silent else 1000).to_bytes(width, "little", signed=True)
            frames = sample * 16000
        wav.writeframes(frames)
    return buffer.getvalue()


@pytest.mark.parametrize("width", [1, 2, 3, 4])
def test_silent_audio_is_never_verified(width):
    assert verify_audio(wav_bytes(width, silent=True)).status == VerificationStatus.FAILED


@pytest.mark.parametrize("width", [1, 2, 3])
def test_valid_non_silent_pcm_verifies(width):
    assert verify_audio(wav_bytes(width)).status == VerificationStatus.VERIFIED


def test_truncated_audio_and_forged_header_fail():
    assert verify_audio(wav_bytes()[:-100]).status == VerificationStatus.FAILED
    assert verify_audio(b"RIFF" + bytes(4) + b"WAVE" + bytes(2048)).status == VerificationStatus.FAILED


def test_directory_does_not_verify_as_written_file(tmp_path):
    verifier = TaskVerifier()
    assert verifier.verify(verifier.create_task("filesystem:write_files"),
                           {"path": str(tmp_path)}).verification.status == VerificationStatus.FAILED
    file = tmp_path / "report.txt"
    file.write_text("report")
    assert verifier.verify(verifier.create_task("filesystem:write_files"),
                           {"path": str(file)}).verification.status == VerificationStatus.VERIFIED
