# Open different lists from one table with different keys

Mix several lists in one CSV so that someone who steals a key has a harder time telling whether the list it opens is the operational one. Operators can add bait records to each list. When someone uses a bait record, operators can identify the key number for its list.

The tool stores the CSV in plaintext. Anyone who can read it can see every row, including real rows, even without a key. The tool hides which list each row belongs to and checks for tampering. Use separate access controls and encryption to protect the data itself.

## How it works

```text
Operational list ── Synthetic lists of equal size ── Optional bait for each list
       │                        │
       └──── Tag rows with a different key for each list ────┘
                                ↓
                         One shuffled CSV
                                │
       Use a key to select matching rows, rebuild the chain, and check the seal
```

The tool prefixes each column name and value with its UTF-8 byte length. It then uses the list key to compute an HMAC-SHA256 and writes the first 16 bytes in hexadecimal to `mud_tag`. For each key, the tool chains the tags in the order it encounters matching rows in the shuffled CSV. It shuffles the final values from these chains and stores them in `.seals.json`. The sidecar file contains only the seal values, with no key names or roles.

When you supply a key, the tool selects rows with matching tags. The seal fails if someone removes a row from that list or changes its values or order. The seal can still pass if the changes affect only another list. If zero rows match, the tool reports that the key does not belong to this sealed store. It gives the same result if all the rows for that key are gone.

## Run it with synthetic data

Run the following commands in the repository's Python environment. The example uses PowerShell. Use fresh output names on the first run. When prompted, enter the real key filename shown on screen.

```powershell
python -m mud generate --dataset keymix-input --rows 1000 --format csv
python -m mud keymix seal --real data/keymix-input/chunk-000000.csv --out data/keymix-store.csv --keys 3 --key-dir data/keymix-keys --seed 141
$realKey = Join-Path data/keymix-keys (Read-Host '화면에 나온 진짜 키 파일 이름')
python -m mud keymix open --store data/keymix-store.csv --key-file $realKey --out data/keymix-opened.csv
python -m mud keymix verify --store data/keymix-store.csv --key-file $realKey
```

The `seal` command uses the existing generator to make decoy lists with the same column order as the original. For a CSV that needs different columns, specify a domain profile JSON file with `--profile`. The tool accepts columns supported by the profile or the default generator. Use the default generator's value formats. The tool also adapts to digit-only phone and account numbers and some common date formats. It skips synthetic rows with a phone, email, or account value that happens to match the original. Use `--seed` to reproduce synthetic data in tests. The tool picks the keys and the row order at random.

The `seal` command writes all key files with the same naming pattern, size, and modification time. It sets permissions to `0600` on POSIX and limits access to the owner on Windows. To use an existing 32-byte key, specify the file with `--real-key-file`. The tool shows the real key's **filename** once. The `open` command uses the same CSV format and status messages for every key. The exit code is `0` if the seal matches and `1` if it fails. The tool keeps matching rows even when the seal fails, so check the result before using the list.

Use the following commands to keep key shares in different places. You need all the shares to recover the original key with XOR. If you lose a share, you need the original key or a backup you saved earlier. After running `join`, verify the recovered key against the seal.

```powershell
python -m mud keymix split --key-file $realKey --parts 3 --out-dir data/keymix-parts
python -m mud keymix join --parts data/keymix-parts/part-1.key data/keymix-parts/part-2.key data/keymix-parts/part-3.key --out data/keymix-joined.key
python -m mud keymix verify --store data/keymix-store.csv --key-file data/keymix-joined.key
python -m mud.keymix selftest
```

## Bait records and operations

- Give `--canaries` a count to add the same number of synthetic bait records to every list. The default table needs an `email` column. The existing email bait feature uses the `MUD_HMAC_KEY` and `MUD_CANARY_DOMAIN` environment variables. The existing `mud canary hit` command records incoming mail. The `mud canary lookup` command shows the batch's key number and detection records.
- A domain profile needs an ID column and a numeric marker column. The tool writes `.placements.json` with key numbers and adds the profile's trailing-digit markers. The existing `mud.profiles check` command checks records using the same profile and the `MUD_HMAC_KEY` environment variable. It takes a file as input. Both ledgers leave out key roles.
- Use a fresh key directory for each sealed store. Sort the filenames in that directory in ascending order to match the ledger's key numbers, starting at 1.
- For operational use, open the list with the real key and verify its seal. Give the real key and the decoy keys similar storage locations, filenames, and backups. Keep the alert receiver separate from the data server.
- To update the sealed store, change the original and seal it again at a new output path. Manage the CSV and its seal sidecar together.
- Use the tool only on systems you own or have permission to use. Use resident registration numbers with the trailing digits masked. Review the legal requirements for data handling and monitoring before putting the tool into use.

## Distinguishability test and limitations

The `selftest` command uses the same generator for the list that plays the operational role. It checks the row count for each key, the distribution of row positions in the CSV, and the value distribution for each byte of the 16-byte tags. It reports p-values from chi-square tests. A classifier uses the existing string features to compute cross-validated AUC across the synthetic lists. An AUC near 0.5 means that the classifier performed close to random guessing on that sample.

An attacker can identify the real list by comparing it with previously leaked data. Someone who obtains all the keys can open and compare every list. Watching a key being used or finding out who operates the alerts can also reveal key roles. With K keys, the CSV has about K times as many rows. Opening it requires scanning the entire sealed store.

An attacker can check which key is real outside the sealed store in three ways.

- (a) Checking against the operator's service. The attacker tries one record from each list in a login, customer lookup, or password reset. With 10 keys, at most 10 attempts identify the real key. Adding keys only increases the number of attempts. A honeychecker can detect this by raising an alert as soon as it sees a value from a decoy list.
- (b) Using a planted record. An attacker who signs up before stealing the sealed store and keys can calculate which key matches the tag on their own row. The check takes place offline, so the honeychecker raises no alert. The scheme offers no protection against this attack.
- (c) Checking outside the service. The attacker can call numbers in the list or compare the list with other leaks. These checks are outside the scheme's protection.

See how to build a honeychecker and connect it to a service in [HONEYCHECK.en.md](HONEYCHECK.en.md).

If you need to protect the contents in case the CSV leaks, use a separate encrypted store with restricted access. This example applies row tags and seals to a plaintext CSV.

## How this relates to prior work

This storage scheme combines known techniques.

Filtering records with keyed tags follows the principle in Rivest's *Chaffing and Winnowing* (1998). That paper also describes a setup where different keys select different content. [Chaffing and Winnowing](https://people.csail.mit.edu/rivest/pubs/Riv98a.prepub.txt)

Juels and Rivest's *Honeywords* (2013) mixed one real password with several decoys and raised an alert when someone used a decoy. Bojinov et al.'s *Kamouflage* (2010) describes keeping several complete decoy sets. [Honeywords](https://dspace.mit.edu/handle/1721.1/90627), [Kamouflage](https://crypto.stanford.edu/~dabo/pubs/abstracts/passwordmgr.html)

Honeytokens are monitored fake records that help detect leaks. Tools such as Thinkst's Canarytokens use them. [Canarytokens](https://docs.canarytokens.org/guide/aws-keys-token)

We adapted these techniques to customer tables.

We gave each decoy key one synthetic customer list and put different monitored addresses in each list.

When an alert fires, it identifies which key leaked.

We used a hash chain for each key's list so that we can detect changes to its rows.

Our December 2026 search turned up no work on this exact combination within the sources we reviewed. Other work may exist beyond that search.

The scheme is less effective when real and synthetic records are distinguishable by their statistics. [Golla et al., *On the Security of Cracking-Resistant Password Vaults*, 2016](https://cispa.de/en/research/publications/76046-on-the-security-of-cracking-resistant-password-vaults)

An attacker can also match records against other leaks to pick out the real ones.

This is a prototype. Protect the data itself with separate encryption.
