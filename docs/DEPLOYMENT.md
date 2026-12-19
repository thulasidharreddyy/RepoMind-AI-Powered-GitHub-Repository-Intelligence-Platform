# RepoMind deployment guide

RepoMind can run on a developer computer or on a server people can reach. Docker packages the app and its services; Docker Compose starts and connects those packages. Docker is not a hosting provider by itself. A live deployment still needs a machine or platform that stays online, a public web endpoint, storage, and a reachable inference service if AI features are enabled.

## Current public-access boundary

JWT authentication, per-user ownership, and Phase 11 rate-limiting/API hardening are implemented. Keep Compose mappings on loopback and use a TLS reverse proxy or private authenticated gateway for internet-facing exposure; configure trusted proxies (`RATE_LIMIT_TRUST_PROXY_HEADERS` / `RATE_LIMIT_TRUSTED_PROXIES`), `EXPOSE_API_DOCS=false`, and `EXPOSE_DETAILED_HEALTH=false` in production. [API Reference & Security](api/API_REFERENCE_AND_SECURITY.md)

The browser uses one origin: Nginx serves the React app and forwards `/api/*` to FastAPI. PostgreSQL, ChromaDB files, and Ollama stay behind the app network. The Ollama API has no authentication configured by RepoMind today; use private networking or a VPN to reach a remote Ollama host. Do not put Ollama directly on a public IP or rely on CORS as a security boundary.

## Run locally with Docker Compose

### Prerequisites

- Docker Desktop on Windows or Mac, or Docker Engine with the Compose plugin on Linux.
- About 8 GB of available memory to start the app. Ollama and repository embedding benefit from more memory. The first builds and model downloads can take a while because PyTorch and the language models are large.

### First run

From the repository root, if `.env` does not already exist, copy the sample file. Create local-only keys with Python's standard library:

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
py -c "import base64,secrets; print('SECRET_KEY='+secrets.token_hex(32)); print('GITHUB_TOKEN_ENCRYPTION_KEY='+base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"
```

For a new installation, set a unique URL-safe `POSTGRES_PASSWORD` in `.env` and replace the matching `CHANGE_ME` fields with the two generated keys. Preserve existing installations' credentials. Keep `.env` private. If the `py` launcher is unavailable, use `python` on Windows or `python3` on macOS/Linux. (If an older local `.env` defines `OLLAMA_BASE_URL=http://localhost:11434` for native host runs without `COMPOSE_OLLAMA_BASE_URL=http://ollama:11434`, add `COMPOSE_OLLAMA_BASE_URL=http://ollama:11434` as shown in `.env.example` before starting `--profile local-ollama`.)

Start the app and the optional Ollama model service:

```powershell
docker compose --profile local-ollama up --build -d
docker compose logs -f ollama-pull
```

The pull service exits after downloading the configured model (`qwen2.5:3b` by default). Wait for that download to finish, then open:

- App: [http://localhost:8080](http://localhost:8080)
- API health: [http://localhost:8080/api/v1/health](http://localhost:8080/api/v1/health)
- API docs: [http://localhost:8080/api/docs](http://localhost:8080/api/docs)

The first repository embedding downloads `BAAI/bge-small-en-v1.5` into the persistent `/var/cache/repomind/models` volume (`EMBEDDING_CACHE_DIR` and `HF_HOME=/var/cache/repomind/models/hf`). Ollama model files, embedding files, PostgreSQL data, and ChromaDB data are stored in named Docker volumes.

Useful commands:

```powershell
docker compose ps
docker compose logs -f backend
docker compose stop
docker compose start
docker compose down
```

`docker compose down` removes containers and networks but keeps the data volumes. `docker compose down --volumes` also deletes PostgreSQL, ChromaDB, embedding cache, and Ollama model data. Treat that command as a data wipe.

### Use Ollama installed on the host or on another server

Skip the profile and set `OLLAMA_BASE_URL` in `.env` (or set `COMPOSE_OLLAMA_BASE_URL` if keeping `OLLAMA_BASE_URL=http://localhost:11434` for native runs) to a URL the backend container can reach. For example, Docker Desktop can use `http://host.docker.internal:11434` for a host Ollama service. A remote service should use a private address reachable over a VPN or private network. The Ollama service does not publish a port in this Compose file.

To start the app without a local model service:

```powershell
docker compose up --build -d
```

The repository browser and storage-backed features can still run. Chat and agent responses will be unavailable until the configured Ollama endpoint is reachable and has the selected model.

## Production deployment choices

### Recommended first live host: one VM with Compose

For a small personal deployment, use a Linux VM with enough memory for Python, CPU embeddings, and the selected Ollama model. Run this Compose stack on the VM, keep its published ports on `127.0.0.1`, and put host Nginx or Caddy in front of the frontend on port `8080`. Use a durable disk for `postgres_data` and `chroma_data`; back them up separately. If inference is too heavy for this VM, run Ollama on another private server and set `OLLAMA_BASE_URL` to that private endpoint.

On the server:

1. Install Docker Engine and Compose, clone the repository, and copy `deploy/.env.production.example` to `.env`.
2. Set unique secrets, a long URL-safe PostgreSQL password, `ENVIRONMENT=production`, `DEBUG=false`, the public domain, and the permitted CORS origin. Set `OLLAMA_BASE_URL` to the private Ollama endpoint (Docker Compose honors `OLLAMA_BASE_URL` directly unless `COMPOSE_OLLAMA_BASE_URL` overrides it).
3. Keep the Compose port bindings on `127.0.0.1`. Allow inbound traffic to ports 80 and 443 only; do not open 5432, 8000, or 11434 on the server firewall.
4. Start with `docker compose up --build -d`. The backend container applies Alembic migrations before starting FastAPI.
5. Configure host Nginx using [`deploy/nginx/repomind.conf.example`](../deploy/nginx/repomind.conf.example), replace the example domain and certificate paths, and reload Nginx.
6. Verify `/api/v1/health`, inspect service logs, and confirm that the Ollama model and storage volumes are ready.

Keep one backend instance and one worker for this version. Repository and inference locks are process-local, and ChromaDB is a local persistent store. Do not scale the backend horizontally or attach multiple writers to the same ChromaDB directory.

### Render or another managed hosting platform

Platforms such as Render can build the Dockerfiles and provide public web URLs. A split deployment uses a backend web service, a frontend web service, and a managed PostgreSQL database:

> The topology below assumes private backend networking. Keep the backend behind the frontend proxy or an authenticated gateway so direct public access cannot bypass gateway policy. Preserve SSE proxy behavior and review public endpoints before release.

- Backend service: Docker root directory `backend`; expose the platform-provided `PORT`; set the production backend and database variables. The entrypoint runs migrations before serving.
- Frontend service: Docker root directory `frontend`; set `NGINX_PORT` to the platform's assigned port (Render's default is `10000`) and `BACKEND_URL` to the backend's HTTPS URL. Set `CORS_ORIGINS` on the backend to the frontend's exact origin.
- Database: use a managed PostgreSQL instance with backups and private connectivity. Set both `DATABASE_URL` (`postgresql+asyncpg`) and `DATABASE_URL_SYNC` (`postgresql+psycopg2`) to its private endpoint when not using Compose's PostgreSQL service.
- ChromaDB: the current app needs a durable writable disk at `CHROMA_PERSIST_DIR`. If the platform's free service has no persistent disk, repository embeddings can disappear after restarts or deploys. Use a paid persistent disk on the single backend service or host the app on a VM with durable storage.
- Ollama: point the backend at an Ollama service on a private network or VPN. A free static frontend service only serves browser files; it does not provide a long-running model server, model storage, or adequate inference compute.

Render's current [free-plan documentation](https://render.com/docs/free) says free web services do not have persistent disks and free Render Postgres databases expire after 30 days. It also describes free services as intended for testing and hobby use rather than production. Check the provider's current resource, persistence, sleep, bandwidth, and database limits before choosing a plan. The [Render Docker guide](https://render.com/docs/docker) and [web service guide](https://render.com/docs/web-services) cover Docker builds, ports, environment variables, and health checks.

Compose is suitable for a VM or a platform that supports Docker Compose as a unit. Many app platforms deploy each service separately, so deploy the frontend, backend, database, and model host as separate services and set their private URLs explicitly.

## Service deployment notes

### Backend

- The backend image uses Python 3.11, CPU-only PyTorch, and a non-root runtime user. The build installs Git because repository operations use the Git CLI.
- The container runs one Uvicorn worker and applies migrations at startup. Check `docker compose logs -f backend` after an upgrade; a failed migration prevents the API from starting.
- For a hosted platform, the container and built-in Docker `HEALTHCHECK` honor `PORT` when present (falling back to `BACKEND_PORT` or `8000` over `127.0.0.1`). Configure the provider's health check as `/api/v1/health/ping`.
- The initial image is large because CPU PyTorch, ChromaDB, and Tree-sitter packages are included. Expect a larger image, slower first build, and more memory demand than a small CRUD API.

### Frontend and Nginx

- The frontend Dockerfile builds the React/Vite files and serves them with Nginx. `BACKEND_URL` selects the backend proxy target and `NGINX_PORT` selects the listening port.
- The Nginx proxy suppresses `Server` version tokens (`server_tokens off`), applies `X-Frame-Options`, `X-Content-Type-Options`, and `Referrer-Policy` headers on both document and `/assets/` responses, forwards `/api/` traffic, and disables response buffering (`proxy_buffering off`, `X-Accel-Buffering no`) so chat and agent server-sent events arrive as they are generated.
- For a public deployment, terminate HTTPS at a managed platform or at host Nginx/Caddy. Keep the app container's published frontend port bound to loopback when using a host reverse proxy.

### PostgreSQL

- PostgreSQL 16 is isolated to the `data` Docker network. Its optional host port is bound to `127.0.0.1` for local tooling only.
- `database/init.sql` creates extensions on the first database initialization. Alembic migrations create and update the application schema.
- Use a managed PostgreSQL service with private networking and automated backups for a hosted multi-service platform. Preserve a valid restore process; a volume snapshot alone is not a tested backup.

### Persistent storage

Compose creates named volumes `repomind_postgres_data`, `repomind_chroma_data`, `repomind_embedding_cache`, and `repomind_ollama_data`. Docker volumes survive container rebuilds and ordinary `docker compose down`, but they are not a backup and live on the Docker host. Back up PostgreSQL with `pg_dump` and take a consistent ChromaDB file backup while the backend is stopped. Store backup copies outside the same VM and test a restore before relying on them.

The embedding cache and Ollama model volume can be re-created by downloading models again, but keeping them avoids repeated downloads. PostgreSQL and ChromaDB contain application data and must be backed up. In production, use encrypted disks and restrict backup access.

### Ollama model hosting

Inference is configured with `OLLAMA_BASE_URL` and `OLLAMA_MODEL`, so it can run in these locations:

1. On the same computer for local development.
2. As the optional private `ollama` Compose service.
3. On a self-hosted server reachable over a private network or VPN.
4. On a cloud VM or dedicated inference service provisioned with enough CPU/RAM or a GPU for the chosen model and expected concurrency.

The Compose example uses `ollama/ollama:latest` for convenience. Before a production rollout, set `OLLAMA_IMAGE` to a tested version tag or digest so an upstream image update cannot unexpectedly change the running inference service.

An Ollama install on the user's laptop is useful for local use. A cloud backend cannot automatically reach that laptop, and opening port 11434 to solve that would expose an unauthenticated API. Use a private VPN/network path instead. RepoMind currently does not add an authorization header to Ollama requests, so do not point it at a public Ollama endpoint protected only by an HTTP auth proxy. For internet-facing inference, use an authenticated gateway or an inference provider with supported credentials, and add/test the corresponding client authentication before connecting it.

Free frontend hosting provides static-file delivery, not a dependable Ollama process. Model hosting needs a continuously available server, model disk space, and substantial CPU/RAM or a GPU. A free web instance may restart, lack durable disk, run slowly, or hit memory/build/time limits. Keep the inference host as a separate service so its hardware can be chosen independently from the frontend.

### Environment variables and secrets

Use [`.env.example`](../.env.example) for local values and [`deploy/.env.production.example`](../deploy/.env.production.example) as a production checklist. In a hosting dashboard, add variables in its secret/environment settings instead of committing a real `.env` file. Use distinct keys and database credentials for every environment.

Required production values include:

- `ENVIRONMENT=production` and `DEBUG=false`.
- `SECRET_KEY`: random, at least 32 characters, no placeholder value.
- `GITHUB_TOKEN_ENCRYPTION_KEY`: a valid Fernet key; keep it backed up because changing it makes previously encrypted GitHub tokens unreadable.
- `POSTGRES_PASSWORD`, or managed database URLs. Use letters/digits or URL-encode reserved characters in connection URLs.
- `DATABASE_URL` for asyncpg and `DATABASE_URL_SYNC` for Alembic/psycopg2.
- `FRONTEND_URL`, `CORS_ORIGINS`, `OLLAMA_BASE_URL`, and `OLLAMA_MODEL` for the deployed topology.
- `EXPOSE_API_DOCS=false`, `EXPOSE_DETAILED_HEALTH=false`, and `RATE_LIMIT_ENABLED=true` (configure `RATE_LIMIT_TRUST_PROXY_HEADERS=true` and `RATE_LIMIT_TRUSTED_PROXIES` strictly to the Nginx/reverse-proxy hops in front of FastAPI).
- `CHROMA_PERSIST_DIR`, `EMBEDDING_CACHE_DIR`, and `HF_HOME` set to writable durable paths when not using Compose defaults.

Do not put secrets in Vite variables or Docker build arguments: browser variables become public in the built JavaScript. Keep model credentials and database URLs on backend services only.

### Domain and HTTPS

Create an `A` record for the server IPv4 address and an `AAAA` record only when IPv6 is configured correctly. Allow ports 80 and 443 to the reverse proxy. Point the domain at the public frontend/reverse proxy; keep PostgreSQL, FastAPI, and Ollama on private interfaces. Obtain a certificate through the hosting provider, Caddy, or Let's Encrypt, enable automatic renewal, and redirect HTTP to HTTPS. Set `FRONTEND_URL` and browser origin values to the final `https://` domain.

### Production logging

Set `ENVIRONMENT=production` and `LOG_LEVEL=INFO`. RepoMind emits structured JSON logs in production to stdout. Nginx and PostgreSQL also write container logs to stdout/stderr. View them with `docker compose logs -f backend frontend postgres`; configure rotation/retention or ship logs to a centralized provider on a long-running server. Do not write unbounded logs to the container filesystem or log secrets, full GitHub tokens, or private repository contents.

## Before sharing a public resume link

Before unrestricted public use, verify rate limits, private inference networking, HTTPS, persistent PostgreSQL and Chroma storage, backups and monitoring. Use a private invite-only gateway for a controlled demo.
