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
| Stolen hash store, honeywords (K=10) | 1/K = 10% / 9.905% | (K−1)/K = 90% / 90.095% |

The simulation applied 10,000 random substitutions, deletions, insertions, and adjacent swaps to a sample password. The predicted chance of a honeyword match in this model was 0% and the run found **0 matches in 10,000 trials**. The first three edits have edit distance at most one, and an adjacent swap has distance at most two. Each honeyword has edit distance at least three from the real password.

## Limits

- This scheme raises an alert when someone uses a honeyword recovered from a stolen hash store. People guessing from outside are unlikely to enter a honeyword, so ordinary lockout handles those attempts. If the checker file is stolen with the hash store, it reveals the real positions. A password leaked by another site where it was reused can already be known to an attacker.
- The default generator preserves where character types appear and uses a small table of syllables, a range of plausible years, and common symbols. Someone who knows the account holder's name or birthday can use that knowledge to rank the candidates. If the real password and honeywords follow the same random distribution and the candidates give no other clues, the shape alone cannot identify the real password. Applications can pass `enroll(..., random_password=True)` for password managers that sample uniformly within character classes. Managers use different distributions, and the edit-distance rule also affects the candidates, so this implementation offers no guarantee of perfect indistinguishability.
- Measured: we tested 400 passwords shaped like word + number + symbol (for example `coffee1991#`). A simple rule, "pick the candidate least similar to the others", found the real password 26.5% of the time among 10 candidates. It would be 10% if the candidates were indistinguishable. Decoys come from one syllable table and resemble each other; a word a person chose does not. The 90% in the table above assumes the thief picks evenly, so expect less for passwords people choose.
- Short passwords can fail enrollment when the generator cannot find enough candidates of the same shape at the required edit distance. Choose a longer password and try again. Measure detection and typo rates in the deployment environment.

Ari Juels and Ronald L. Rivest's 2013 paper covers the separate checker, similar-looking honeywords, typos, and attacker knowledge. [Honeywords paper](https://people.csail.mit.edu/rivest/pubs/JR13.pdf)
