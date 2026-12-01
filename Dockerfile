FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd -u 10001 -m archive && mkdir /files && chown archive /files
COPY archive ./archive
COPY tests ./tests
RUN chmod -R a+rX /app/archive /app/tests
USER archive
CMD ["sh","-ec","python -m archive.migrate && exec gunicorn --bind 0.0.0.0:8000 --workers 2 archive.web:app"]
