FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app
COPY pyproject.toml README.md* ./
COPY release_gate ./release_gate
RUN pip install ".[dashboard,llm]"

EXPOSE 8000 8501
CMD ["uvicorn", "release_gate.api:app", "--host", "0.0.0.0", "--port", "8000"]
