한국어: [GATE.md](GATE.md)

# Login gate

The gate stores a shuffled set of password hashes for each account. The default set contains one real password and nine honeywords. A separate checker holds the position of the real hash. When someone submits a honeyword, the gate opens a decoy session and raises an alert. The correct password then leads to a decoy session too, until an operator verifies the account holder's identity, resets the lock, and registers a new password. Other wrong passwords are rejected. Repeated failures trigger an ordinary lockout by default.

| Policy | When the account holder might be confused | What it catches | What operators need |
| --- | --- | --- | --- |
| Conventional lockout | A failed attempt at the threshold shows a lockout screen | Repeated online guessing | Identity verification for recovery |
| Decoy after repeated failures | The account holder can reach a decoy screen by making repeated mistakes | Attempts at the threshold are routed to synthetic data | Identity verification and decoy sessions |
| Decoy on honeyword use | Ordinary typos count toward a lockout. An account that already raised an alert can see a decoy screen | Use of a honeyword recovered from a stolen hash store | Identity verification, decoy sessions, a separate checker, and alert response |

## Connect it to your service

Load `MUD_HMAC_KEY` from a secret store into the service's environment and keep the key across restarts. In this example, `settings.checker_path` points to the checker file, and the application supplies the session functions.

```python
from mud.gate import Gate
gate = Gate("data/login-gate", checker_path=settings.checker_path, on_decoy=send_alert)

def register(account, password):
    gate.enroll(account, password)

def login(account, password, peer):
    result = gate.login(account, password, source=peer)
    if result.action == "allow": return open_normal_session(account)
    if result.action == "decoy": return open_decoy_session(result.decoy_seed)
    return deny_login()
```

To migrate an existing password store, use the existing verifier on the next successful login for each account awaiting migration. Pass the submitted password to `enroll` after verification succeeds. Once enrollment completes, route the account through `login` and retire its old verification path and hash. Track migration separately so an account that raised an alert stays on the new path during recovery.

Applications can continue using their own verifier with `attempt(account, ok=verified, source=peer)`. Select `decoy_on_lockout=True` to open decoy sessions at the failure threshold. The vault service uses this policy when the operator passes `--decoy-after-fails`.

## Integration guidelines

- Give the checker and the hash store separate access permissions and backup boundaries. Both files use SQLite. For a volume on another server, verify that the service can access it and that file locking and crash recovery work. Keep the default SQLite rollback journal mode for transactions that update both files. The gate denies a password match if it cannot read the checker.
- Pass the connection source verified by the server. The gate stores account and source identifiers as HMACs. An account that reaches the threshold stays locked until reset. A source lock expires one time window after it starts. A successful login clears the account's failures.
- The `on_decoy(account, result)` callback reports `result.reason == "honeyword"` when someone uses a honeyword. Treat it as a sign that the hash store may have leaked. The threshold-based policy reports `"lockout"` and passes `None` for source-only locks. If anyone uses a honeyword, consider resetting passwords for all accounts.
- Verify the account holder's identity through a separate recovery process and close the account's existing sessions. Call `reset(account)` and then `enroll(account, new_password)`. Reset deletes the previous candidates for an account locked by a honeyword. Use `reset(source=peer)` to clear a source lock separately.
- Match the appearance of cookies and screens in real and decoy sessions. Keep the decoy seed on the server and generate synthetic rows with `decoy_records(seed, n)` or `decoy_export(seed, n)`. Keep real reads, writes, payments, and email out of decoy sessions. Both functions share a per-minute request limit and raise `DecoyRateLimit` when it is exceeded. Bulk requests allow up to 50,000 rows by default.
- Pass a vault to `Gate(..., vault=vault)` to use its columns and bait ledger. Use `gate.check_token(column, value)` to look up bait labels on values that come back to your service. For a dedicated vault caller using external authentication, pass the same caller to `attempt(..., caller=caller)` and `reset(..., caller=caller)`.
- The candidates share a salt per account. The gate runs scrypt once on each login for both registered and unregistered accounts and compares all candidates. Measure response times in the deployment environment and limit request volume and concurrency.

## Simulation results

We ran `python -m mud.gate simulate`. The first two policies assume one correct password among 100 candidates in random order, with a threshold of five failures. The honeyword policy assumes someone steals the hash store, recovers all K candidates, and picks one uniformly at random on the first try. Each scenario uses 20,000 trials with seed 141.

| Scenario and policy | Chance of real access, formula / simulation | Chance of diversion or alert, formula / simulation |
| --- | ---: | ---: |
| Online guessing, conventional lockout | 5/100 = 5% / 4.920% | 0% / 0% |
| Online guessing, decoy after repeated failures | 5/100 = 5% / 4.920% | 95% / 95.080% |
| Stolen hash store, honeywords (K=10) | 1/K = 10% / 9.895% | (K−1)/K = 90% / 90.105% |

The simulation applied 10,000 random substitutions, deletions, insertions, and adjacent swaps to a sample password. The predicted chance of a honeyword match in this model was 0% and the run found **0 matches in 10,000 trials**. The first three edits have edit distance at most one, and an adjacent swap has distance at most two. Each honeyword has edit distance at least three from the real password.

### Identifying the real password

We ran `python -m mud.gate simulate --seed 141 --password-candidates 10 --distinguish-trials 2000` for 2,000 trials of each password type. The old generator used a syllable table. The new generator replaces a listed word with another listed word of the same length. For a word outside the list, it builds a new word using letter sequences counted in the list. Both replacement paths preserve the case of each letter.

We shuffled the word list with seed 141, used 80% for generation, and reserved 20% for the out-of-list evaluation. Word-based passwords appended a four-digit year or two to three digits. Some had an initial capital or a common symbol. Random strings had 12 to 16 characters and used `random_password=True`. All three attackers are assumed to know the ten candidates.

- The least-similar attacker picks the candidate with the greatest mean normalized edit distance between its letters and those of the other candidates, breaking ties uniformly.
- The generator-aware attacker picks uniformly among candidates the generation rules cannot produce. If only one remains, it picks that candidate. If every candidate is possible, it picks uniformly among all ten.
- The uniform attacker is the control. Each candidate has the same chance of being picked, so the expected success rate is 10%.

The table gives first-guess success rates among successful enrollments, with Wilson 95% confidence intervals. A result passes if the upper bound is at most 15%.

| Password type | Attacker | Before, success (95% CI) and verdict | After, success (95% CI) and verdict |
| --- | --- | --- | --- |
| In-list word | Least similar | 46.60% (44.42%–48.79%), fail | 10.75% (9.47%–12.18%), pass |
| In-list word | Generator-aware | 99.00% (98.46%–99.35%), fail | 11.05% (9.75%–12.50%), pass |
| In-list word | Uniform | 11.35% (10.03%–12.81%), pass | 10.90% (9.61%–12.34%), pass |
| Out-of-list word | Least similar | 47.75% (45.57%–49.94%), fail | 10.25% (9.00%–11.66%), pass |
| Out-of-list word | Generator-aware | 99.15% (98.64%–99.47%), fail | 22.50% (20.72%–24.38%), fail |
| Out-of-list word | Uniform | 10.90% (9.61%–12.34%), pass | 9.00% (7.82%–10.33%), pass |
| Random string | Least similar | 9.70% (8.48%–11.08%), pass | 9.70% (8.48%–11.08%), pass |
| Random string | Generator-aware | 9.45% (8.24%–10.81%), pass | 9.45% (8.24%–10.81%), pass |
| Random string | Uniform | 10.45% (9.18%–11.87%), pass | 10.45% (9.18%–11.87%), pass |

There were zero enrollment failures in 6,000 trials before the change and zero in 6,000 after it. The least-similar test did not reproduce the previously reported 26.5%. The exact method of the earlier test is unknown.

The word list comes from EFF's 2016 publication. It retains lowercase English words of three to nine letters and sorts them alphabetically. [EFF Large Wordlist for Passphrases](https://www.eff.org/files/2016/07/18/eff_large_wordlist.txt), [EFF copyright policy (CC BY 4.0)](https://www.eff.org/copyright)

## Limits

- This scheme raises an alert when someone uses a honeyword recovered from a stolen hash store. People guessing from outside are unlikely to enter a honeyword, so ordinary lockout handles those attempts. If the checker file is stolen with the hash store, it reveals the real positions. A password leaked by another site where it was reused can already be known to an attacker.
- The generator-aware attacker exceeded the limit for out-of-list words. If a user's word is outside the list and the learned letter sequences cannot produce it, the real password can stand out. The Honeywords paper also explains that this risk depends on how closely the generator matches the distribution of user-chosen passwords. [Honeywords paper, section 4.1.2 and table 1](https://people.csail.mit.edu/rivest/pubs/JR13.pdf)
- Someone who knows the account holder's name or birthday can use that information to rank the candidates. Applications can pass `enroll(..., random_password=True)` for password managers that sample uniformly within character classes. Password managers vary in how they generate strings, and the edit-distance rule also affects the candidates.
- Short passwords can fail enrollment when the generator cannot find enough candidates of the same shape at the required edit distance. Choose a longer password and try again. Measure detection and typo rates in the deployment environment.

Ari Juels and Ronald L. Rivest's 2013 paper covers the separate checker, similar-looking honeywords, typos, and attacker knowledge. [Honeywords paper](https://people.csail.mit.edu/rivest/pubs/JR13.pdf)
