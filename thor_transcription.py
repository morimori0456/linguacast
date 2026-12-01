"""SSH transport for optional transcription on a trusted Jetson Thor host."""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import uuid
from pathlib import Path
from typing import Any


class ThorTranscriptionError(RuntimeError):
    """A remote transcription could not be completed."""


def _target() -> str:
    target = os.environ.get("THOR_SSH_TARGET", "jetson").strip()
    # This value is an SSH config alias (or user@host), never an arbitrary shell command.
    if target.startswith("-") or not re.fullmatch(r"(?:[A-Za-z0-9_.-]+@)?[A-Za-z0-9_.-]+", target):
        raise ThorTranscriptionError("Invalid THOR_SSH_TARGET")
    return target


def _run(
    command: list[str], *, timeout: int, input_data: bytes | None = None, check: bool = True
) -> subprocess.CompletedProcess:
    try:
        result = subprocess.run(
            command,
            input=input_data,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ThorTranscriptionError(f"Thor transcription timed out after {timeout} seconds") from exc
    except OSError as exc:
        raise ThorTranscriptionError(f"Could not start SSH transfer: {exc}") from exc
    if check and result.returncode:
        detail = result.stderr.decode("utf-8", errors="replace")[-1000:].strip()
        raise ThorTranscriptionError(detail or f"Thor command exited with status {result.returncode}")
    return result


def _remote_command(target: str, arguments: list[str], *, timeout: int) -> subprocess.CompletedProcess:
    command = " ".join(shlex.quote(part) for part in arguments)
    return _run(
        ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", target, command],
        timeout=timeout,
        check=False,
    )


def _cleanup_remote(target: str, launcher: str, job_id: str, audio: str, work_root: str) -> None:
    try:
        _remote_command(target, [launcher, "cancel", job_id, audio, work_root], timeout=20)
    except ThorTranscriptionError:
        pass


def transcribe_audio(audio: Path, *, model_name: str = "small.en") -> dict[str, Any]:
    """Copy one cached audio file over SSH and return the existing transcript schema.

    SSH keys and host verification come from the user's SSH config. No listening
    network service is exposed on Thor. Audio is copied into a private temporary
    directory in the mounted ML work tree and removed after the worker exits.
    """
    if not audio.is_file():
        raise ThorTranscriptionError("Cached episode audio does not exist")
    target = _target()
    suffix = audio.suffix if re.fullmatch(r"\.[A-Za-z0-9]{1,8}", audio.suffix) else ".audio"
    job_id = uuid.uuid4().hex
    remote_root = os.environ.get("THOR_REMOTE_WORK_DIR", "/home/jetson/ml/work").rstrip("/")
    if not re.fullmatch(r"/[A-Za-z0-9_./-]+", remote_root) or ".." in Path(remote_root).parts:
        raise ThorTranscriptionError("THOR_REMOTE_WORK_DIR must be a safe absolute path")
    remote_audio_dir = f"{remote_root}/linguacast-transfers"
    remote_audio = f"{remote_audio_dir}/linguacast-{job_id}{suffix}"
    launcher = os.environ.get(
        "THOR_REMOTE_LAUNCHER", "/home/jetson/.local/lib/linguacast/run_worker.sh"
    ).strip()
    if not re.fullmatch(r"/[A-Za-z0-9_./-]+", launcher) or ".." in Path(launcher).parts:
        raise ThorTranscriptionError("THOR_REMOTE_LAUNCHER must be a safe absolute path")
    worker = os.environ.get("THOR_CONTAINER_WORKER_PATH", "/workspace/linguacast/thor_transcribe.py").strip()
    if not re.fullmatch(r"/workspace/[A-Za-z0-9_./-]+", worker) or ".." in Path(worker).parts:
        raise ThorTranscriptionError("THOR_CONTAINER_WORKER_PATH must be under /workspace")
    python_path = os.environ.get("THOR_CONTAINER_PYTHONPATH", "/workspace/linguacast-env/site-packages").strip()
    library_path = os.environ.get("THOR_CONTAINER_LD_LIBRARY_PATH", "/workspace/linguacast-env/lib").strip()
    model_dir = os.environ.get("THOR_CONTAINER_MODEL_DIR", "/workspace/linguacast-env/models").strip()
    hf_home = os.environ.get("THOR_CONTAINER_HF_HOME", "/workspace/.cache/huggingface").strip()
    for label, value in (("THOR_CONTAINER_PYTHONPATH", python_path), ("THOR_CONTAINER_LD_LIBRARY_PATH", library_path),
                         ("THOR_CONTAINER_MODEL_DIR", model_dir), ("THOR_CONTAINER_HF_HOME", hf_home)):
        if value and (not re.fullmatch(r"/workspace/[A-Za-z0-9_./:-]+", value) or ".." in Path(value).parts):
            raise ThorTranscriptionError(f"{label} must contain safe paths under /workspace")
    timeout = max(60, int(os.environ.get("THOR_TRANSCRIPTION_TIMEOUT_SECONDS", "7200")))
    connect_timeout = str(max(1, int(os.environ.get("THOR_SSH_CONNECT_TIMEOUT_SECONDS", "10"))))
    common_ssh = ["-o", "BatchMode=yes", "-o", f"ConnectTimeout={connect_timeout}"]
    transfer_attempted = False
    try:
        transfer_attempted = True
        prep_command = "mkdir -p -m 700 -- " + shlex.quote(remote_audio_dir) + " && chmod 700 -- " + shlex.quote(remote_audio_dir)
        _run(["ssh", "-T", *common_ssh, target, prep_command], timeout=20)
        _run(
            ["scp", "-q", *common_ssh, "--", str(audio.resolve()), f"{target}:{remote_audio}"],
            timeout=min(timeout, 600),
        )
        result = _remote_command(
            target,
            [launcher, "run", job_id, remote_root, remote_audio, worker, model_name,
             str(timeout), python_path, library_path,
             os.environ.get("THOR_DOCKER_IMAGE", "ml-pytorch:25.08").strip(), model_dir, hf_home],
            timeout=timeout + 45,
        )
        try:
            payload = json.loads(result.stdout.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            detail = result.stderr.decode("utf-8", errors="replace")[-500:].strip()
            message = "Thor worker returned invalid JSON"
            if detail:
                message += f": {detail}"
            if result.returncode:
                detail = result.stderr.decode("utf-8", errors="replace")[-500:].strip()
                message = detail or f"Thor launcher exited with status {result.returncode}"
            raise ThorTranscriptionError(message) from exc
        if not isinstance(payload, dict) or payload.get("ok") is not True:
            message = payload.get("error", "Thor worker returned an invalid response") if isinstance(payload, dict) else "Thor worker returned an invalid response"
            raise ThorTranscriptionError(str(message)[:500])
        if result.returncode:
            raise ThorTranscriptionError(f"Thor SSH exited with status {result.returncode}")
        transcript = payload.get("transcript")
        if not isinstance(transcript, dict) or not isinstance(transcript.get("segments"), list):
            raise ThorTranscriptionError("Thor worker response is missing transcript segments")
        return transcript
    finally:
        # The worker also deletes its input in a finally block; this covers failures
        # before the worker starts. Cleanup is best-effort and must not hide the error.
        if transfer_attempted:
            _cleanup_remote(target, launcher, job_id, remote_audio, remote_root)
