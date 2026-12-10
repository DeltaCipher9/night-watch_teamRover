FROM python:3.13-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py engine.py features.py keywords.py rule_parser.py validation.py ./

ENV PYTHONUNBUFFERED=1
EXPOSE 8000

CMD ["sh", "-c", "gunicorn -w 1 --threads 128 --timeout 30 -b 0.0.0.0:${PORT:-8000} app:app"]
