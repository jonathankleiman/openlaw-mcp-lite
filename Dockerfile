FROM python:3.12-slim

ENV HOST=0.0.0.0 \
    OPENLAW_DB=/tmp/openlaw/ontario_cases.db \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY openlaw_mcp ./openlaw_mcp
COPY run_server.py .

EXPOSE 8001

CMD ["python", "/app/run_server.py", "--transport", "http"]
