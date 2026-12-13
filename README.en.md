# Project MUD

[한국어](README.md) | **English**

**An open toolkit that makes stolen personal data worth less.**

Attackers steal customer records because the records sell. Project MUD lowers that value in two ways.

1. **Dilute** — Generate realistic but fake Korean customer records and mix them into your own system. When a large share of a stolen dump is fake, the thief must pay to sort it and buyers stop trusting it.
2. **Detect** — Plant a decoy in each fake record. When someone emails a decoy address or opens a decoy link, you learn which dataset leaked and when. If the thief never uses a decoy, no alert arrives.

> A **decoy** is a fake record that nobody uses. If someone touches it, you know the data leaked.

<img src="docs/img/principle-mix.en.svg" alt="Without fake records, all 10 stolen records are usable and the value is high. With 3 real and 7 fake records, sorting costs money and time, so the value drops." width="720">

When many fake records sit in a stolen dump, the thief must spend money and time to find the usable ones. The dump is worth less.

<img src="docs/img/principle-decoy.en.svg" alt="Four steps: plant a decoy, data leaks, someone touches the decoy, an alert names the storage place that leaked." width="720">

Each storage place gets its own decoy. When someone emails a decoy address or opens a decoy link, you learn which storage place leaked.

## What is included

| Part | What it does |
|---|---|
| Generator | Korean-style synthetic records (name, phone, email, address, masked resident number, account, password). One million rows in about five seconds. |
| Decoy records | Fake customers whose email or link reports back when used (honeytokens / canary records). |
| Fake `.env` keys | Plant fake keys in a config file. Someone who calls your API with a stolen fake key gets only synthetic records, and an alert is logged. | [docs/ENV_DECOY.en.md](docs/ENV_DECOY.en.md) |
| Organisation API | Issue decoys, receive hit notifications by webhook, export an incident report. Off by default. |
| Distinguishability test | A classifier two-sample test that measures how well a program can tell fake records apart. |
| Economics model | Estimates the share of fake records at which stealing stops paying. |
| Dashboard | A read-only page that shows the results in plain words. |

## Try it in your browser

No install: <https://project-mud-kr.github.io/project-mud/> shows 20 sample records and a small decoy demo. Everything runs in your browser and nothing is uploaded. Data made on that page carries a public origin mark; data for real defence is made with the command-line tool.

## Beyond personal data

A JSON profile describes any table (columns, ranges, relations), so the same generator and decoy rows work for other fields. Two made-up examples are included: semiconductor etch parameters and plant sensor readings. See [docs/PROFILES.md](docs/PROFILES.md).

## Use it from AI tools

An MCP server and a skill file let assistants such as Claude call the generator and the decoy tools directly ("make 1,000 test customer records", "plant decoy rows in this table"). The secret key never appears in tool output, and files stay inside one working folder. See [docs/AI_TOOLS.md](docs/AI_TOOLS.md) (Korean).

## Keeping data useless even if keys are stolen (experimental)

If the key that separates real records from fake ones is stolen together with the data, mixing in fakes stops helping. These experimental features mix fakes into the keys too, and keep the ability to open the data away from the data. They assume a break-in will happen and aim to make the stolen copy hard to use.

| Method | What it does | Guide |
| --- | --- | --- |
| Decoy keys | Several keys are made. Each one yields a plausible customer list, and using a list from a decoy key raises an alert. | [docs/KEYMIX.en.md](docs/KEYMIX.en.md) |
| Combination key | A wrong passphrase gives no error, only another plausible list. Fake lists are not stored, so the stored size does not grow. | [docs/COMBOKEY.en.md](docs/COMBOKEY.en.md) |
| Honeychecker | When a thief tries stolen values against your service, a decoy value raises an alarm as it arrives. With 10 keys, the first try is caught 90% of the time. | [docs/HONEYCHECK.en.md](docs/HONEYCHECK.en.md) |
| Vault | The data server holds only a bundle that cannot be opened there. A separate vault opens one row at a time. When a break-in is suspected, it hands out plausible fakes instead of refusing. | [docs/VAULT.en.md](docs/VAULT.en.md) |
| Login gate | Each account stores the real password mixed with decoy passwords. A login with a decoy password signals that the password store was stolen, so the gate opens a decoy session with synthetic data and raises an alarm. Plain repeated failures lock the account as usual. | [docs/GATE.en.md](docs/GATE.en.md) |

<img src="docs/img/principle-vault.en.svg" alt="Structure diagram: the app server asks a separate vault for one row at a time, and the vault opens only that row from the bundle on the data server. An intruder who steals only the bundle cannot open it. Opening everything needs enough people who each hold a piece." width="720">

The data server holds only a bundle that cannot be opened there, and a separate vault keeps the keys and opens one row at a time. If the vault server itself is taken over, this does not stop the theft.

<img src="docs/img/principle-honey-mode.en.svg" alt="Four steps: an intruder queries, touching a fake row raises a silent alarm, after that plausible fakes keep coming instead of refusals, and when a decoy from those fakes re-enters your service you learn who received it." width="720">

When a break-in is suspected, the vault hands out plausible fakes instead of refusing. If a decoy from those fakes later re-enters your own service, the vault tells you who received it.

These are experimental implementations that carry known research ideas (chaffing and winnowing, honeywords, honey encryption) over to customer tables. A thief who cross-checks against other leaked data can still pick out real records, and none of this replaces encryption.

## Quick start

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python -m mud generate --dataset demo --rows 100000
python -m mud validate --dataset demo
python -m mud distinguish
python -m mud simulate
python -m uvicorn mud.web:app --no-access-log
```

Detailed guides are in Korean: [README](README.md), [method](docs/METHOD.md), [decoy records](docs/CANARY.md), [API](docs/API.md), [data format](docs/DATA_FORMAT.md).

## How the effect is measured

The charts below are drawn from the measurements in `results/`. Run `python scripts/build_readme_charts.py` to rebuild them.

<img src="docs/img/effect-profit.en.svg" alt="Line chart: as the share of fake records grows from 0% to 99%, the thief's average profit falls, and it drops below zero at about 68% fake." width="720">

The more fake records, the lower the thief's average profit. In this model the average profit falls below zero once about 68% of the records are fake. The amounts are made-up units from a model with assumptions, not market prices. The formula and the assumed values behind this number are worked through by hand in [the method notes](docs/METHOD.md) (Korean).

This 68% is the fake share inside the stolen copy. If you keep every real record and only add fakes, you need more than two fakes per real record to reach it. Counting the cost of making and storing the fakes changes the result (see "What it does not do" below).

<img src="docs/img/effect-probability.en.svg" alt="Line chart: the chance that the thief makes a profit falls from almost 100% to 0% as the share of fake records grows." width="720">

The same model gives the chance that the thief makes any profit. It is about 85% when half the records are fake and close to zero above 90% fake.

<img src="docs/img/effect-distinguish.en.svg" alt="Bar chart of classifier scores by test and method. Sets made with realistic ratios score near 0.5, sets with even ratios 0.78, sets with the email number-tail removed 0.90." width="720">

A bar near the 0.5 line means the classifier could not tell the sets apart. Sets made with realistic ratios (A) stay near 0.5. A classifier trained on A could not tell B apart either (0.51 to 0.52). Sets made with even ratios score 0.78, and sets with the email number-tail removed score 0.90. Every score compares one fake set with another fake set, not with real data.

<img src="docs/img/effect-regions.en.svg" alt="Bar chart for 17 regions: the share in the made records almost matches the configured target share." width="720">

One million fake records were counted by region and compared with the configured target shares. The bars (made records) and the marks (targets) almost overlap.

## Try it in your browser
Generate synthetic records, plant decoys, and check a suspected CSV for matches without installing anything.
[Open the browser tool](https://project-mud-kr.github.io/project-mud/)

## What it does not do

- It never generates a complete 13-digit resident registration number or a valid card number.
- It does not publish bulk data, plant records on third-party sites, or trace attackers. Decoys go only into systems you own or have consent to use.
- Fake people do not appear in other breaches, so an attacker who cross-checks several dumps can filter some of them out. The model and the dashboard state this limit.
- In a simulation that keeps every real record, adds fakes, and caps the cost of making and storing them, the thief's average profit stayed above zero across the costs we tried. There, mixing only lowered the profit.
- `realistic` phone numbers use an unassigned prefix (`010-1XXX`). If phone numbers stay readable in the stolen copy, a thief who knows this rule can drop the fakes for free, and no fake share brings the average profit down to zero.
- If the decoy list leaks with the data, the thief can avoid the decoys.
- Ratios for names, regions and ages are example values, not official statistics. Someone who knows the statistics can doubt records whose ratios look off.
- Amounts and ratios in the effect model depend on assumptions. They are not measured market values.
- An attacker who can check records against real data (for example through carrier or bank lookups) can tell fake records apart.
- In the simulation, the mixing setup that lowered the thief's average profit the most at the same cost almost never set off a decoy alert. Lowering the profit and noticing the leak trade off against each other.

## Security

Please report vulnerabilities privately through the repository's **Security → Report a vulnerability** page. See [SECURITY.md](SECURITY.md).

## License

Apache-2.0
