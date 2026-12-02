FROM python:3.12-slim-bookworm AS app
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY barni_monitor barni_monitor
ENV PYTHONUNBUFFERED=1

FROM mcr.microsoft.com/playwright/python:v1.51.0-noble AS api
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY barni_monitor barni_monitor
ENV PYTHONUNBUFFERED=1 PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

FROM app AS spark
RUN set -e; \
    for i in 1 2 3 4 5; do apt-get -o Acquire::Retries=3 -o Acquire::http::Pipeline-Depth=0 update && break || sleep 2; done; \
    for i in 1 2 3 4 5; do apt-get -o Acquire::Retries=3 -o Acquire::http::Pipeline-Depth=0 install -y --no-install-recommends openjdk-17-jre-headless && break || sleep 2; done; \
    java -version; \
    rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir pyspark==4.0.1
ENV PYSPARK_PYTHON=python PYTHONPATH=/app SPARK_LOCAL_IP=127.0.0.1
CMD ["spark-submit", "--master", "local[2]", "--packages", "org.apache.spark:spark-sql-kafka-0-10_2.13:4.0.1", "/app/barni_monitor/stream.py"]
