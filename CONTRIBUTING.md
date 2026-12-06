# Contributing

## Before you open a pull request

```sh
python3 -m unittest discover -s tests
python3 scripts/check_release.py .
```

The release check is not optional. It refuses a tree that contains an address from a
private range, a tailnet hostname, an API key, a token, a database file, a personal
name, or a mention of a particular assistant tool. If it fails, fix the tree rather
than the checker.

## House rules

* Standard library only. A dependency has to earn its place on a machine that may be a
  Raspberry Pi with 1 GB of RAM.
* No telemetry, no analytics, no accounts, no calls home.
* Nothing personal in the repository: no addresses, no hostnames, no names, no
  databases, no real API keys.
* Configuration belongs in `examples/config.example.json` and the config file, never
  in the code.
* Every new behaviour gets a test.

## Style

Follow the file you are editing: type hints on public functions, docstrings that
explain *why* rather than restating the signature, comments only where the code
would otherwise be puzzling.
