from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path


REPO = Path(__file__).resolve().parents[1]
LAUNCHER = REPO / "scripts" / "thor_container_launcher.sh"


class ThorContainerLauncherTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.work = self.root / "work"
        self.transfers = self.work / "linguacast-transfers"
        self.transfers.mkdir(parents=True)
        self.transfers.chmod(0o700)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.log = self.root / "docker.log"
        docker = self.bin / "docker"
        docker.write_text(
            "#!/usr/bin/env bash\n"
            "printf '%s\\n' \"$*\" >> \"$DOCKER_LOG\"\n"
            "if [[ \"$1\" == run ]]; then sleep \"${FAKE_RUN_SLEEP:-0}\"; "
            "if [[ \"${SUPPRESS_DOCKER_OUTPUT:-0}\" != 1 ]]; then "
            "printf '{\"ok\":true,\"transcript\":{\"segments\":[]}}\\n'; fi; fi\n"
        )
        docker.chmod(0o755)
        self.env = {
            **os.environ,
            "HOME": str(self.home),
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "DOCKER_LOG": str(self.log),
            "FAKE_RUN_SLEEP": "0",
        }

    def tearDown(self) -> None:
        self.temp.cleanup()

    def audio(self, job_id: str) -> Path:
        path = self.transfers / f"linguacast-{job_id}.wav"
        path.write_bytes(b"fake")
        return path

    def run_worker(self, job_id: str, audio: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                "bash", str(LAUNCHER), "run", job_id, str(self.work), str(audio),
                "/workspace/linguacast/thor_transcribe.py", "small.en", "60",
                "/workspace/packages", "/workspace/lib", "test-image:tag",
                "/workspace/models", "/workspace/hf-home",
            ],
            env=self.env,
            text=True,
            capture_output=True,
            check=False,
        )

    def test_removes_named_container_and_audio_after_run(self) -> None:
        job = "a" * 32
        audio = self.audio(job)
        result = self.run_worker(job, audio)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(json.loads(result.stdout)["ok"])
        self.assertFalse(audio.exists())
        calls = self.log.read_text()
        self.assertIn("run --rm --init --name linguacast-" + job, calls)
        self.assertIn("THOR_CONTAINER_MODEL_DIR=/workspace/models", calls)
        self.assertIn("HF_HOME=/workspace/hf-home", calls)
        self.assertIn("rm -f linguacast-" + job, calls)

    def test_remote_lock_rejects_overlapping_retry(self) -> None:
        first_id, second_id = "b" * 32, "c" * 32
        first_audio, second_audio = self.audio(first_id), self.audio(second_id)
        self.env["FAKE_RUN_SLEEP"] = "2"
        first = subprocess.Popen(
            [
                "bash", str(LAUNCHER), "run", first_id, str(self.work), str(first_audio),
                "/workspace/linguacast/thor_transcribe.py", "small.en", "60",
                "/workspace/packages", "/workspace/lib", "test-image:tag",
                "/workspace/models", "/workspace/hf-home",
            ],
            env=self.env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        pid_file = self.home / ".cache/linguacast/jobs" / f"{first_id}.pid"
        deadline = time.monotonic() + 5
        while not pid_file.exists() and first.poll() is None and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(pid_file.exists(), "first worker did not acquire lock")
        second = self.run_worker(second_id, second_audio)
        self.assertEqual(second.returncode, 75)
        self.assertIn("busy", json.loads(second.stdout)["error"])
        self.assertFalse(second_audio.exists())
        first.communicate(timeout=5)
        self.assertEqual(first.returncode, 0)

    def test_cancel_force_removes_container_and_transferred_audio(self) -> None:
        job = "d" * 32
        audio = self.audio(job)
        result = subprocess.run(
            ["bash", str(LAUNCHER), "cancel", job, str(audio), str(self.work)],
            env=self.env,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(audio.exists())
        self.assertIn("rm -f linguacast-" + job, self.log.read_text())

    def test_timeout_removes_named_container_and_transferred_audio(self) -> None:
        timeout = self.bin / "timeout"
        timeout.write_text("#!/usr/bin/env bash\nshift 3\n\"$@\"\nexit 124\n")
        timeout.chmod(0o755)
        self.env["SUPPRESS_DOCKER_OUTPUT"] = "1"
        job = "e" * 32
        audio = self.audio(job)
        result = self.run_worker(job, audio)
        self.assertEqual(result.returncode, 124)
        response = json.loads(result.stdout)
        self.assertIn("time limit", response["error"])
        self.assertFalse(audio.exists())
        self.assertIn("run --rm --init --name linguacast-" + job, self.log.read_text())
        self.assertIn("rm -f linguacast-" + job, self.log.read_text())


if __name__ == "__main__":
    unittest.main()
