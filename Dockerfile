# One image for both programs, the gateway and the keeper; compose.yaml says which one runs.
FROM node:24-trixie-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web ./
RUN npm run build

FROM python:3.14-slim-trixie AS build
RUN pip install --no-cache-dir --disable-pip-version-check --root-user-action=ignore uv==0.13.1
ENV UV_PROJECT_ENVIRONMENT=/opt/app UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /build
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.14-slim-trixie
COPY --from=build /opt/app /opt/app
WORKDIR /app
COPY alembic.ini ./
COPY migrations ./migrations
COPY --from=web /web/dist ./web/dist
ENV PATH=/opt/app/bin:/usr/local/bin:/usr/bin:/bin PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER nobody
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn --factory gateway.serve:app --host 0.0.0.0 --port 8000 --no-server-header --timeout-graceful-shutdown 10"]
