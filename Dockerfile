FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd -u 10001 -m archive && mkdir /files && chown archive /files
ARG WITH_TDLIB=0
RUN if [ "$WITH_TDLIB" = 1 ]; then \
      echo 'tdjson==1.8.71.post1 --hash=sha256:b2b3d967f32c8bd5d88a29d6a624849941ec1e051cae2256b2a9dc34f192cf7c' | \
        pip install --no-cache-dir --only-binary=:all: --no-deps --require-hashes -r /dev/stdin && \
      install -d -m 0700 -o archive -g archive /state /key; \
    fi
COPY archive ./archive
COPY tests ./tests
RUN chmod -R a+rX /app/archive /app/tests
USER archive
CMD ["sh","-ec","python -m archive.migrate && exec gunicorn --no-control-socket --bind 0.0.0.0:8000 --workers 2 --threads 2 archive.web:app"]
