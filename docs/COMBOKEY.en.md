# Seal a list with a combination key

This prototype seals a CSV list and restores the retained columns and rows when you use the same key shares and passphrase. If you open the sealed store with a different passphrase, the tool generates a new list with the same columns and row count. It uses public distribution tables to generate values that follow the existing generator's rules. It creates these lists when you open the sealed store.

## How it works

The tool writes a fresh random value called a salt in the header of each sealed store. It uses the passphrase and salt as inputs to scrypt, then uses the result to shuffle the shares. It starts by sorting the shares by the hashes of their file contents. It then applies a Fisher–Yates shuffle, giving each remaining position an equal chance. Renaming or moving the files leaves the order the same as long as their contents stay the same. The tool uses the scrypt result and the shuffled shares as inputs to HMAC to derive the key for the sealed store. For K shares, K! counts only the possible orders. The effective key space depends on both the possible passphrases and the shares. Passphrases that produce the same order still yield different keys.

For each cell, the tool divides a range of 128-bit integers into intervals for the possible values. Values that occur more often in the public table get wider intervals. The tool picks a random integer from the original value's interval, adds a number derived from the key, and stores the result. Opening the store with the same key subtracts that number and recovers the original integer. A different key gives a different integer and decodes to the value for that interval. The tool decodes the province or metropolitan city before selecting a district within it.

This example shows what happens when you open a one-row sealed store with three different share orders. The names and their pairings with locations are made up.

| Share order | Name | Province or metropolitan city | District |
| --- | --- | --- | --- |
| 가 → 나 → 다 | 김서윤 | 서울특별시 | 종로구 |
| 나 → 가 → 다 | 이지원 | 부산광역시 | 동래구 |
| 다 → 가 → 나 | 박민준 | 대구광역시 | 달서구 |

This prototype applies distribution-transforming encoding (DTE) from honey encryption to Korean-style personal data tables and domain data. The paper explains how to use cumulative probabilities to define intervals and how to pick a random point in a value's interval when encoding it. [Ari Juels and Thomas Ristenpart, *Honey Encryption: Security Beyond the Brute-Force Bound*, EUROCRYPT 2014](https://iacr.org/archive/eurocrypt2014/84410181/84410181.pdf)

## How to use it

Specify a dedicated folder for the shares when you seal the CSV. If the folder has no shares, `seal` creates ten 32-byte shares. Choose a separate location for the sealed store. Use `--drop-columns` as shown to remove columns the existing synthetic data generator does not support.

```powershell
python -m mud.combokey seal --in data/input.csv --out data/list.combo --key-dir data/조각 --drop-columns person_id email password
python -m mud.combokey open --store data/list.combo --key-dir data/조각 --out data/output.csv
```

1. Enter the passphrase twice when you run `seal`. Write down the four check words the tool displays and keep them separate from the sealed store.
2. Use the same folder with `open` and enter the passphrase once. A different passphrase also gives you a plausible CSV and four check words.
3. Before using the output CSV, compare the four words on screen with the ones you recorded, in order. The tool selects the words from the first 20 bits of the CSV hash and only shows them on screen. Different lists can yield the same words by chance.

For automation, use `--pass-file` to specify a UTF-8 passphrase file or set the `MUD_COMBO_PASS` environment variable. If you set both, the file takes precedence. The tool strips one final line break from the file and keeps leading and trailing spaces as part of the passphrase. The tool accepts passphrases through these inputs to keep them out of shell history.

You can also set the share order yourself. Use `make-keys` with the number of shares you want, then pass the actual file paths to `--keys` in the chosen order. Use the same method to open older stores made with `--keys`. The filenames `a.key`, `b.key`, and `c.key` are examples.

```powershell
python -m mud.combokey make-keys --dir data/별도조각 --n 3
python -m mud.combokey seal --in data/input.csv --out data/ordered.combo --keys data/별도조각/a.key data/별도조각/b.key data/별도조각/c.key --drop-columns person_id email password
python -m mud.combokey open --store data/ordered.combo --keys data/별도조각/a.key data/별도조각/b.key data/별도조각/c.key --out data/ordered.csv
```

- With `--use 2`, the tool uses only the first two shares in the order listed. To open the sealed store later, pass those same two files in the same order. From K shares, there are K!/(K−m)! ways to choose and order m shares.
- The tool stops sealing if it sees a column it does not recognize. Use `--drop-columns` to remove it. The tool also rejects rows with names outside the public tables or values that conflict with earlier columns, and reports how many rows it rejected. With `--drop-unsupported`, it drops those rows and reports how many remain.
- The personal data profile supports surname, given name, gender, province or metropolitan city, district, date of birth, age, job group, household size, number of orders, last order category, phone and account numbers, and masked resident registration numbers. To keep the district, include the province or metropolitan city. To keep the last order category, include the number of orders. The tool recreates the masked resident registration number from date of birth and gender, and recalculates age from date of birth. You can also include age alone. The prototype follows the existing generator's `realistic` phone and account number formats.
- To seal domain data, specify a public profile, for example `seal --profile configs/profiles/semiconductor_etch.json`. The tool supports named categories, category-dependent numbers, and normal, log-normal, and uniform numeric distributions. Numbers follow the decimal precision and ranges in the profile. Category-dependent numeric columns require the category they depend on. Leave out domain identifiers, timestamps, and numeric columns that follow linear relationships or change over time. For example, for the semiconductor profile, use `--drop-columns wafer_id timestamp etch_rate_nm_min`.
- The sealed store contains the public table's hash and the format version. The `open` command looks for the default distribution table and the domain profiles in the repository. If you used an external profile, pass the original JSON file with `open --profile`. Changing a distribution table file causes a hash mismatch when opening older stores that used it.

## Operating guidelines

Use the tool only on systems you own or have explicit permission to use. Keep the sealed store and shares in locations with restricted access. The tool masks the trailing part of the resident registration number with asterisks and never creates a complete 13-digit number. The public tables come from the existing generator and domain profiles. Publishing value lists or frequency tables from the original list can expose its values.

- Keep the share folder and passphrase in separate places. A passphrase in a configuration file on the data server can leak with the shares on that server.
- Use a long passphrase. We recommend at least six randomly selected words.
- Back up the share folder separately. Recovery requires both the shares and the passphrase.
- **A separate check file on the same server as the sealed store lets anyone with both files verify a guess. Keep it away from the data server.** To compare automatically, add `--check-out <separate file>` when sealing and `--check <separate file>` when opening. The tool writes the first 16 characters of the retained CSV's hash to that separate file. With `--check`, the tool writes the output CSV only if the check value matches.

## Prototype measurements

The `python -m mud.combokey selftest` command tests the mode where you specify the shares directly. These results used 10 shares and a synthetic list of 10,000 rows.

| Test | Result |
| --- | --- |
| Round trip with the correct order | All values in supported columns matched |
| Format check with wrong orders | 200 orders, 8 rows per order, 0 format errors |
| Search for original names and phone strings in the sealed store | 0 matches |
| Distinguish the original from lists opened with wrong orders, using the same distribution | AUC 0.5026 |
| Distinguish the original after concentrating its rows in one province or metropolitan city | AUC 0.9361 |
| Open 10,000 rows and write a CSV with default scrypt settings | 0.747 seconds |
| Test one candidate (one scrypt run and the first 8 rows, `probe_seconds`) | 0.112 seconds |

The AUC test used the columns from the existing distinguishability test and logistic regression. It trained on the first 5,000 rows and tested on the last 5,000. A score near 0.5 means the classifier separated rows from the two groups about as well as random guessing in this test. The same test more easily distinguished a list concentrated in one province or metropolitan city.

### Time to try all candidates

An attacker can test a candidate with one scrypt run and just the first few rows of the 10,000-row list. The `selftest` command measures this cost as `probe_seconds`. In the measurement above, one scrypt run and opening 8 rows took 0.112 seconds.

- Sealed store with an explicit share order. At the measured rate (`probe_serial_seconds`), all 10! (3,628,800) orders of 10 shares take about 407,000 seconds, or 4.7 days, to test on one computer in a single thread. Using more computers cuts the time proportionally. Using the time to open all 10,000 rows (0.747 seconds) gives about 31 days, but the attacker only needs a sample.
- Sealed store made with a passphrase. The candidate count comes from the set of possible passphrases. Each passphrase determines the share order, so the attacker only tries passphrases. Short or common passphrases are quick to guess. At the same measured rate, testing all four-digit passphrases (10,000 possibilities) takes about 19 minutes. Testing a list of 1 million common passphrases takes about 1.3 days. Extending that time requires a much larger set of possibilities, such as six randomly selected words.

Even after opening every candidate, the attacker still has to identify the original outside the sealed store. The store has no marker that identifies it. The limitations below describe those checks.

## Limitations

- An attacker has three ways to verify a list outside the sealed store.
  - (a) Checking against the operator's service. The attacker tries values from candidate lists in logins, customer lookups, or password resets. Values from incorrect lists refer to customers absent from the operator's system. A spike in lookups for missing customers can alert the operator. Adding passphrases or shares only increases the number of attempts.
  - (b) Using a planted record. An attacker who signs up before stealing the sealed store can test which passphrase decodes their own row into their own details, offline. The scheme offers no protection against this attack.
  - (c) Checking outside the service. The attacker can call numbers or compare against other leaked data to pick out the original. These checks are outside the scheme's protection.
  - For the honeychecker that detects (a), see [HONEYCHECK.en.md](HONEYCHECK.en.md).
- If the public table differs from the real population, those distribution differences can reveal the original. The same-distribution AUC applies to the synthetic data and classifier used in this test. Real lists can contain clues outside the prototype's distributions, such as links between location and occupation or differences in numeric formatting.
- Free-text fields such as detailed addresses, email usernames, and passwords fall outside the supported formats, as does the generator's `person_id`.
- A server that opens lists automatically needs access to the passphrase. Someone who takes over that entire server can obtain the passphrase and shares and open the original. This scheme covers cases where only the sealed store and shares leak, such as leaked backups, storage leaks, or files copied by an insider.
- Assume attackers can test candidate passphrases or share orders. Protection depends on how hard it is to identify the original after opening candidates. Different passphrases or orders can produce the same values.
- Lists opened with a different passphrase cannot contain preregistered bait. Using stored decoy lists alongside this scheme can address that gap.
- The sealed store has no built-in value for checking the original or detecting tampering. Changing the numbers in the store can produce a different list. Use separate protections if you need to preserve the original or detect tampering.
