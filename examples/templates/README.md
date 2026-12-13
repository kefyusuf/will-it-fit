# Probe templates

Build the synthetic image from the repository root:

```sh
docker compose -f examples/memory-import/compose.yaml build
```

- [Bulk import](bulk-import.json): send a bounded import to the service and verify the receipt after the container is replaced.
- [HTTP burst](http-burst.json): send 16 loopback requests using four workers, require every response to succeed, and verify a receipt after replacement.
- [Persistent receipt](persistent-receipt.json): write a small marker to a named volume and read it after replacement. This is a persistence-only starting point, not a capacity workload.

Run `will-it-fit run examples/templates/<name>.json` or `python3 -m will_it_fit run examples/templates/<name>.json`. Copy the benchmark, set `compose_file` relative to the copy, and replace the commands with assertions for your own test service. Run `validate` before a trial. The bundled files contain no production credentials or data.
