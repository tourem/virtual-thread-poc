# Mock d'API externe : FastAPI async, latence ~100ms.
# Doit pouvoir absorber des milliers de requetes concurrentes
# pour ne PAS etre le goulot d'etranglement du benchmark.
FROM python:3.12-slim

WORKDIR /app

RUN pip install --no-cache-dir "fastapi==0.115.4" "uvicorn[standard]==0.32.0"

COPY app.py .

EXPOSE 9000

# uvicorn avec event loop uvloop + plusieurs workers serait possible,
# mais 1 worker async suffit largement pour une latence I/O simulee.
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "9000", "--log-level", "warning"]
