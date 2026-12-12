# Example Voting App

A simple distributed application running across multiple Docker containers.

## Getting started

Download [Docker Desktop](https://www.docker.com/products/docker-desktop) for Mac or Windows. [Docker Compose](https://docs.docker.com/compose) will be automatically installed. On Linux, make sure you have the latest version of [Compose](https://docs.docker.com/compose/install/).

This solution uses Python, Node.js, .NET, with Redis for messaging and Postgres for storage.

The Postgres password is read from a secret file. Create it once (the `.secrets/` folder is git-ignored), or point `POSTGRES_PASSWORD_PATH` at your own file:

```shell
mkdir -p .secrets
openssl rand -base64 32 > .secrets/postgres_password
```

Run in this directory to build and run the app:

```shell
docker compose up
```

The `vote` app will be running at [http://localhost:15002](http://localhost:15002), and the `results` will be at [http://localhost:15003](http://localhost:15003).

To reload `vote` and `result` when you edit their source, add the dev overlay:

```shell
docker compose -f docker-compose.yml -f docker-compose.dev.yml up --build
```

To seed 3000 test votes, run `docker compose --profile seed up seed`. To run the browser test, run `docker compose -f result/docker-compose.test.yml up --build --exit-code-from sut`.

Postgres data lives in the `db-data-streams` volume. Votes in the older `db-data` volume are not migrated automatically.

`docker-stack.yml`, `docker-compose.images.yml` and `k8s-specifications/` still run the prebuilt `dockersamples/*` images, not the code in this folder.

Alternately, if you want to run it on a [Docker Swarm](https://docs.docker.com/engine/swarm/), first make sure you have a swarm. If you don't, run:

```shell
docker swarm init
```

Once you have your swarm, in this directory run:

```shell
docker stack deploy --compose-file docker-stack.yml vote
```

## Run the app in Kubernetes

The folder k8s-specifications contains the YAML specifications of the Voting App's services.

Run the following command to create the deployments and services. Note it will create these resources in your current namespace (`default` if you haven't changed it.)

```shell
kubectl create -f k8s-specifications/
```

The `vote` web app is then available on port 31000 on each host of the cluster, the `result` web app is available on port 31001.

To remove them, run:

```shell
kubectl delete -f k8s-specifications/
```

## Architecture

![Architecture diagram](architecture.excalidraw.png)

* A front-end web app in [Python](/vote) which lets you vote between two options
* A [Redis](https://hub.docker.com/_/redis/) which collects new votes
* A [.NET](/worker/) worker which consumes votes and stores them in…
* A [Postgres](https://hub.docker.com/_/postgres/) database backed by a Docker volume
* A [Node.js](/result) web app which shows the results of the voting in real time

## Notes

The voting application only accepts one vote per client browser. It does not register additional votes if a vote has already been submitted from a client.

This isn't an example of a properly architected perfectly designed distributed app... it's just a simple
example of the various types of pieces and languages you might see (queues, persistent data, etc), and how to
deal with them in Docker at a basic level.
