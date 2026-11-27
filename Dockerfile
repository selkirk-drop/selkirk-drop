FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY main.py migrate.py schema.sql ./
COPY migrations ./migrations
EXPOSE 8000
# One worker on purpose: the order-dispatch timers and login limiter run inside the app.
CMD ["sh", "-c", "python migrate.py && uvicorn main:app --host 0.0.0.0 --port 8000 --workers 1"]
