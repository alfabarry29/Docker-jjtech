# Run the SDK on the builder architecture and publish for the target architecture.
FROM --platform=$BUILDPLATFORM mcr.microsoft.com/dotnet/sdk:10.0-noble@sha256:aff8e56307cc2389d1b07d60a2d9512402361d445be6e24630e1edf89ae50bcd AS build
ARG TARGETARCH

WORKDIR /source
COPY Worker.csproj packages.lock.json ./
RUN dotnet restore --locked-mode -p:UseAppHost=false

COPY Program.cs ./
RUN dotnet publish -c Release -o /app -a "$TARGETARCH" --self-contained false --no-restore -p:UseAppHost=false

FROM mcr.microsoft.com/dotnet/runtime:10.0-noble@sha256:521b9fe16b7ddb58d74c6b8c2a9a5cce1c1b75cfa9a76a51086a88362a10f4d8
RUN apt-get -o Acquire::http::No-Cache=true update && \
    apt-get upgrade -y --no-install-recommends && \
    rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY --from=build /app/ ./
USER $APP_UID
ENTRYPOINT ["dotnet", "Worker.dll"]
