# Alice on Railway (or any Docker host). The landing page in web/ is deployed separately.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY alice ./alice
COPY main.py cli.py ./

# Telegram polls, WhatsApp (if its secrets are set) listens on $PORT.
CMD ["python", "main.py"]
