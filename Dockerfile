FROM python:3.12-slim

LABEL org.opencontainers.image.source="https://github.com/blazenxt/BlazeAccStore"
LABEL org.opencontainers.image.description="SGXCODEX / BlazeAccStore Bot & Mini App Web Store (aiogram v3, aiohttp, Telethon, aiosqlite)"
LABEL org.opencontainers.image.licenses="MIT"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --upgrade pip && pip install -r requirements.txt

COPY . .
RUN mkdir -p /app/data

VOLUME ["/app/data"]
EXPOSE 8792

CMD ["python", "bot.py"]
