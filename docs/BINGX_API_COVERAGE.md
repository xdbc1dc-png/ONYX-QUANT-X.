# BingX API Coverage

Official route verification is based on BingX-maintained OpenAPI/authentication
reference repositories. A machine-readable OpenAPI file was not present in
those official repositories at implementation time.

| Operation | Method | Endpoint | Auth | Required permission | Parameters | Implementing function | Integration status |
|---|---|---|---|---|---|---|---|
| Server time | GET | `/openApi/swap/v2/server/time` | No | Public | none | `BingXClient.sync_time` | Implemented/tested |
| Contracts | GET | `/openApi/swap/v2/quote/contracts` | No | Public | symbol | `BingXClient.contracts` | Implemented/tested |
| Ticker | GET | `/openApi/swap/v2/quote/ticker` | No | Public | symbol | `BingXClient.ticker` | Implemented/tested |
| Depth | GET | `/openApi/swap/v2/quote/depth` | No | Public | symbol, limit | `BingXClient.depth` | Implemented/tested |
| Trades | GET | `/openApi/swap/v2/quote/trades` | No | Public | symbol, limit | `BingXClient.trades` | Implemented/tested |
| Klines V3 | GET | `/openApi/swap/v3/quote/klines` | No | Public | symbol, interval, pagination | `BingXClient.klines` | Implemented/tested |
| Premium index | GET | `/openApi/swap/v2/quote/premiumIndex` | No | Public | symbol | `BingXClient.premium_index` | Implemented/tested |
| Funding rate | GET | `/openApi/swap/v2/quote/fundingRate` | No | Public | symbol, optional range | `BingXClient.funding_rate` | Implemented/tested |
| Open interest | GET | `/openApi/swap/v2/quote/openInterest` | No | Public | symbol | `BingXClient.open_interest` | Implemented/tested |
| USDT-M balance V3 | GET | `/openApi/swap/v3/user/balance` | Signed | Futures read | currency | `BingXClient.account_balance` | Implemented/tested |
| Positions | GET | `/openApi/swap/v2/user/positions` | Signed | Futures read | symbol, currency | `BingXClient.positions` | Implemented/tested |
| Commission | GET | `/openApi/swap/v2/user/commissionRate` | Signed | Futures read | symbol | `BingXClient.commission_rate` | Implemented/tested |
| Income | GET | `/openApi/swap/v2/user/income` | Signed | Futures read | incomeType, symbol, time/pagination | `BingXClient.income` | Implemented/tested |
| Query/set leverage | GET/POST | `/openApi/swap/v2/trade/leverage` | Signed | Futures trade/read | symbol, side, leverage | `BingXClient.leverage/set_leverage_verified` | Implemented/tested |
| Query/set margin type | GET/POST | `/openApi/swap/v2/trade/marginType` | Signed | Futures trade/read | symbol, marginType | `BingXClient.margin_type/set_margin_type_verified` | Implemented/tested |
| Query/set position mode | GET/POST | `/openApi/swap/v1/positionSide/dual` | Signed | Futures trade/read | dualSidePosition | `BingXClient.position_mode/set_position_mode` | Implemented/tested |
| Maintenance margin | GET | `/openApi/swap/v1/maintMarginRatio` | Signed | Futures read | symbol | `BingXClient.maintenance_margin_ratio` | Implemented/tested |
| Test order | POST | `/openApi/swap/v2/trade/order/test` | Signed | Futures trade | full order parameters | `BingXClient.order_test` | Implemented/tested |
| Place order | POST | `/openApi/swap/v2/trade/order` | Signed | Professional Futures Trading | symbol, side, positionSide, type, quantity/price and optional protection | `BingXClient.place_order` | Implemented/tested |
| Individual/pending order | GET | `/openApi/swap/v2/trade/order` and `/openOrder` | Signed | Futures read | symbol, orderId/clientOrderId | `BingXClient.order/open_order` | Implemented/tested |
| Open orders | GET | `/openApi/swap/v2/trade/openOrders` | Signed | Futures read | symbol, currency, type | `BingXClient.open_orders` | Implemented/tested |
| All orders | GET | `/openApi/swap/v2/trade/allOrders` | Signed | Futures read | symbol and pagination | `BingXClient.all_orders` | Implemented/tested |
| Fill history | GET | `/openApi/swap/v2/trade/fillHistory` | Signed | Futures read | symbol and pagination | `BingXClient.fill_history` | Implemented/tested |
| All fill orders | GET | `/openApi/swap/v2/trade/allFillOrders` | Signed | Futures read | symbol and pagination | `BingXClient.all_fill_orders` | Implemented/tested |
| Position history | GET | `/openApi/swap/v1/trade/positionHistory` or V2 | Signed | Futures read | symbol and pagination | `BingXClient.position_history*` | Implemented/tested |
| Cancel order | DELETE | `/openApi/swap/v2/trade/order` | Signed | Professional Futures Trading | symbol, orderId/clientOrderId | `BingXClient.cancel_order` | Implemented/tested |
| Cancel batch | DELETE | `/openApi/swap/v2/trade/batchOrders` | Signed | Professional Futures Trading | symbol, ID lists | `BingXClient.cancel_orders` | Implemented/tested |
| Cancel all | DELETE | `/openApi/swap/v2/trade/allOpenOrders` | Signed | Professional Futures Trading | symbol, type | `BingXClient.cancel_all_orders` | Implemented/tested |
| Cancel-all timer | POST | `/openApi/swap/v2/trade/cancelAllAfter` | Signed | Professional Futures Trading | action, timeout | `BingXClient.cancel_all_after` | Implemented/tested |
| Amend | POST | `/openApi/swap/v1/trade/amend` | Signed | Professional Futures Trading | symbol, quantity, order ID | `BingXClient.amend_order` | Implemented/tested |
| Cancel/replace | POST | `/openApi/swap/v1/trade/cancelReplace` | Signed | Professional Futures Trading | symbol and replacement parameters | `BingXClient.cancel_replace` | Implemented/tested |
| Close position | POST | `/openApi/swap/v1/trade/closePosition` | Signed | Professional Futures Trading | positionId | `BingXClient.close_position` | Implemented/tested |
| Close all positions | POST | `/openApi/swap/v2/trade/closeAllPositions` | Signed | Professional Futures Trading | symbol | `BingXClient.close_all_positions` | Implemented/tested |
| Adjust isolated margin | POST | `/openApi/swap/v2/trade/positionMargin` | Signed | Professional Futures Trading | symbol, amount, type | `BingXClient.adjust_isolated_margin` | Implemented/tested |
| Create/keep/delete listen key | POST/PUT/DELETE | `/openApi/user/auth/userDataStream` | API key/signed variants | Account stream | listenKey | `BingXClient.create/keep/delete_listen_key` | Implemented/tested |

## Authentication

Signed parameters use timestamp milliseconds, recvWindow at most 5000 ms,
ASCII key/value sorting on raw parameter values, HMAC-SHA256, and
`X-BX-APIKEY`. The transmitted query is URL-encoded exactly from the same
parameters used for signing. Mutations are never replayed by this client.

## WebSockets

- Production market/private host: `wss://open-api-swap.bingx.com/swap-market`
- Private listen keys are renewed; reconnect creates or renews the stream and
  REST reconciliation remains authoritative.
- Market and private event handling are implemented in
  `onyx_quantx/bingx_stream.py` and persistent WebSocket deduplication is
  implemented in `ExchangeStateStore`.

Integration verification status means implementation plus local automated
tests. Production authentication, live fills and live protection require
server-side credentials and can only be claimed after real exchange responses.
