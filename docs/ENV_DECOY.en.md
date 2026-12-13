# Fake `.env` keys

Bottom line: plant fake keys in your `.env`. If someone steals the file and calls your API with a fake key, they get no real record, only synthetic ones, and an alert is logged.

## Create

```
python -m mud.honeytoken env --output .env.decoy --prefix acme_
```

- Set `MUD_HMAC_KEY` first.
- It writes three lines: `API_KEY`, `AUTH_TOKEN`, `DB_PASSWORD`. Values are random; `--prefix` sets the start of your own key shape (default `key_`).
- There is no marker line by default. Use `--header "text"` if you want one.
- It stops instead of overwriting an existing file.
- Prefixes that look like real service keys (AWS, GitHub, Stripe, ...) are rejected.
- Put the file next to your real config (or where old backups and stale configs live). Do not mix it with real keys.

## Attach to your API

- Internal vault service: `python -m mud.vault_service --vault-dir ... --store ... --env-decoy-db data/honeytoken.sqlite3`
- Organization API: `org_api.create_router(store, envdecoy.EnvDecoy(HoneytokenStore(), Gate(folder)))`

A real key is handled as usual. An unknown key that is a registered fake key is logged as a honeytoken detection and routed to a decoy session. Any other key gets the usual 401.

## Decoy session behavior

- No real record is ever mixed in. Only synthetic records are returned, in the same format as real responses.
- The same key gets the same fake records for the same request.
- Over the per-minute limit, requests get 429.
- In the organization API, a fake key gets empty lists for listings and synthetic decoys for issuing.

## Limits

- If the fake key file and your server are stolen together, the attacker can compare the server's honeytoken list and tell fake keys apart.
- If a fake key is used elsewhere first you get the alert, but an attacker who only uses real keys is not stopped.
- Alerts merge repeats within 60 seconds into one.
- The organization API's fake response has the synthetic decoy shape, which differs from the vault service's fake rows.
