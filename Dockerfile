# FraudLensDoc: offline reviewer app with the fictional demo data built in.
#   docker build -t fraudlensdoc .
#   docker run --rm -p 8501:8501 fraudlensdoc     then open http://localhost:8501
# To keep reviewer accounts, the decision log and its checkpoint, and to answer only this computer:
#   docker run --rm -p 127.0.0.1:8501:8501 -v fraudlens-var:/app/var \
#     -v fraudlens-checkpoint:/app/checkpoint fraudlensdoc
FROM python:3.11-slim

# system libraries OpenCV needs for reading scans
RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

# The OCR runtime reports usage to its maker over the internet unless told not to.
ENV ORT_DISABLE_TELEMETRY=1

WORKDIR /app
COPY requirements.txt pyproject.toml ./
COPY src ./src
RUN pip install --no-cache-dir -r requirements.txt && pip install --no-cache-dir -e .

COPY bench ./bench
COPY app ./app
COPY api ./api
COPY tests ./tests
# Build the fictional benchmark, results and batch once, with fixed seeds, so the app runs offline
# and never needs to write to them: the account it runs as can only write to var, and to
# checkpoint, where the decision log's checkpoint is kept apart from the log.
RUN python -m bench.generate --seed 7 && python -m bench.evaluate && python -m bench.batch

ENV FRAUDLENSDOC_CHECKPOINTS=/app/checkpoint
RUN useradd --create-home reviewer && mkdir -p var checkpoint && chown reviewer var checkpoint
USER reviewer

EXPOSE 8501
CMD ["streamlit", "run", "app/streamlit_app.py", "--server.address=0.0.0.0", "--server.headless=true", "--browser.gatherUsageStats=false"]
