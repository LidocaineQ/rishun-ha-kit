FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY rishun_bridge /app/rishun_bridge
COPY tools /app/tools

RUN useradd --system --uid 10001 --no-create-home rishun \
    && chown -R rishun:rishun /app

USER rishun

ENTRYPOINT ["python3", "-m", "rishun_bridge"]
CMD ["run"]
