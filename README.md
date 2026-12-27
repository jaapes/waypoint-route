# waypoint-route

A small, standalone Python CLI and importable library that sends **one** signed
`navigation_waypoints_request` to a vehicle through the Fleet API, using the
[`tesla-fleet-api`](https://pypi.org/project/tesla-fleet-api/) Python library.

You give it an ordered list of stops (Google Maps place IDs); the **last stop is
the final destination**. It is a one-shot command for a person or a calling
program: no polling loop, no scheduling, no autonomous vehicle control.

## Install

Requires Python 3.13+.

```sh
python -m pip install .            # or: pip install -e ".[test]" for development
waypoint-route --help
```

The only runtime dependency is `tesla-fleet-api>=2.0.0,<3` (which brings in
`aiohttp` and `cryptography`).

## Usage

```sh
# Dry run: validates everything (token present, key file loads, VIN, stops)
# and prints what would be sent. No network access at all.
waypoint-route --dry-run --token-file ./access.token --key-file ./private-key.pem \
    --vin-file ./vin.txt FAKE_PLACE_A refId:FAKE_PLACE_B FAKE_PLACE_C

# Real send (token from stdin)
some-token-helper | waypoint-route send --token-stdin --key-file ./private-key.pem \
    --vin-file ./vin.txt --stop FAKE_PLACE_A --stop FAKE_PLACE_B

# Stops one per line on stdin (then the token must come from a file or fd)
printf 'FAKE_PLACE_A\nFAKE_PLACE_B\n' | waypoint-route --stops-stdin \
    --token-fd 3 3<./access.token --key-file ./private-key.pem --vin-file ./vin.txt
```

`send` is the default subcommand, so `waypoint-route [options] STOP...` works.

### Stops

* Each stop is a Google Maps place ID, optionally prefixed with `refId:`.
  Allowed characters: letters, digits, `_` and `-`; length bounds come from
  `place_id_min_len` / `place_id_max_len`.
* Stops are sent in the order given, encoded as `refId:<id>,refId:<id>,...`.
* Give stops in **one** way: positional arguments, repeated `--stop`, or
  `--stops-stdin` (one per line; blank lines and `#` comments ignored).
* At most `max_stops` stops.

#### Optional: free-text stops (`addr:`)

A stop like `addr:1 Example Street, Example Town` is resolved to a place ID with
the Google Places API (New) Text Search (`places:searchText`, field mask
`places.id`) **before** sending. This needs a Places API key supplied via
`--places-key-stdin`, `--places-key-fd N` or `--places-key-file PATH` (0600) -
never on argv. Without a key, `addr:` stops are rejected (exit 2). In
`--dry-run` Google is **not** contacted; the output reports which stops would
need resolution. Address text is not echoed in output.

Any Places API failure exits 9 (address resolution). Redirects are not
followed, so the Places key is never sent to another host; a 3xx response is
an error. HTTP 429 from the Places API (Places rate or quota limit) fails
immediately with exit 9, without retry - exit 5 is reserved for the
vehicle/Fleet API rate limit.

### Token, VIN and key input

The tool never logs in, never refreshes tokens, and never stores the token.
The access token is passed to `TeslaFleetApi` as a bare string and used as-is.

| Input | Accepted from |
| --- | --- |
| Access token (required, exactly one source) | `--token-stdin`, `--token-fd N`, `--token-file PATH` |
| VIN (required, exactly one source) | `--vin VIN`, `--vin-stdin`, `--vin-fd N`, `--vin-file PATH` |
| Places API key (optional) | `--places-key-stdin`, `--places-key-fd N`, `--places-key-file PATH` |
| Signing key (required) | `--key-file PATH` |

* There is **no** `--token VALUE` option. Passing `--token`, `--token=...`,
  `--access-token`, `--places-key`, `--api-key` or `--key` is rejected (exit 2)
  without echoing the value. Option abbreviations are disabled.
* Secret files (`--*-file`) must be regular files with mode `0600` or stricter
  (no group/other bits); otherwise they are rejected.
* Only one input can read stdin.
* The VIN is validated (17 characters, A-Z/0-9 without I, O, Q) and is never
  printed; output shows `[REDACTED-VIN]`. Use `--vin-file`/`--vin-fd`/`--vin-stdin`
  to keep it off the process list.
* The private key must already exist and be an unencrypted PEM **EC P-256**
  private key. The tool never creates or writes a key (it does not use
  `TeslaFleetApi.get_private_key`, which creates a key when the file is
  missing). By default the key file must also be mode 0600 or stricter
  (`key_file_require_private_mode`).
* The token, Places key and VIN are redacted from every message the tool
  prints, including library warnings. Key contents are never printed.

## Exit codes

| Code | Meaning |
| --- | --- |
| 0 | success (or dry-run ok) |
| 1 | unexpected error |
| 2 | usage / input validation error |
| 3 | authentication/authorization error (401/403, key not accepted by vehicle) |
| 4 | quota / payment required (402) - never retried |
| 5 | Fleet API rate limited (429) - never retried |
| 6 | vehicle rejected command (`result: false`, or a signed-command fault) |
| 7 | vehicle unavailable (offline/asleep/timeout/5xx after retries) |
| 8 | configuration or key file error |
| 9 | address resolution error |

## Retries and timeouts

* HTTP **402** and **429** stop immediately with exit 4 / 5. No retry.
* Transient errors - network errors, timeouts, HTTP 5xx, HTTP 408 (vehicle
  offline/asleep), vehicle "busy" faults - are retried at most `retries` times
  (so at most `1 + retries` attempts), waiting `retry_backoff_s` between
  attempts. After that: exit 7.
* `request_timeout_s` bounds each attempt (including the signing handshake).
* A response with `result: false` is a failure (exit 6), not retried.

## Configuration

Every limit is a setting with a default, stored in a JSON file. The config path
is `--config PATH`, else `$WAYPOINT_ROUTE_CONFIG`, else
`$XDG_CONFIG_HOME/waypoint-route/config.json` (`~/.config/...` if unset).

```sh
waypoint-route config show
waypoint-route config set retries 2 --by ops-team
waypoint-route config log
```

`config set` validates the value, writes the config atomically, and appends a
JSON line to `config-changes.jsonl` next to the config file with `timestamp`
(UTC), `key`, `old`, `new` and `by`.

On `send`, each setting can be overridden for one run: `--region`,
`--max-stops`, `--timeout`, `--retries`, `--retry-backoff`,
`--place-id-min-len`, `--place-id-max-len`, `--places-timeout`,
`--address-max-len`.

| Setting | Default | Why |
| --- | --- | --- |
| `region` | `na` | Fleet API region (`na`, `eu`, `cn`); selects the server from `tesla_fleet_api.const.SERVERS`. |
| `max_stops` | 10 | Keeps routes short and within practical navigation UI limits. |
| `request_timeout_s` | 30 | A signed command plus session handshake can take several seconds. |
| `retries` | 1 | Bounded; avoids hammering the API or a sleeping vehicle. |
| `retry_backoff_s` | 2 | Gives a transient fault a moment to clear. |
| `place_id_min_len` | 4 | Rejects obviously truncated IDs. |
| `place_id_max_len` | 512 | Generous upper bound for place IDs. |
| `places_timeout_s` | 10 | Text Search normally answers in well under a second. |
| `address_max_len` | 256 | Enough for a full postal address. |
| `secret_max_bytes` | 16384 | Upper bound when reading a token/key/VIN input. |
| `key_file_require_private_mode` | true | Refuse a private key readable by group/other. |

## Library use

```python
import asyncio
from waypoint_route import Settings, load_private_key, parse_stops, send_route, validate_vin

settings = Settings(region="eu")
result = asyncio.run(send_route(
    token=token_string,                       # bare string, never refreshed
    private_key=load_private_key("private-key.pem"),
    vin=validate_vin(vin_string),
    stops=parse_stops(["FAKE_PLACE_A", "FAKE_PLACE_B"], settings),
    settings=settings,
))
```

Errors are raised as `waypoint_route.WaypointRouteError` with an `exit_code`.

## Notes on the upstream library

* `TeslaFleetApi(session, access_token=<str>, region=...)` uses a string token
  as-is; it has no refresh logic. `TeslaFleetOAuth` (which refreshes) is not
  used, nor are `partner_login` or `find_server`.
* `api.private_key` must be set before `api.vehicles.createSigned(vin)`.
* `tesla_fleet_api.exceptions.TeslaFleetError` derives from `BaseException`,
  not `Exception`; this tool catches it explicitly.
* **Internal re-sends:** the library itself re-signs and re-sends a signed
  command a bounded number of times (up to 3) when the vehicle answers with a
  WAIT status or an epoch/token-counter fault, and retries the session
  handshake a few times. This happens inside a single attempt of this tool, in
  addition to the `retries` setting above.

## Development

```sh
python -m pip install -e ".[test]"
python -m pytest -q
```

Tests are offline: the Fleet API and Places API are mocked and sockets are
blocked in the dry-run tests. All fixtures are fake (`FAKE_PLACE_A`,
`TESTV1NFAKE000001`, throwaway keys generated per test).

## License

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
Copyright waypoint-route contributors.
