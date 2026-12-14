# The image runs on a distroless base (gcr.io/distroless/cc-debian13): no
# shell, no package manager, no other program than Python, as the user nonroot
# (65532), never root. Python 3.12 itself comes from the official image (the
# version the tests run on), with the system libraries it, Tesseract and the
# dependencies need that the base lacks (docker/runtime_files.py).
#
# The layers of the image, from the one that changes least to the one that
# changes most: the two models, Python and Tesseract, the dependencies, then
# the code of the gateway (a few MB). An update of the code alone then downloads only the
# code. Each copy from another stage is a whole tree whose dates are set to
# 1970 (touch -d @0), copied with --link: the same files make the same layer,
# byte for byte, whatever was rebuilt around it, the weekly rebuild without
# cache included. Without that, the dates of the files, and of the folders
# that COPY makes, gave a new layer of 1.4 GB at each build.

FROM python:3.12-slim AS builder

# uv at a set version: each new one (one or two a week) would otherwise make
# every layer after this one new, llama.cpp built again included. Raise it by
# hand.
COPY --from=ghcr.io/astral-sh/uv:0.13.14 /uv /usr/local/bin/uv

WORKDIR /app

# Install exactly the versions in uv.lock, the ones the tests ran against,
# never whatever is newest on PyPI the day the image is built.
ENV UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never

# The .pyc files, made here since the container is read-only: checked against
# a hash of their source, not its date, so the dates set to 1970 keep them
# valid; made by one process, in order, so the same sources give the same
# files (uv's workers in parallel did not, now and then).
ENV COMPILE="/app/.venv/bin/python -B -m compileall -q --invalidation-mode checked-hash"

# llama.cpp, for the names of the themes (mail_mcp.namer), is built here from
# the source of llama-cpp-python, for processors with AVX, F16C and FMA but
# without AVX2 (an A10-7850K, say): no instruction of a newer processor,
# whatever the processor of the build.
RUN apt-get update \
 && apt-get install -y --no-install-recommends build-essential cmake \
 && rm -rf /var/lib/apt/lists/*
ENV CMAKE_ARGS="-DGGML_NATIVE=OFF -DGGML_AVX=ON -DGGML_AVX2=OFF -DGGML_FMA=ON -DGGML_F16C=ON -DGGML_BMI2=OFF -DGGML_AVX512=OFF -DGGML_AVX_VNNI=OFF"

# The dependencies first, in a stage of their own: a change of the code, or of
# the README, does not build llama.cpp again.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project --extra namer \
      --python /usr/local/bin/python3.12 \
 && $COMPILE /app/.venv/lib \
 && mkdir -p /out/app \
 && cp -a /app/.venv /out/app/ \
 && find /out -exec touch -h -d @0 {} +

# The gateway itself, alone in /project: the files its RECORD lists (the package,
# its metadata, the mail-mcp and mail-mcp-web commands) and its .pyc files.
FROM builder AS project

COPY README.md ./
COPY src/ ./src/
RUN uv sync --frozen --no-dev --no-editable --extra namer --python /usr/local/bin/python3.12 \
 && cd /app/.venv/lib/python3.12/site-packages \
 && $COMPILE mail_mcp \
 && { cut -d, -f1 multi_mcp_gateway-*.dist-info/RECORD; find mail_mcp -name '*.pyc'; } \
    | xargs realpath -m --relative-to=/ > /tmp/files \
 && mkdir /project \
 && cd / && xargs -a /tmp/files cp -a --parents -t /project \
 && find /project -exec touch -h -d @0 {} +

# The embedding model of the search by meaning (mail_mcp.semantic):
# intfloat/multilingual-e5-small (MIT licence), as converted to ONNX and
# quantized to 8 bits by Xenova, at a pinned commit, each file checked against
# its SHA-256. On mail-like French and English searches it ranked best of the
# small models tried, and gave the same answers on an emulated processor
# without AVX2.
FROM python:3.12-slim AS model

ARG MODEL_REPO=Xenova/multilingual-e5-small
ARG MODEL_REVISION=761b726dd34fb83930e26aab4e9ac3899aa1fa78
ARG MODEL_FILE=onnx/model_quantized.onnx
ARG MODEL_SHA256=f80102d3f2a1229f387d3c81909990d8945513e347b0eab049f7de3c6f98c193
ARG TOKENIZER_FILE=tokenizer.json
ARG TOKENIZER_SHA256=0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39
ARG MODEL_DIMENSIONS=384
ARG MODEL_POOLING=mean
ARG MODEL_QUERY_PREFIX="query: "
ARG MODEL_PASSAGE_PREFIX="passage: "

COPY docker/fetch_model.py /tmp/fetch_model.py
RUN python /tmp/fetch_model.py /out/opt/mail-mcp/model \
 && find /out -exec touch -h -d @0 {} +

# The language model that names the themes of the mail no listed theme fits
# (mail_mcp.namer): Qwen3.5-2B (Apache 2.0 licence) in 4 bits (Q4_K_M), as
# converted to GGUF by Unsloth, at a pinned commit, checked against its
# SHA-256. Of four small models tried on groups of made-up mail, it took the
# right theme of the list most often (12 of 17), and gave readable names to
# the others.
FROM python:3.12-slim AS namer

ARG NAMER_REPO=unsloth/Qwen3.5-2B-GGUF
ARG NAMER_REVISION=f6d5376be1edb4d416d56da11e5397a961aca8ae
ARG NAMER_FILE=Qwen3.5-2B-Q4_K_M.gguf
ARG NAMER_SHA256=aaf42c8b7c3cab2bf3d69c355048d4a0ee9973d48f16c731c0520ee914699223
ARG NAMER_LICENCE=apache-2.0
ARG NAMER_TEMPLATE=chatml

COPY docker/fetch_model.py docker/fetch_namer.py /tmp/
RUN python /tmp/fetch_namer.py /out/opt/mail-mcp/namer \
 && find /out -exec touch -h -d @0 {} +

# Python, Tesseract and the system libraries they and the dependencies need,
# as a tree for the distroless base: the libraries it already has are left
# out. Tesseract, for the OCR of pictures and scanned PDF pages
# (mail_mcp.ocr): the library and its French and English models from Debian,
# not the tesseract program, whose own dependencies would more than double
# what this adds. The base's libgomp serves the OpenMP threads of llama.cpp
# (mail_mcp.namer). pip and ensurepip are left out (nothing is installed at
# run time), and Tk, which the official image has no library for. /data
# belongs to nonroot, so that a new volume does.
FROM python:3.12-slim AS system

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      libtesseract5 tesseract-ocr-fra tesseract-ocr-eng \
 && rm -rf /var/lib/apt/lists/*

COPY --from=gcr.io/distroless/cc-debian13:nonroot / /base/
COPY --from=builder /out/app/.venv /app/.venv
COPY docker/runtime_files.py /tmp/runtime_files.py
RUN cd /usr/local/lib/python3.12 \
 && rm -rf site-packages/* ensurepip tkinter idlelib turtledemo lib-dynload/_tkinter.* \
 && python /tmp/runtime_files.py /base /out \
      /usr/local/bin/python3.12 /usr/local/lib/python3.12 \
      "$(python -c 'import sysconfig; print(sysconfig.get_config_var("LIBDIR") + "/" + sysconfig.get_config_var("INSTSONAME"))')" \
      /usr/share/tesseract-ocr \
      $(dpkg -L libtesseract5 | grep '/libtesseract\.so\.') \
      --scan /app/.venv \
 && mkdir -p /owned/data \
 && find /out /owned -exec touch -h -d @0 {} +

FROM gcr.io/distroless/cc-debian13:nonroot AS runtime

COPY --link --from=model /out/ /
COPY --link --from=namer /out/ /
COPY --link --from=system /out/ /
COPY --link --from=system --chown=65532:65532 /owned/ /
COPY --link --from=builder /out/ /
COPY --link --from=project /project/ /

WORKDIR /app
USER 65532:65532

ENV PATH="/app/.venv/bin:$PATH"
ENV PYTHONUNBUFFERED=1 LANG=C.UTF-8

EXPOSE 8000

ENTRYPOINT ["mail-mcp"]
