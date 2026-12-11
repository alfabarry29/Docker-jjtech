FROM postgres:15.20-alpine@sha256:d8b7ec839863b06e7767043b78fe457abac4a467d515669f33db72fa6a232f0d AS packages

# Use Alpine's packaged helper rather than the upstream PATH alias.
RUN apk upgrade --no-cache \
    && apk add --no-cache su-exec \
    && helper="$(apk info -L su-exec | awk '/(^|\/)su-exec$/ {sub("^/", ""); print "/" $0; exit}')" \
    && test -n "$helper" && test -x "$helper" \
    && ln -sfn "$helper" /usr/local/bin/gosu \
    && test "$(gosu postgres id -un)" = postgres

# Ship the effective package filesystem without the replaced upstream binary.
FROM scratch
COPY --from=packages / /
ENV PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
    LANG=en_US.utf8 PG_MAJOR=15 PG_VERSION=15.20 PGDATA=/var/lib/postgresql/data
VOLUME /var/lib/postgresql/data
ENTRYPOINT ["docker-entrypoint.sh"]
STOPSIGNAL SIGINT
EXPOSE 5432
CMD ["postgres"]
