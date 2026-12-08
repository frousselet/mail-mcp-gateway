FROM python:3.12-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app

# Install exactly the versions in uv.lock, the ones the tests ran against,
# never whatever is newest on PyPI the day the image is built.
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never

COPY pyproject.toml uv.lock README.md ./
COPY src/ ./src/

RUN uv sync --frozen --no-dev --no-editable --python /usr/local/bin/python3.12

# The embedding model of the search by meaning (mail_mcp.semantic): a small
# multilingual model, quantized to 8 bits, at a pinned commit, each file
# checked against its SHA-256. MIT licence.
FROM python:3.12-slim AS model

ARG MODEL_REPO=intfloat/multilingual-e5-small
ARG MODEL_REVISION=614241f622f53c4eeff9890bdc4f31cfecc418b3
ARG MODEL_FILE=onnx/model_qint8_avx512_vnni.onnx
ARG MODEL_SHA256=dd476dd0c2514e9b9be83aeb3853fac0763e0bdf4a71645407587d77c48a2d88
ARG TOKENIZER_FILE=onnx/tokenizer.json
ARG TOKENIZER_SHA256=0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39
ARG MODEL_DIMENSIONS=384
ARG MODEL_POOLING=mean
ARG MODEL_QUERY_PREFIX="query: "
ARG MODEL_PASSAGE_PREFIX="passage: "

COPY docker/fetch_model.py /tmp/fetch_model.py
RUN python /tmp/fetch_model.py /opt/mail-mcp/model

FROM python:3.12-slim AS runtime

WORKDIR /app

COPY --from=builder /app/.venv /app/.venv
COPY --from=model /opt/mail-mcp/model /opt/mail-mcp/model

ENV PATH="/app/.venv/bin:$PATH"
ENV PYTHONUNBUFFERED=1

EXPOSE 8000

ENTRYPOINT ["mail-mcp"]
