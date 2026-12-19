# windBlick

## Run with Docker

Use Docker with Linux containers and the Docker Compose plugin. Run the commands from the repository root.

Start both services and wait for their health checks.

```sh
docker compose up --build -d --wait
```

Open the [frontend](http://localhost:8080) or [FastAPI documentation](http://localhost:8000/docs). The frontend serves the compiled Vue app and proxies `/api/` to FastAPI on the Compose network. It also forwards turbine queries to the NRW WFS. Rendering uses the NRW terrain and surface services over HTTPS.

### Run one service

```sh
docker compose up --build -d --wait backend
```

```sh
docker compose up --build -d --wait frontend
```

Each command starts only the named service. If you start both separately under the same Compose project, the frontend reaches `backend:8000` automatically. To use a different backend, set `WINDBLICK_BACKEND_UPSTREAM` to an address reachable from the frontend container before starting it. For example, `host.docker.internal:8000` reaches a backend listening on the Docker host and accessible to containers.

Set `WINDBLICK_FRONTEND_PORT` or `WINDBLICK_BACKEND_PORT` in the shell or a root `.env` to override the published ports. The default bind address is `127.0.0.1` and can be set with `WINDBLICK_BIND_IP`.

View service logs or stop the stack.

```sh
docker compose logs -f
docker compose down
```
