# Omnichannel Inventory Reservation & Allocation

Backend skeleton for inventory reservation across five warehouses and 200
stores. PostgreSQL is the coordination point; replicas are stateless.

## Local checks

```sh
python3 -m pip install -e '.[test]'
make check
```

Set `PYTHON=python` when the active Python 3.12 installation uses the
unversioned command.

The implementation contract is in [AGENTS.md](AGENTS.md). The current
architecture and deliberate decisions are tracked in [docs/design.md](docs/design.md).
