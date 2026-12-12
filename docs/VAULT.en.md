# A vault that opens one record at a time

The application server keeps a sealed store that mixes real rows with synthetic decoy rows. A separate vault holds the keys and opens one record at a time in response to application requests. The vault counts lookups and logs alerts. Exporting the full CSV requires a set number of shares held by different people. This prototype applies ideas from honeycheckers and honey encryption to a tokenization vault.

```mermaid
flowchart LR
    A[Application server] -->|Authenticated single-record request| V[Separate vault]
    V -->|Read| B[Sealed store on the data server]
    V -->|Alerts and audit log| C[Honeychecker and operational monitoring]
    P[People who hold shares] -->|Quorum approval| V
    A -->|Check bait that reaches your own service| C
```

| Location | What it holds |
| --- | --- |
| Data server | Public column and distribution table information, fixed-length rows of integers, and lookup values for each copy. Only the vault can compute the lookup values because it holds the key. |
| Vault | Keys for opening rows, looking them up, and computing the positions of real rows, plus export approval check values, SQLite state, and audit logs. The vault derives a different key for each row. |
| Honeychecker and operational monitoring | Keyed hashes of bait, anonymous labels, and alert times. In this prototype the vault provides the check function and ledger so that monitoring can receive the results. |
| People | Export shares made with Shamir's scheme. Each person stores one share separately. |

The sealed store leaves out the positions of real rows and key check values. The vault uses a fresh salt and a marking key to recompute the real positions for each copy. It keeps a separate digest of that copy to check for changes later. Anyone who can read the store can see its row count, column names, and whether a lookup value repeats within a copy.

## Lightweight setup

On Python 3.12, choose the installation that fits your use. Run these commands from the project directory.

| What you need | Install command |
| --- | --- |
| Call the vault lookup, honeychecker, and gate from Python | `python -m pip install --no-deps .` |
| Also run the internal HTTP endpoint | `python -m pip install --no-deps .` followed by `python -m pip install -r requirements-guard.txt` |
| Create or rotate sealed stores, run the dashboard, or run the full test suite | `python -m pip install .` |
| All features with MCP integration | `python -m pip install ".[mcp]"` |

The `guard` extra includes FastAPI and Uvicorn for the endpoint. Installing `.[guard]` also installs the base dependencies. For a lightweight deployment, use the second row above. Pure Python lookups require no additional runtime packages. Use the full environment for sealing, rotation, `quickstart`, and the existing analysis tests.

The vault keeps the public distribution table used for new seals in its own directory. It checks the table's digest when it opens the sealed store. It opens older sealed stores with the package's public table or the specified domain profile. For phone and account lookups, the vault gets the row position directly from the in-memory index it builds when it opens the store.

| Rows in sealed store | Memory after import | Memory after opening | Module import | Open sealed store | One lookup | Original CSV → sealed store | Vault directory |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 10,000 | 23.75 MiB | 29.29 MiB | 97.08 ms | 35.58 ms | 9.09 ms | 493,021 → 2,080,314 bytes (4.22×) | 3,257,489 bytes |
| 100,000 | 23.84 MiB | 72.75 MiB | 97.46 ms | 345.61 ms | 9.22 ms | 4,930,650 → 20,800,315 bytes (4.22×) | 31,405,215 bytes |

We measured on Windows with Python 3.12. We mixed nine-column synthetic originals with the same number of decoys. For each sealed store, we started three fresh processes and ran 40 phone lookups per process. The table reports medians. Memory just before importing the module was about 15.5 MiB in both runs. Lookup times include writes to SQLite and the audit log. They exclude the minimum response delay and HTTP overhead. The directory size is the total size of its files after the measurement.

## How to use it

Run these commands from the repository root. They assume an existing `data/` directory with test data you own at `data/input.csv`. Put the share directory outside the vault directory. After initialization, give each person their share separately and keep the share directory away from the operational vault. Enter a phone number when the lookup prompts you.

```powershell
python -m mud.vault --vault data/vault init --share-dir data/vault-parts --shares 3 --need 2
python -m mud.vault --vault data/vault seal --in data/input.csv --out data/records.vault --fake-ratio 2 --copy-label primary --show-words
Read-Host '전화번호' | python -m mud.vault --vault data/vault lookup --bundle data/records.vault --column phone --caller operator
python -m mud.vault --vault data/vault open-row --bundle data/records.vault --caller operator 0
python -m mud.vault --vault data/vault verify-log
python -m mud.vault --vault data/vault export-all --bundle data/records.vault --out data/approved.csv --shares data/vault-parts/share-001.bin data/vault-parts/share-003.bin
python -m mud.vault selftest
```

Row numbers for `open-row` start at 0. The vault returns `null` for both a missing value and the first decoy lookup. Use standard input as shown to keep lookup values out of shell history. Use fresh filenames for sealed stores and exported CSVs. On Windows, the vault creates key and share files with owner-only access. On other operating systems, it gives the owner read and write access.

The default personal data profile supports `name`, `surname`, `given_name`, `birth_date`, `age`, `gender`, `rrn_masked`, `phone`, `account`, `sido`, `sigungu`, `job_group`, `household_size`, `order_count`, and `last_order_category`. District requires province or metropolitan city. Last order category requires number of orders. Masked resident registration number requires date of birth and gender. If the input includes `email`, `password`, or `person_id`, remove them with `--drop-columns email password person_id`. The vault builds lookup values only for `phone` and `account` in personal data. Values match if they are equal after removing spaces and hyphens. When several rows share the same identifier, the vault returns the first one in the sealed store.

Use `seal --profile <profile file>` to seal domain data. The vault can hold the categories, normal, log-normal, and uniform distributions, and category-dependent numeric columns that the combination key supports. If you used an external domain profile for an older sealed store, pass it with `--profile` when opening it. The vault opens domain data by row number only. Remove columns that the combination key does not support, such as arbitrary identifiers, timestamps, and numeric columns with linear relationships or trends.

With `export-all --honey-on-fail`, the vault generates a synthetic list with the same columns and row count even if shares are missing or wrong. If you use this option, keep the check words given at sealing time in a separate location. Verify that they match the words for the exported list before using it. The check words are a short digest for people to compare. By default, the vault stops the export if there are too few shares or they do not match.

### Start with one command

```powershell
python -m mud.vault quickstart --in data/input.csv --dir data/starter
```

The command creates a new directory containing the vault `vault/`, the shares `shares/`, the mixed sealed store `records.vault`, the `operator` endpoint token `caller.token`, and the decoy list `customers_backup.csv`. List any unsupported columns you want to remove with `--drop-columns`. After running the command, distribute the shares to individual holders, move the token to a secret store, and keep the vault and sealed store in separate locations.

### Place a plaintext decoy file

```powershell
python -m mud.vault --vault data/vault plant-decoy --bundle data/records.vault --out data/customers_backup.csv --rows 1000
```

This command generates fake rows solely from the public tables, without reading the original. With `--bundle`, it uses the same columns as the sealed store and checks the lookup index to avoid overlapping phone or account numbers. If you omit the sealed store, it uses the default customer columns. If the data includes phone or account columns, it registers bait labels for some rows in the ledger. Keep the file on a data server you control. Someone who knows the real values can recognize the synthetic list.

## Connect the vault to your application

Run the vault's internal HTTP endpoint on a different computer from the data server. The application server authenticates with the `Authorization: Bearer <token>` header. The endpoint passes the caller name associated with that token to the vault.

```mermaid
flowchart LR
    A[Application server] -->|Caller token| V[Vault endpoint on a separate computer]
    V -->|Read| B[Sealed store on the data server]
```

Register a different name for each application server in the initialized vault. The registration command displays the new token once. The vault stores the caller name and the token's hash. By default, the run command listens only on the local computer. New sealed stores use the distribution table saved in the vault. If you used an external domain profile for an older store, pass the profile file with `--profile`.

```powershell
python -m mud.vault_service add-caller --vault-dir data/vault --name orders
python -m mud.vault_service --vault-dir data/vault --store data/records.vault
```

Put the lookup value in the JSON body. This example calls the endpoint on the same computer with a made-up phone number.

```bash
curl -X POST http://127.0.0.1:8090/v1/lookup -H 'Authorization: Bearer <토큰>' -H 'Content-Type: application/json' -d '{"column":"phone","value":"010-0000-0000"}'
```

To open a row by number, send a zero-based row number such as `{"row": 12}` to `POST /v1/open-row`. The endpoint returns `{"found": true, "record": {...}}` when it finds a row and `{"found": false}` for an empty result. Both responses use status code 200. The `GET /healthz` endpoint returns `{"ok": true}`. Run full exports, key rotation, and honey mode resets from the vault command line.

- Open the endpoint only on the internal network. Allow only application server addresses through the firewall. To connect from another computer, pass an internal address to `--host` and include `--allow-remote`. For connections from outside the internal network, put the endpoint behind a proxy that handles TLS.
- Keep the application server's token in a secret store. An attacker who takes over the application server can use its token to make lookups within the per-minute limit. If the caller touches a decoy row, the vault handles later requests in honey mode.
- This endpoint is an integration example. High availability, redundancy, and hardware security module (HSM) integration are outside its scope.

The vault allows 60 requests in the last 60 seconds and 5,000 in the last 24 hours per caller. By default, it logs an alert when 20 lookups miss within 10 minutes. The first decoy lookup, a request that exceeds a rate limit, or one that reaches the miss threshold receives an empty response. Later requests enter honey mode. If a request without a caller label raises an alert, honey mode applies to everyone. Enable honey mode manually with `honey --caller 운영계정`, using the operational account as the caller. Use `calm --caller 운영계정` to turn it off for that caller and reset their limits. Run `calm` without a caller argument to clear global honey mode.

If an employee reports unexpected results, run `python -m mud.vault --vault data/vault status --caller operator` on the vault. This command shows honey mode status for that caller and for the whole vault.

With `--decoy-after-fails 5`, the endpoint starts returning synthetic rows when a source sends five wrong Bearer tokens within 15 minutes. This feature is off by default. Set the `MUD_HMAC_KEY` environment variable to enable it. The endpoint returns synthetic rows even for correct tokens while the source is locked. Requests without a token get a 401 response. The endpoint uses the directly connected peer as the source for this feature. If several legitimate users share a proxy address, it counts them as one source. [Login gate](GATE.en.md)

Honey mode generates synthetic rows on demand. The same caller making the same request against the same copy gets the same row. For a supported phone or account lookup, the response formats the supplied value as that column requires. The requester already gave the vault this value. The vault chooses other identifiers from values absent from the sealed store. When both contact columns are present, the vault registers the contact field outside the lookup as bait in about one quarter of synthetic responses. It also registers bait contacts from the sealed copy. The vault can use `check_token` to check phone or account values that reach your own service. Monitoring can act on the returned labels or alerts in `audit.jsonl`. Honey mode responses use the same columns and minimum response time as normal responses.

The audit log records the time, request type, and result. It records the reason for changes in mode and provides enough information to count later synthetic responses. It omits requested values and source addresses. The `verify-log` command checks the previous line's hash and the records the vault committed. This can detect edits or deletions in the middle of the log and deletions at the end. Sending the log to storage inaccessible from the vault helps investigate a vault compromise.

## Operating guidelines

Use honey mode and synthetic data only to respond to intruders on your own systems. Keep synthetic data off external sites and away from business partners. Use the tool only on systems you own or have permission to use. Use only masked resident registration numbers, with the trailing digits hidden.

Use `rotate` to reshuffle on a schedule, for example every three months, and after an alert. The command below creates a new vault, new shares, and a new sealed store. Switch operational paths after verifying the new store. A stolen old copy lacks later data changes and new decoys.

```powershell
python -m mud.vault --vault data/vault rotate --new-vault data/vault-next --share-dir data/vault-next-parts --in data/input.csv --out data/records-next.vault --copy-label next
python -m mud.vault --vault data/vault trace --leak data/suspected-leak.csv
```

Reseal backups and analysis copies with distinct `--copy-label` values. The `trace` command compares complete decoy rows in a plaintext CSV against keyed hashes in the copy's ledger. Use the ledger of the vault that made the copy. The comparison requires all the copy's columns. In domain data with small value ranges, rows can match by chance, so consider the match count alongside other evidence.

## Tests with synthetic data

We used `python -m mud.vault selftest` to test 5,000 synthetic original rows and 10,000 decoy rows from the same public distribution. The CSV exported with a quorum matched the original, and audit log verification passed.

| What the attacker has | Test result |
| --- | --- |
| Sealed store only | 0 plaintext matches for the names, phone numbers, and account numbers checked. 0 format errors in 15,000 rows opened with an arbitrary key. The classifier using store bytes, row numbers, and repeated lookup values had an AUC of 0.4992. Using only the distribution of decoded values gave an AUC of 0.4913. |
| Sealed store and one planted row | Across all rows opened with an arbitrary key, 0 phone matches, 0 account matches, and 0 complete row matches for the planted row. |
| Sealed store and a list containing 30% of the original | Compared phone and account numbers from 1,500 rows. Found 0 plaintext matches in the sealed store and 0 matching identifiers in rows opened with an arbitrary key. |
| Sealed store and brief access to the vault program | Received 60 normal lookups in 1 minute. The 61st request got an empty response. In a separate test opening shuffled row numbers, the first request logged a decoy alert. |
| Sealed store and all the vault's single-record keys | Opened all 15,000 rows and separated the 5,000 real rows from the 10,000 decoys. The real rows matched the original. |

| Decoy rows per 1 original row | Average lookups until the first decoy | Expected value for sampling without replacement |
| ---: | ---: | ---: |
| 0.5 | 2.931 | 2.999 |
| 1 | 2.018 | 2.000 |
| 2 | 1.499 | 1.500 |
| 4 | 1.270 | 1.250 |

For each ratio, we ran 2,000 trials, drawing rows without replacement. With enough data, the expected number of lookups until the first decoy is close to the reciprocal of the decoy fraction. The local median response times for normal and honey mode responses were 16.70 ms and 16.50 ms respectively. We measured each 30 times. An AUC of 0.5 corresponds to random guessing for this classifier. These results apply to the tested data and methods.

## Limitations and operational costs

An attacker who steals all single-record keys from the vault server can open every row and compute the positions of the real rows. The quorum check applies to the bulk command. Using the keys directly outside the vault bypasses lookup limits and checks. Even then, the honeychecker can log bait that returns to your own service, and separately retained audit logs can help with an investigation. Rotating keys protects the next sealed store.

Legitimate users who trigger honey mode by accident see incorrect data. Use conservative thresholds, check why the mode activated, and use `calm` to reset it. Someone who already knows the results or measures response times repeatedly may tell the modes apart. Network conditions, load, and disk state can affect response times. Values can repeat, and a column with a finite set of possible responses can only produce so many distinct results.

Lookups require exact matches. Use a quorum export or process statistics and bulk work inside the vault. Lookups rely on the vault staying online. Plan separately for the reads and writes of the sealed store, SQLite state, and audit files. If the source distribution differs from the public synthetic distribution, the decoded data can be easier to distinguish. Use a vetted encryption product to protect production data.

## References

- Ari Juels and Ronald L. Rivest, 2013. [Honeywords: Making Password-Cracking Detectable](https://people.csail.mit.edu/rivest/pubs/JR13-conflicted-copy.pdf)
- Ari Juels and Thomas Ristenpart, 2014. [Honey Encryption: Security Beyond the Brute-Force Bound](https://pages.cs.wisc.edu/~rist/papers/HoneyEncryptionpre.pdf)
- Adi Shamir, 1979. [How to Share a Secret](https://cdn.nakamotoinstitute.org/docs/how-to-share-a-secret.pdf)
