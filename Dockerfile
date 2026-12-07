FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    A4NB_CONFIG=/config/config.yaml \
    A4NB_OUTPUT_DIR=/output

# fonts-liberation: Unicode fonts for the page. cups-client: the `lp` command
# for the optional CUPS printer backend.
RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-liberation cups-client \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.lock .
RUN pip install --no-cache-dir -r requirements.lock

COPY a4newsbot ./a4newsbot
COPY config.example.yaml ./config.example.yaml

RUN useradd --uid 1000 --create-home bot \
    && mkdir -p /config /output && chown bot:bot /output
USER bot

VOLUME ["/output"]
ENTRYPOINT ["python", "-m", "a4newsbot"]
CMD ["run"]
