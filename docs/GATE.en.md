# Login gate

The gate opens a decoy session after the number of wrong passwords reaches the site's threshold. The session contains synthetic customer data and bait. Once the account reaches that threshold, even the correct password opens a decoy session. As with a conventional lockout, the operator verifies the account holder's identity through a separate process and resets the account. The *Honeywords* paper also discusses honeycheckers and decoy accounts. [Juels and Rivest, *Honeywords*](https://people.csail.mit.edu/rivest/pubs/JR13-conflicted-copy.pdf)

| Situation | Conventional lockout | Gate |
| --- | --- | --- |
| Wrong password before the threshold | Failure response | Failure response |
| Request that reaches the threshold and later requests | Lockout screen | Decoy account screen |
| Correct password after the account locks | Recovery after identity verification | Decoy session, then recovery after identity verification |
| Bulk download from a decoy session | Not applicable | Synthetic rows up to the configured limit per request |

## Connect it to your service

When starting the service, load `MUD_HMAC_KEY` from a secret store into the environment. Use the same key when that service restarts. Pass the result from the app's own authentication code and the connection source verified by the server to the gate. The app provides the integration functions called in this example.

```python
from mud.gate import Gate

gate = Gate("data/login-gate", max_fails=5, window_seconds=900, source_max_fails=20)

def login(account, password, peer):
    result = gate.attempt(subject=account, ok=verify(account, password), source=peer)
    if result.action == "allow":
        return open_normal_session(account)
    if result.action == "decoy":
        return open_decoy_session(result.decoy_seed)
    return deny_login()
```

- After verifying the account holder's identity, call `gate.reset(account)` and close any existing decoy sessions. To clear the source state separately, use `gate.reset(source=peer)`. The per-account failure count goes down when a login succeeds or when failures fall outside the time window. An account that reaches the threshold stays locked until reset. The source counts failures across accounts and unlocks one time window after it was locked.
- Connect `on_decoy(subject, result)` to receive a callback when the threshold is first reached. If only the source locks, `subject` is `None`. When an account locks, use the callback to tell its owner how to verify their identity and reset the account through your site's email or existing alerts. SQLite stores HMACs of the account and connection source, timestamps, and failure state. The next authentication request clears old failures and expired source locks.
- Keep the seed for the decoy session on the server. With a seed for the same account and configuration, `gate.decoy_records(seed, n)` and `gate.decoy_export(seed, n)` produce rows in the same order. Bulk requests allow up to 50,000 rows by default. The two functions share a per-minute request limit for each decoy session. The default is 10 times the normal limit of 60 requests per minute. Handle `DecoyRateLimit` when the session reaches the limit.
- Pass a vault to `Gate(..., vault=vault)` to use the vault's columns and bait ledger. When the vault has a sealed store, the gate checks the existing index so synthetic phone or account numbers do not overlap. Use `gate.check_token(column, value)` to check the bait label for a contact value that returns to your own service. If the account has a dedicated vault caller, pass it to `attempt(..., caller=caller)` to connect honey mode. Pass the same caller to `reset(account, caller=caller)` during recovery. For callers shared by several staff members, use the per-session synthetic row functions.

## Integration guidelines

- Give decoy sessions the same cookie format, screens, and download response formats as normal sessions. Measure and compare response times in the production environment. Keep the actual session permissions and data access paths separate on the server.
- Discard actions taken in a decoy session. Allow real payments, email, calls to business partners, and changes to real data only in normal sessions. Sending actual payments or messages to a third party can cause legal problems. Serve synthetic data only in responses from your own systems.
- Someone who already knows the real customers can recognize a synthetic response. The decoy screen also opens when the account holder reaches the threshold by accident, so provide an identity verification path separate from login.

## Simulation results

We ran `python -m mud.gate simulate` and `python -m mud.gate simulate --max-fails 10`. We assumed 100 candidates with one correct password in a uniformly random order. Each run uses one sequence of login attempts. Entering the correct password before or on the attempt that would reach the threshold yields the same amount of real data. With the gate, entering only wrong passwords up to the threshold yields the same amount of synthetic data. Conventional lockout yields no downloads in locked runs. We calculate the share of synthetic rows using the rows actually downloaded as the denominator.

| Threshold | Policy | Probability of getting real data (formula / simulation) | When the lockout appears | Share of synthetic rows (formula / simulation) |
| ---: | --- | ---: | --- | ---: |
| 5 attempts | Conventional lockout | 5% / 4.920% | 5th failure | 0% / 0% |
| 5 attempts | Gate | 5% / 4.920% | No visible lockout | 95% / 95.080% |
| 10 attempts | Conventional lockout | 10% / 9.965% | 10th failure | 0% / 0% |
| 10 attempts | Gate | 10% / 9.965% | No visible lockout | 90% / 90.035% |

For each threshold, we ran 20,000 trials with seed 141. The probability of getting real data is `threshold / candidate count`. Every row downloaded under conventional lockout is real. With the gate, the share of synthetic rows is `1 - probability of getting real data`. The timing column gives the attempt number when a lockout screen appears. The simulation leaves out real password distributions, when people notice a decoy, and attempts from other connection sources.
