FROM python:3.11.18-alpine3.25@sha256:ba1173be64ff0075e656f190915238f68698a6586d20def3dcd7fd8e6c859542 AS base
ENV python:3.11.18-alpine3.25@sha256:ba1173be64ff0075e656f190915238f68698a6586d20def3dcd7fd8e6c859542DONTWRITEBYTECODE=1
RUN apk upgrade --no-cache && \
    addgroup -g 10001 app && \
    adduser -D -H -u 10001 -G app -s /sbin/nologin app
WORKDIR /usr/local/app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt && pip uninstall -y setuptools
EXPOSE 80

FROM base AS dev
RUN pip install --no-cache-dir watchdog==7.1.1
USER 10001:10001
CMD ["python", "app.py"]

FROM base AS final
COPY app.py queue_admin.py queue_producer.py ./
COPY templates/ ./templates/
COPY static/ ./static/
USER 10001:10001
CMD ["gunicorn", "app:app", "-b", "0.0.0.0:80", "--log-file", "-", "--access-logfile", "-", "--workers", "4", "--keep-alive", "0"]
