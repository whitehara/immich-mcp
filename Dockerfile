FROM python:3.12-slim

WORKDIR /app

RUN pip install uv

COPY pyproject.toml LICENSE ./
COPY src/ src/

RUN uv pip install --system -e .

ENV IMMICH_BASE_URL=""
ENV IMMICH_API_KEY=""
# HTTP transports verify the Cloudflare Access JWT unless this is explicitly set to "disabled".
ENV MCP_AUTH_MODE=cloudflare-access

EXPOSE 8000

ENTRYPOINT ["immich-mcp"]
CMD ["--transport", "streamable-http", "--host", "0.0.0.0", "--port", "8000"]
