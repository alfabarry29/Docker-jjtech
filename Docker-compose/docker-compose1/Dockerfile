FROM nginx

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

LABEL Project="jjtech"

WORKDIR /usr

COPY index.html /usr/share/nginx/html/

EXPOSE 80

# # CMD sleep 5 or ["sleep", "10"]
# ENTRYPOINT ["sleep"]
# CMD ["10"]
