# syntax=docker/dockerfile:1
ARG TARGETARCH
FROM python:3.11.18-alpine3.25@sha256:ba1173be64ff0075e656f190915238f68698a6586d20def3dcd7fd8e6c859542 AS browser-arm64
ADD --checksum=sha256:d5ab64c278bdc6902aa45101a5b35901436e6f1334c4792a5272a1f1976f1359 https://storage.googleapis.com/chrome-for-testing-public/159.0.8154.59/linux-arm64/chrome-headless-shell-linux-arm64.zip /tmp/browser.zip
RUN unzip -q /tmp/browser.zip -d /opt && mv /opt/chrome-headless-shell-linux-arm64 /opt/chromium && chmod 0755 /opt/chromium/chrome-headless-shell

FROM python:3.11.18-alpine3.25@sha256:ba1173be64ff0075e656f190915238f68698a6586d20def3dcd7fd8e6c859542 AS browser-amd64
ADD --checksum=sha256:175781202ddace36fc99c5f7ea3d610bb43a6e0bebe318ac61fd4480b0d3f693 https://storage.googleapis.com/chrome-for-testing-public/159.0.8154.59/linux64/chrome-headless-shell-linux64.zip /tmp/browser.zip
RUN unzip -q /tmp/browser.zip -d /opt && mv /opt/chrome-headless-shell-linux64 /opt/chromium && chmod 0755 /opt/chromium/chrome-headless-shell

FROM browser-${TARGETARCH} AS browser
FROM node:22.24.0-bookworm-slim@sha256:bb1bfa8eeb0ecbb463fc52f1b689d147b73f53cc57ab6cf0d22eb27504e27070 AS dependencies
WORKDIR /tests
COPY package.json package-lock.json ./
RUN npm ci --omit=dev

FROM ubuntu:24.04@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391
ENV PLAYWRIGHT_CHROMIUM_EXECUTABLE=/opt/chromium/chrome-headless-shell
COPY --from=dependencies /usr/local/bin/node /usr/local/bin/node
COPY --from=dependencies /tests/node_modules /tests/node_modules
WORKDIR /tests
RUN apt-get -o Acquire::http::No-Cache=true update && \
    apt-get upgrade -y --no-install-recommends && \
    apt-get install -y --no-install-recommends ca-certificates libstdc++6 libatomic1 && \
    node node_modules/playwright/cli.js install-deps chromium && \
    rm -rf /var/lib/apt/lists/* && \
    useradd --create-home --uid 1001 pwuser
COPY --from=browser /opt/chromium/ /opt/chromium/
COPY browser.cjs ./
USER pwuser
CMD ["node", "browser.cjs"]
