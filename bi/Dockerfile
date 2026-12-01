FROM apache/superset:4.1.2
USER root
RUN pip install --no-cache-dir 'clickhouse-connect>=0.8,<0.9'
COPY . /bi
USER superset
ENTRYPOINT ["/bin/sh", "/bi/start.sh"]
