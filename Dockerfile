FROM python:3.12-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app

# Install exactly the versions in uv.lock, the ones the tests ran against,
# never whatever is newest on PyPI the day the image is built.
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never

# llama.cpp, for the names of the themes (mail_mcp.namer), is built here from
# the source of llama-cpp-python, for processors with AVX, F16C and FMA but
# without AVX2 (an A10-7850K, say): no instruction of a newer processor,
# whatever the processor of the build.
RUN apt-get update \
 && apt-get install -y --no-install-recommends build-essential cmake \
 && rm -rf /var/lib/apt/lists/*
ENV CMAKE_ARGS="-DGGML_NATIVE=OFF -DGGML_AVX=ON -DGGML_AVX2=OFF -DGGML_FMA=ON -DGGML_F16C=ON -DGGML_BMI2=OFF -DGGML_AVX512=OFF -DGGML_AVX_VNNI=OFF"

# The dependencies first, in a layer of their own: a change of the code alone
# does not build llama.cpp again.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project --extra namer \
      --python /usr/local/bin/python3.12

COPY src/ ./src/
RUN uv sync --frozen --no-dev --no-editable --extra namer --python /usr/local/bin/python3.12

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
RUN python /tmp/fetch_model.py /opt/mail-mcp/model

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
RUN python /tmp/fetch_namer.py /opt/mail-mcp/namer

FROM python:3.12-slim AS runtime

# Tesseract, for the OCR of pictures and scanned PDF pages (mail_mcp.ocr): the
# library and its French and English models from Debian, not the tesseract
# program, whose own dependencies would more than double what this adds.
# libgomp1: the OpenMP threads of llama.cpp (mail_mcp.namer).
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      libtesseract5 tesseract-ocr-fra tesseract-ocr-eng libgomp1 \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY --from=builder /app/.venv /app/.venv
COPY --from=model /opt/mail-mcp/model /opt/mail-mcp/model
COPY --from=namer /opt/mail-mcp/namer /opt/mail-mcp/namer

ENV PATH="/app/.venv/bin:$PATH"
ENV PYTHONUNBUFFERED=1

EXPOSE 8000

ENTRYPOINT ["mail-mcp"]
