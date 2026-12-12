# A honeychecker for detecting attempts to verify stolen records

## How attackers identify the real list

The [decoy keys method](KEYMIX.en.md) mixes one real list and several decoy lists in one table. The sealed store contains no marker that identifies the real key.

An attacker can still check outside the sealed store. With 10 keys, an attacker can try one record from each list at the real login endpoint. At most 10 attempts identify the real key.

Stolen data can still be useful when you add keys or combinations. Doing so only increases the number of attempts.

## Three ways an attacker can check

- (a) Checking against the operator's service. The attacker tries values from the list in logins, customer lookups, or password resets. This is the check the operator can act on.
- (b) Using a planted record. An attacker who signs up before stealing the data can find their own row in the sealed store and calculate which key matches its tag. This reveals the real key without contacting the service.
- (c) Checking outside the service. The attacker can call numbers from the list or compare it with other leaked data.

Mixing leaves planted records and outside checks possible. The honeychecker covers (a).

## What the honeychecker does

The honeychecker raises an alert as soon as any value from a decoy list reaches the operator's system. An attacker with 10 keys can find the real one in at most 10 attempts, but the first attempt triggers an alert 9 times out of 10 under the assumptions below.

The idea comes from Ari Juels and Ronald L. Rivest's 2013 paper *Honeywords: Making Password-Cracking Detectable*. They placed decoy passwords alongside a real password and used a separate honeychecker to detect use of a decoy. This tool applies the idea to customer records. [Honeywords](https://dspace.mit.edu/handle/1721.1/90627)

- The honeychecker takes identifiers such as phone numbers, email addresses, and account numbers from every row in the decoy lists. It removes spaces and hyphens, converts the values to lowercase, and computes HMAC-SHA256 with a key dedicated to the honeychecker. The ledger stores only the resulting hashes for those values.
- The ledger uses random labels to identify the lists. It leaves out keys, key filenames, real or decoy roles, and values from the real list.
- Keep a separate mapping from labels to key files. Store it away from the honeychecker. When an alert fires, use the mapping to identify the leaked key.
- The honeychecker classifies inputs as `decoy` (a value from a decoy list), `known` (a value from the real list), or `unknown` (a value in neither). Without a hash file for the real list, it classifies all other values as `unknown`.
- The honeychecker appends one log line per check with the time, verdict, column name, and label. It omits the input value and source address.

The [combination key method](COMBOKEY.en.md) generates a new list for each wrong passphrase, which makes preregistering bait values impossible. Values from a wrong list represent customers outside the operator's system. The `miss-monitor` command raises an alert when many `unknown` results occur in a short time. The default threshold is 20 in 10 minutes.

## How to use it

Run the honeychecker away from the data server. This PowerShell example uses the sealed store and key directory made in the [decoy keys guide](KEYMIX.en.md). The `$realKey` variable holds the real key file's path.

```powershell
python -m mud.honeycheck make-key --out data/check.key
python -m mud.honeycheck build --store data/keymix-store.csv --key-dir data/keymix-keys --real-key-file $realKey --id-columns phone email account --out data/ledger.json --check-key-file data/check.key --map-out data/ledger-map.json --real-out data/ledger-known.json
python -m mud.honeycheck check --ledger data/ledger.json --check-key-file data/check.key --known data/ledger-known.json --log data/honeycheck.jsonl --column phone --value 010-0000-0000
python -m mud.honeycheck miss-monitor --log data/honeycheck.jsonl --window 600 --threshold 20
python -m mud.honeycheck simulate
```

- The `build` command requires fresh output paths. It stops if a file with the same name already exists.
- Choose identifier columns whose values differ from person to person. A value shared by the real and decoy lists would raise a false alert for a real customer, so `build` stops if it finds one.
- The `--real-out` option is optional. With this file, the honeychecker can distinguish `known` from `unknown`. Treat the file as sensitive because it reveals the real customer count and allows checks of whether a value belongs to a real customer.
- The `check` command reads the first line from standard input if you omit `--value`.
- The `miss-monitor` command exits with code `1` when it raises an alert.
- Rebuild the ledger each time you reseal the store.

## Connect it to your service

Connect the honeychecker only to systems you own. Call it on every login, lookup, or password reset request.

```python
checker = Checker(ledger, check_key_file, known=known_file, log=log_file)

def login(phone, password):
    verdict = checker.check('phone', phone)
    if verdict == 'decoy' or checker.miss_alarm():
        alert_operator()          # Send the alert privately.
    if verdict == 'decoy' or not password_matches(phone, password):
        return 'The phone number or password is incorrect.'   # Use the same response in both cases.
    return start_session(phone)
```

Follow these rules in the service.

- Return the same public response for a decoy value as for an incorrect attempt using a real value. Differences in the response or its timing let an attacker distinguish decoys.
- Send alerts privately.
- Respond to an alert by blocking the connection or locking the account, then rotating the keys and resealing the store. An attacker can try the next list if the alert triggers no action.

## Simulation results

The `python -m mud.honeycheck simulate` command calculated these values. The simulation ran 10,000 trials with seed 141.

With decoy keys, the attacker has all K keys and does not know which key is real. The attacker picks lists in random order and submits one record from each list to the service. The first alert causes an immediate lock. Under these assumptions, the probability of finding the real key before detection is 1/K, and the probability of detection on the first attempt is (K−1)/K.

| Number of keys K | Maximum attempts without a honeychecker | Average attempts without a honeychecker (formula / simulation) | Probability of finding the key before detection (formula / simulation) | Probability of detection on the first attempt (formula / simulation) |
| --- | --- | --- | --- | --- |
| 2 | 2 | 1.5 / 1.5012 | 0.5 / 0.4988 | 0.5 / 0.5012 |
| 5 | 5 | 3.0 / 3.0088 | 0.2 / 0.1994 | 0.8 / 0.8006 |
| 10 | 10 | 5.5 / 5.4787 | 0.1 / 0.1050 | 0.9 / 0.8950 |
| 50 | 50 | 25.5 / 25.5434 | 0.02 / 0.0163 | 0.98 / 0.9837 |

For a combination key, exactly one of N candidates is correct. The attacker tries candidates in random order without repeating them. Every wrong candidate produces an `unknown`. The 20th `unknown` in 10 minutes triggers the alert. The probability of finding the right candidate before detection is 20/N, capped at 1. The last column shows the average number of days to find it when the attacker stays at or below 19 attempts per 10 minutes to avoid the alert.

| Number of candidates N | Probability of finding it before detection (formula / simulation) | Average days to find it below the threshold |
| --- | --- | --- |
| 100 | 0.2 / 0.1955 | 0.02 |
| 10,000 | 0.002 / 0.0019 | 1.8 |
| 1,000,000 | 0.00002 / 0.0000 | 183 |
| 3,628,800 (10!) | 0.0000055 / 0.0000 | 663 |

These figures come from the assumptions above. The simulation did not measure detection rates in a live service.

## Limitations

- The honeychecker only detects (a). An attacker who uses a planted record to find the real key never contacts it. The repository test suite reproduces this limitation in code. With a combination key, an attacker can use the same approach to find the passphrase that opens their own row with their own details. [tests/test_honeycheck.py](../tests/test_honeycheck.py)
- Calls to phone numbers and checks against other leaks also bypass the honeychecker.
- The attacker can succeed before detection. With 10 keys, the attacker picks the real list on the first attempt about 1 time in 10.
- The honeychecker only sees values that reach the operator's own service.
- The `miss-monitor` threshold helps distinguish an attack from normal typos and lookups for former customers. Attempts that stay below the threshold avoid the alert. Lowering the threshold increases false alerts. The `unknown` verdict is useful only when you supply the `--real-out` file. Customers who join after the ledger was built show up as `unknown`. Rebuild the sealed store and ledger as you add customers.
- A leak of the honeychecker ledger reveals the total number of hashed bait identifiers and the count per label. If the honeychecker's key also leaks, the attacker can check the rows in the sealed store for decoys and identify the remaining rows as real. Keep the key and ledger away from the data server.
- The mapping from labels to key files lists only decoy key filenames. Anyone who has both the mapping and the key directory can identify the real key by its absence from the mapping. Keep the mapping separate from the honeychecker, the key directory, and the data server.
- If the set of possible identifiers is small, as with phone numbers, someone with the honeychecker's key can recover values by hashing guesses one by one.
- The honeychecker log grows by one line per request. In operation, split and store logs by date.
- This is a prototype. The service handles matching response times and locking after an alert.
