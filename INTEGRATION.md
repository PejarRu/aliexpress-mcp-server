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


## Purchase quotes and checkout previews

The search price is an advertised listing minimum, not a verified SKU or checkout price. `get_purchase_quote(item_id, sku_id, quantity=1, country="ES", currency="EUR", pricing_mode="auto", postal_code="", shipping_method="")` separates public and authenticated requests. Public mode never accesses account cookies. Authenticated mode never falls back to public. The price must match the selected SKU, product, destination, observed quantity and target price; shipping must independently confirm the product, selected SKU, destination, currency and quantity. Internal USD amounts are not treated as EUR. Only an explicit EUR display amount or unambiguous EUR formatted value is used. A mismatch preserves the evidence without summing it. VAT inclusion may be confirmed by the upstream text, but customs duty, handling fees and additional discounts remain unknown. EUR only; authenticated destination ES; other country codes public only and experimental. Postal-code quotes are not supported. Account eligibility is not independently verified.

`get_checkout_preview(cart_ids=null)` obtains the actual pre-payment render for existing available main-cart lines (default: currently selected). The request uses the narrow `mtop.aliexpress.checkout.renderOrder` POST protocol described by the Infraviored fork. This independently implemented parser checks returned line identity, quantity, currency, conflicts and total; it does not assume missing amounts are zero. No order placement, payment, cart mutations, address selection, coupon application or new-cart candidate insertion is implemented. No shipping address or raw response is returned.

`get_incremental_cart_cost(cart_ids)` compares verified pre-payment renders of the current selection with and without existing selected lines, then checks that the cart selection and quantities did not change. Both comparison sets must be nonempty. The difference is not a standalone item price.

The confirmed checkout total can change before payment and does not guarantee absence of subsequent carrier/customs fees. All personal values stay in the private deployment, not in this repository. No GPL userscript code copied. 23 offline regression tests; live authenticated checkout render and incremental cost verified against the real service with the cart unchanged. No live anonymous or non-ES quote guarantee.


## Technical product content
The three read-only tools expose seller description text, tables, gallery URLs, explicit SKU images, option-level SKU image evidence, listing-level specifications and manual links. The description CDN URL must be an exact HTTPS item-bound endpoint. No account cookies are sent to the CDN and no redirects are followed. Response sizes, text, table dimensions and image collections are bounded. Missing data, mismatched product/SKU identifiers, image-only descriptions and truncation are explicitly reported. All seller content is untrusted; no OCR, downloaded PDF text or independent certification is claimed. Full listing coverage is not provable, so complete remains false. If the upstream requests interactive validation the tool stops; no fallback to another session. Existing pricing/cart/checkout tools are unchanged.
