FROM python:3.12-slim

WORKDIR /app

COPY requirements_web.txt .
RUN pip install --no-cache-dir -r requirements_web.txt

COPY service ./service
COPY docs ./docs
COPY outputs/model_rf_numpy.npz outputs/s2_bands_6ch.npz outputs/metrics.json outputs/areas_by_zone.csv outputs/passport.json ./outputs/

EXPOSE 8085
CMD ["sh", "-c", "uvicorn service.app:app --host 0.0.0.0 --port ${PORT:-8085}"]
