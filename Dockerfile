FROM python:3.12-slim
WORKDIR /srv/voice-agent-kivo
RUN apt-get update \
    && apt-get install -y --no-install-recommends libatomic1 \
    && rm -rf /var/lib/apt/lists/*
COPY pyproject.toml ./
COPY agent agent
COPY app app
COPY browser browser
COPY voice voice
COPY web web
RUN pip install --no-cache-dir -e '.[voice]'
RUN playwright install --with-deps chromium
ENV PYTHONUNBUFFERED=1
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
