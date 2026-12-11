FROM node:22-alpine3.25@sha256:2dcba0c1231f6aeb65339ab6c76a46f4c1e5f697de5a48243abdcbf50edbc498 AS node

FROM node AS dependencies
WORKDIR /deps
COPY package.json package-lock.json ./
RUN npm ci --omit=dev

FROM dependencies AS app
WORKDIR /usr/local/app
COPY server.js ./
COPY views/index.html views/app.js ./views/
COPY views/stylesheets/ ./views/stylesheets/

FROM app AS dev
RUN apk upgrade --no-cache && \
    apk add --no-cache tini && \
    npm install --global nodemon@3.1.10 && \
    npm cache clean --force
# Keep dependencies available when Compose bind-mounts the source directory.
RUN mv /deps/node_modules /node_modules
ENV PORT=80
EXPOSE 80
USER 1000:1000
ENTRYPOINT ["/sbin/tini", "--"]
CMD ["nodemon", "--signal", "SIGTERM", "server.js"]

FROM alpine:3.25@sha256:69447917796609cfd4bc55d0e4989e311549510ca3c5ee4eb768e25dce5f78bc AS final
RUN apk upgrade --no-cache && \
    apk add --no-cache ca-certificates libstdc++ tini && \
    addgroup -g 1000 node && \
    adduser -D -u 1000 -G node -s /sbin/nologin node
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=dependencies /deps/node_modules /node_modules
WORKDIR /usr/local/app
COPY --from=app /usr/local/app/ ./
ENV PORT=80
EXPOSE 80
USER 1000:1000
ENTRYPOINT ["/sbin/tini", "--"]
CMD ["node", "server.js"]
