FROM python:3.11.18-alpine3.25@sha256:ba1173be64ff0075e656f190915238f68698a6586d20def3dcd7fd8e6c859542 AS fixture
WORKDIR /seed
COPY make-data.py ./
RUN python make-data.py

FROM alpine:3.25@sha256:69447917796609cfd4bc55d0e4989e311549510ca3c5ee4eb768e25dce5f78bc
RUN apk upgrade --no-cache && apk add --no-cache apache2-utils
WORKDIR /seed
COPY --from=fixture /seed/posta /seed/postb ./
COPY generate-votes.sh ./
USER 10001:10001
CMD ["/bin/sh", "/seed/generate-votes.sh"]
