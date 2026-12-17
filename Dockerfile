# FraudLensDoc: offline reviewer app with the fictional demo data built in.
#   docker build -t fraudlensdoc .
#   docker run --rm -p 8501:8501 fraudlensdoc     then open http://localhost:8501
FROM python:3.11-slim

# system libraries OpenCV needs for reading scans
RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt pyproject.toml ./
COPY src ./src
RUN pip install --no-cache-dir -r requirements.txt && pip install --no-cache-dir -e .

COPY bench ./bench
COPY app ./app
COPY api ./api
COPY tests ./tests
# Build the fictional benchmark and results once, with the fixed seed, so the app runs offline.
RUN python -m bench.generate --seed 7 && python -m bench.evaluate

RUN useradd --create-home reviewer && mkdir -p var && chown reviewer var
USER reviewer

EXPOSE 8501
CMD ["streamlit", "run", "app/streamlit_app.py", "--server.address=0.0.0.0", "--server.headless=true", "--browser.gatherUsageStats=false"]
