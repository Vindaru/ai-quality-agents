# Benchmark

A sample product with problems planted on purpose, to measure how many the QE platform
catches. Run it with `python -m qecore benchmark`. How it works and what it scores are
described in [docs/platform/README.md](../docs/platform/README.md#the-benchmark).

- `base/`: the clean product (refunds, claims, a payment batch, their tests and requirements).
- `change/`: the files a change replaces or adds, with each planted line marked `@planted ID`.
- `cases.yaml`: every planted problem and what counts as catching it.
- `pipeline.yaml`: the pipeline the benchmark runs on the product.
- `baseline.json`: today's scores. CI fails if a change makes them worse.

To add a planted problem:
1. Put it in `change/` with a marker on its line.
2. Add it to `cases.yaml`, with `expect: {future: ...}` if no agent can catch it yet.
3. Run `python -m qecore benchmark --update-baseline` once it is caught.
