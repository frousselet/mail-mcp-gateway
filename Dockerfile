FROM python:3.12-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app

# Install exactly the versions in uv.lock, the ones the tests ran against,
# never whatever is newest on PyPI the day the image is built.
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never

COPY pyproject.toml uv.lock README.md ./
COPY src/ ./src/

RUN uv sync --frozen --no-dev --no-editable --python /usr/local/bin/python3.12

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

FROM python:3.12-slim AS runtime

# Tesseract, for the OCR of pictures and scanned PDF pages (mail_mcp.ocr): the
# library and its French and English models from Debian, not the tesseract
# program, whose own dependencies would more than double what this adds.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      libtesseract5 tesseract-ocr-fra tesseract-ocr-eng \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY --from=builder /app/.venv /app/.venv
COPY --from=model /opt/mail-mcp/model /opt/mail-mcp/model

ENV PATH="/app/.venv/bin:$PATH"
ENV PYTHONUNBUFFERED=1

EXPOSE 8000

ENTRYPOINT ["mail-mcp"]
