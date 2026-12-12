# Project MUD

[한국어](README.md) | **English**

**An open toolkit that makes stolen personal data worth less.**

Attackers steal customer records because the records sell. Project MUD lowers that value in two ways.

1. **Dilute** — Generate realistic but fake Korean customer records and mix them into your own system. When a large share of a stolen dump is fake, the thief must pay to sort it and buyers stop trusting it.
2. **Detect** — Plant a decoy in each fake record. The moment someone uses one, you learn which dataset leaked and when.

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

## Security

Please report vulnerabilities privately through the repository's **Security → Report a vulnerability** page. See [SECURITY.md](SECURITY.md).

## License

Apache-2.0
