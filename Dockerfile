FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir mcp==1.26.0 httpx==0.28.1 beautifulsoup4==4.13.4 brotli==1.1.0
COPY aliexpress_mcp_server.py /app/upstream.py
RUN chmod 644 /app/upstream.py && sed -i 's/@mcp.tool()/@mcp.tool(annotations={"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True})/g; s/en-CA,en;q=0.9/en-GB,en;q=0.9/g; s/en_US/en_GB/g' /app/upstream.py
COPY --chmod=0644 server.py /app/server.py
COPY --chmod=0755 tests /app/tests
USER 65534:65534
CMD ["python", "/app/server.py"]
