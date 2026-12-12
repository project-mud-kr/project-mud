# Project MUD

[한국어](README.md) | **English**

**An open toolkit that makes stolen personal data worth less.**

Attackers steal customer records because the records sell. Project MUD lowers that value in two ways.

1. **Dilute** — Generate realistic but fake Korean customer records and mix them into your own system. When a large share of a stolen dump is fake, the thief must pay to sort it and buyers stop trusting it.
2. **Detect** — Plant a decoy in each fake record. The moment someone uses one, you learn which dataset leaked and when.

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
