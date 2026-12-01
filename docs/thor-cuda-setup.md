# Rebuilding the Thor CUDA transcription runtime

The tested runtime uses the existing `ml-pytorch:25.08` Thor container, Python 3.12, CUDA 13.0, and CTranslate2 commit `af9cb4e85b0a25f9e8fcf743fca1d3675be4cb3f` (4.9.1). The source build is necessary because the PyPI AArch64 CTranslate2 wheel does not enable CUDA. The container image must already have access to the Thor GPU. The following commands build in the dedicated `~/ml/work/linguacast-build` directory and install runtime files under `~/ml/work/linguacast-env`. They do not alter the system Python environment.

On Thor:

```bash
mkdir -p ~/ml/work/linguacast-build ~/ml/work/linguacast-env
cd ~/ml/work/linguacast-build
git clone https://github.com/OpenNMT/CTranslate2.git source
git -C source checkout af9cb4e85b0a25f9e8fcf743fca1d3675be4cb3f
git -C source submodule update --init --recursive
docker run --rm -it --runtime nvidia --ipc=host \
  -v "$HOME/ml/work:/workspace" -w /workspace/linguacast-build \
  -e http_proxy= -e https_proxy= -e all_proxy= \
  -e HTTP_PROXY= -e HTTPS_PROXY= -e ALL_PROXY= \
  ml-pytorch:25.08 bash
```

Inside the container:

```bash
cmake -S source -B build \
  -DCMAKE_INSTALL_PREFIX=/workspace/linguacast-env \
  -DWITH_CUDA=ON -DWITH_CUDNN=ON -DWITH_MKL=OFF \
  -DOPENMP_RUNTIME=COMP -DCMAKE_CUDA_ARCHITECTURES=110 \
  -DCMAKE_BUILD_TYPE=Release
cmake --build build -j4
cmake --install build
python3 -m pip install pybind11==2.13.6 wheel
cd source/python
CTRANSLATE2_ROOT=/workspace/linguacast-env \
  python3 setup.py bdist_wheel --dist-dir /workspace/linguacast-build/wheels
python3 -m pip install --no-deps --target /workspace/linguacast-env/site-packages \
  /workspace/linguacast-build/wheels/ctranslate2-4.9.1-cp312-cp312-linux_aarch64.whl \
  faster-whisper==1.2.1 av==16.1.0
```

The tested image provides faster-whisper's other dependencies, including `onnxruntime` for VAD. Keep the image, CUDA, cuDNN, native CTranslate2 library, and wheel compatible. Changes to the image or JetPack require revalidation. To check device visibility in the same container, set `PYTHONPATH=/workspace/linguacast-env/site-packages` and `LD_LIBRARY_PATH=/workspace/linguacast-env/lib`, then run `python3 -c 'import ctranslate2; print(ctranslate2.get_cuda_device_count())'`; a positive result alone does not prove transcription works.

The tested `small.en` CTranslate2 model lives in `~/ml/work/linguacast-env/models/small.en` with `config.json`, `model.bin`, `tokenizer.json`, and `vocabulary.txt`. Provision it from a trusted faster-whisper model cache or allow the worker to download it to the persistent Hugging Face cache on first use. Verify an actual transcription with VAD and word timestamps before enabling the backend. See the README for SSH setup, backend configuration, and failure behavior.
