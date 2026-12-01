#!/usr/bin/env bash
# Installed on Thor and invoked over SSH. Runs one bounded GPU job in the
# user's existing ml-pytorch container image, without allocating a TTY.
set -u

STATE_DIR="$HOME/.cache/linguacast"
LOCK_FILE="$STATE_DIR/transcription.lock"
PID_DIR="$STATE_DIR/jobs"
mkdir -p -m 700 "$STATE_DIR" "$PID_DIR"
chmod 700 "$STATE_DIR" "$PID_DIR"

emit_error() {
  printf '{"ok":false,"error":"%s"}\n' "$1"
  exit "${2:-1}"
}

valid_id() { [[ "$1" =~ ^[0-9a-f]{32}$ ]]; }
safe_path() { [[ "$1" == /* && "$1" != *..* && "$1" =~ ^/[A-Za-z0-9_./-]+$ ]]; }

case "${1:-}" in
  run)
    [[ $# -eq 12 ]] || emit_error 'Invalid Thor launcher arguments' 2
    job_id="$2"; work_root="$3"; audio_host="$4"; worker_container="$5"
    model="$6"; limit_seconds="$7"; python_path="$8"; library_path="$9"; image="${10}"
    model_dir="${11}"; hf_home="${12}"
    valid_id "$job_id" || emit_error 'Invalid job id' 2
    safe_path "$work_root" || emit_error 'Invalid work directory' 2
    safe_path "$audio_host" || emit_error 'Invalid audio path' 2
    [[ "$audio_host" == "$work_root/linguacast-transfers/linguacast-$job_id."* ]] || emit_error 'Audio path is outside the private transfer directory' 2
    [[ "$worker_container" == /workspace/* && "$worker_container" != *..* ]] || emit_error 'Worker must be under /workspace' 2
    [[ "$limit_seconds" =~ ^[0-9]{1,6}$ ]] && (( limit_seconds >= 60 && limit_seconds <= 86400 )) || emit_error 'Invalid worker timeout' 2
    [[ "$image" =~ ^[A-Za-z0-9_./:-]+$ ]] || emit_error 'Invalid container image' 2
    for path in "$python_path" "$library_path" "$model_dir" "$hf_home"; do
      [[ -z "$path" || ( "$path" == /workspace/* && "$path" != *..* ) ]] || emit_error 'Container paths must be under /workspace' 2
    done
    [[ -f "$audio_host" ]] || emit_error 'Transferred audio was not found' 1
    container_audio="/workspace/${audio_host#"$work_root"/}"
    container_name="linguacast-$job_id"
    pid_file="$PID_DIR/$job_id.pid"
    output_file="$STATE_DIR/$job_id.out"
    error_file="$STATE_DIR/$job_id.err"
    cleanup_job() {
      # Killing the Docker CLI does not guarantee that dockerd stopped the
      # container. Remove it explicitly on normal exit, timeout, or signal.
      docker rm -f "$container_name" >/dev/null 2>&1 || true
      rm -f -- "$pid_file" "$output_file" "$error_file" "$audio_host"
    }
    trap cleanup_job EXIT
    trap 'exit 143' TERM INT HUP
    umask 077
    exec 9>"$LOCK_FILE"
    if ! flock -n 9; then
      rm -f -- "$audio_host"
      emit_error 'Thor GPU worker is busy; retry the transcription' 75
    fi
    rm -f -- "$output_file" "$error_file"
    relative_audio="${audio_host#"$work_root"/}"
    container_audio="/workspace/$relative_audio"
    /bin/bash -c '
      printf "%s\n" "$$" > "$1"
      shift
      args=(run --rm --init --name "$1" --runtime nvidia --ipc=host --entrypoint python3
        --ulimit memlock=-1 --ulimit stack=67108864
        -v "$2:/workspace" -w /workspace)
      [[ -z "$7" ]] || args+=(-e "PYTHONPATH=$7")
      [[ -z "$8" ]] || args+=(-e "LD_LIBRARY_PATH=$8")
      args+=(-e "THOR_CONTAINER_MODEL_DIR=$9" -e "HF_HOME=${10}"
        -e HTTP_PROXY= -e HTTPS_PROXY= -e ALL_PROXY= -e NO_PROXY=
        -e http_proxy= -e https_proxy= -e all_proxy= -e no_proxy=)
      args+=("$5" "$6" "$3" "$4")
      exec timeout --signal=TERM --kill-after=15s "${11}s" docker "${args[@]}"
    ' thor-worker "$pid_file" "$container_name" "$work_root" "$container_audio" \
      "$model" "$image" "$worker_container" "$python_path" "$library_path" \
      "$model_dir" "$hf_home" "$limit_seconds" >"$output_file" 2>"$error_file"
    status=$?
    rm -f -- "$pid_file" "$audio_host"
    if [[ -s "$output_file" ]]; then
      cat -- "$output_file"
    else
      if (( status == 124 || status == 137 )); then
        emit_error 'Thor transcription exceeded its remote time limit' "$status"
      fi
      detail="$(tail -c 800 -- "$error_file" 2>/dev/null | tr '\n\r' '  ' | sed 's/\\/\\\\/g; s/"/\\"/g')"
      if [[ -n "$detail" ]]; then
        emit_error "Thor container exited with status $status: $detail" "$status"
      fi
      emit_error "Thor container exited with status $status" "$status"
    fi
    if (( status != 0 )); then
      tail -c 1000 -- "$error_file" >&2 2>/dev/null || true
    fi
    rm -f -- "$output_file" "$error_file"
    exit "$status"
    ;;
  cancel)
    [[ $# -eq 4 ]] || exit 2
    job_id="$2"; audio_host="$3"; work_root="$4"
    valid_id "$job_id" || exit 2
    safe_path "$audio_host" && safe_path "$work_root" || exit 2
    [[ "$audio_host" == "$work_root/linguacast-transfers/linguacast-$job_id."* ]] || exit 2
    pid_file="$PID_DIR/$job_id.pid"
    if [[ -f "$pid_file" ]]; then
      pid="$(cat -- "$pid_file" 2>/dev/null || true)"
      if [[ "$pid" =~ ^[0-9]{1,10}$ ]]; then
        kill -TERM "$pid" 2>/dev/null || true
      fi
    fi
    docker rm -f "linguacast-$job_id" >/dev/null 2>&1 || true
    rm -f -- "$pid_file" "$work_root/linguacast-transfers/linguacast-$job_id."*
    ;;
  *)
    emit_error 'Usage: run|cancel ...' 2
    ;;
esac
