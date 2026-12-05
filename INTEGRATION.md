# Read-only Spain integration

This fork preserves the original project's history and adds a Dockerized Streamable HTTP MCP wrapper, tested with Amazon-independent AliExpress Spain/EUR use. Upstream: [justinritchie/aliexpress-mcp-server](https://github.com/justinritchie/aliexpress-mcp-server).

## Improvements
- Structured search results from embedded JSON, HTML fallback, locale-safe currency parsing.
- SKU-level prices, availability, promotional limitations and verified shipping.
- Automatic main-cart pagination with explicit completeness, deduplication by cart-line ID, unavailable items, actual returned currencies, separate-cart indicators.
- Anonymous catalog fallback with isolated in-memory MTOP tokens; interactive validation is surfaced as a limitation, not bypassed.
- Strict outbound allowlist: GET for known read endpoints, POST solely for validated cart pagination. No checkout, purchasing or edits.

Design references: upstream [PR #1](https://github.com/justinritchie/aliexpress-mcp-server/pull/1), [PR #5](https://github.com/justinritchie/aliexpress-mcp-server/pull/5), and the [Infraviored fork](https://github.com/Infraviored/aliexpress-mcp-server) for cart pagination protocol research. No new license is asserted for upstream code.

## Run
Set a private random MCP_API_TOKEN (at least 32 characters) in your local environment or secret manager. Run `docker compose up -d --build`. The MCP listens on localhost port 8080 at `/mcp`; use an authenticated reverse proxy or private tunnel for remote access. The health endpoint is `/healthz`.

The optional credentials file is generated locally by MCP Auth Bridge and must be placed in the private named volume, readable by UID 65534. Never commit or share the session file or the MCP token. The included compose is a generic example, not a production tunnel configuration.

## Tests
```sh
docker build -t aliexpress-mcp-test .
docker run --rm --network none --entrypoint python aliexpress-mcp-test -m unittest discover -s tests -v
```

Ten integration unit tests cover EUR parsing, search JSON, pagination, missing pages, unavailable lines, count changes, request guard, anonymous bootstrap and validation handling. Live checks previously verified main-cart completeness, SKU details, shipping and search in Spain. Separate promotional carts are reported but not traversed. Anonymous live MTOP may be blocked by interactive validation. Search is bounded to the retrieved page.
