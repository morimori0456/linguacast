from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from thor_transcription import ThorTranscriptionError, transcribe_audio
from thor_transcribe import transcribe as thor_worker_transcribe


class ThorTransportTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.audio = Path(self.temp.name) / "episode.mp3"
        self.audio.write_bytes(b"synthetic audio")
        self.transcript = {
            "segments": [{"start": 0.0, "end": 1.0, "text": " Hi.",
                          "words": [{"start": 0.1, "end": 0.4, "word": "Hi."}]}],
            "language": "en", "duration": 1.0,
        }

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_remote_worker_keeps_model_vad_and_word_timestamp_options(self) -> None:
        word = types.SimpleNamespace(start=0.1254, end=0.4567, word=" Hello")
        segment = types.SimpleNamespace(start=0.1, end=0.5, text=" Hello", words=[word])
        info = types.SimpleNamespace(language="en", duration=1.0)
        model = unittest.mock.Mock()
        model.transcribe.return_value = ([segment], info)
        constructor = unittest.mock.Mock(return_value=model)
        fake_module = types.SimpleNamespace(WhisperModel=constructor)
        with patch.dict(sys.modules, {"faster_whisper": fake_module}):
            result = thor_worker_transcribe(Path("/tmp/example.wav"), "small.en")
        constructor.assert_called_once_with("small.en", device="cuda", compute_type="float16")
        model.transcribe.assert_called_once_with(
            "/tmp/example.wav", language="en", word_timestamps=True,
            vad_filter=True, beam_size=5,
        )
        self.assertEqual(result["segments"][0]["words"], [{
            "start": 0.125, "end": 0.457, "word": "Hello",
        }])
        self.assertEqual(result["language"], "en")

    @patch.dict("os.environ", {"THOR_SSH_TARGET": "jetson"}, clear=False)
    @patch("thor_transcription.subprocess.run")
    def test_copies_audio_runs_worker_and_returns_transcript(self, run: unittest.mock.Mock) -> None:
        run.side_effect = [
            subprocess.CompletedProcess([], 0, b"", b""),
            subprocess.CompletedProcess([], 0, b"", b""),
            subprocess.CompletedProcess([], 0, json.dumps({"ok": True, "transcript": self.transcript}).encode(), b""),
            subprocess.CompletedProcess([], 0, b"", b""),
        ]
        result = transcribe_audio(self.audio)
        self.assertEqual(result, self.transcript)
        self.assertEqual(run.call_count, 4)
        transfer = run.call_args_list[1].args[0]
        self.assertEqual(transfer[0], "scp")
        remote = transfer[-1].split(":", 1)[1]
        self.assertIn("/linguacast-transfers/linguacast-", remote)
        command = run.call_args_list[2].args[0][-1]
        self.assertIn("run_worker.sh", command)
        self.assertIn("/workspace/linguacast/thor_transcribe.py", command)
        self.assertIn("/workspace/linguacast-env/models", command)
        self.assertIn("/workspace/.cache/huggingface", command)
        self.assertIn("small.en", command)
        self.assertIn(remote, command)
        self.assertIn("cancel", run.call_args_list[3].args[0][-1])

    @patch.dict("os.environ", {"THOR_SSH_TARGET": "jetson; touch /tmp/pwned"}, clear=False)
    def test_rejects_shell_metacharacters_in_target(self) -> None:
        with self.assertRaisesRegex(ThorTranscriptionError, "Invalid THOR_SSH_TARGET"):
            transcribe_audio(self.audio)

    @patch.dict("os.environ", {"THOR_SSH_TARGET": "-oProxyCommand=bad"}, clear=False)
    def test_rejects_target_starting_with_option_prefix(self) -> None:
        with self.assertRaisesRegex(ThorTranscriptionError, "Invalid THOR_SSH_TARGET"):
            transcribe_audio(self.audio)

    @patch.dict("os.environ", {"THOR_SSH_TARGET": "jetson"}, clear=False)
    @patch("thor_transcription.subprocess.run")
    def test_remote_failure_attempts_cleanup(self, run: unittest.mock.Mock) -> None:
        run.side_effect = [
            subprocess.CompletedProcess([], 0, b"", b""),
            subprocess.CompletedProcess([], 0, b"", b""),
            subprocess.CompletedProcess([], 255, b"", b"host unavailable"),
            subprocess.CompletedProcess([], 0, b"", b""),
        ]
        with self.assertRaisesRegex(ThorTranscriptionError, "host unavailable"):
            transcribe_audio(self.audio)
        self.assertEqual(run.call_count, 4)

    @patch.dict("os.environ", {"THOR_SSH_TARGET": "jetson"}, clear=False)
    @patch("thor_transcription.subprocess.run")
    def test_timeout_is_reported_and_remote_cleanup_attempted(self, run: unittest.mock.Mock) -> None:
        run.side_effect = [
            subprocess.CompletedProcess([], 0, b"", b""),
            subprocess.CompletedProcess([], 0, b"", b""),
            subprocess.TimeoutExpired(["ssh"], 60),
            subprocess.CompletedProcess([], 0, b"", b""),
        ]
        with self.assertRaisesRegex(ThorTranscriptionError, "timed out"):
            transcribe_audio(self.audio)
        self.assertEqual(run.call_count, 4)

    @patch.dict("os.environ", {"THOR_SSH_TARGET": "jetson"}, clear=False)
    @patch("thor_transcription.subprocess.run")
    def test_partial_transfer_failure_still_attempts_remote_cleanup(self, run: unittest.mock.Mock) -> None:
        run.side_effect = [
            subprocess.CompletedProcess([], 0, b"", b""),
            subprocess.CompletedProcess([], 1, b"", b"partial copy"),
            subprocess.CompletedProcess([], 0, b"", b""),
        ]
        with self.assertRaisesRegex(ThorTranscriptionError, "partial copy"):
            transcribe_audio(self.audio)
        self.assertEqual(run.call_count, 3)
        self.assertIn("cancel", run.call_args_list[2].args[0][-1])

    @patch.dict("os.environ", {"THOR_SSH_TARGET": "jetson"}, clear=False)
    @patch("thor_transcription.subprocess.run")
    def test_remote_worker_error_message_is_returned(self, run: unittest.mock.Mock) -> None:
        run.side_effect = [
            subprocess.CompletedProcess([], 0, b"", b""),
            subprocess.CompletedProcess([], 0, b"", b""),
            subprocess.CompletedProcess([], 1, b'{"ok":false,"error":"CUDA unavailable"}', b""),
            subprocess.CompletedProcess([], 0, b"", b""),
        ]
        with self.assertRaisesRegex(ThorTranscriptionError, "CUDA unavailable"):
            transcribe_audio(self.audio)


if __name__ == "__main__":
    unittest.main()
