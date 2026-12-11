# Decision records for the deployed service

Files here are copied into the image at `/decisions`. Add the meta-spine
(`adrp pull` needs it to know which libraries to read) and any reviewed
snapshots, then run `azd deploy`. With `ADRP_PULL_EVERY` set, the service keeps
the registered libraries' records current by itself.

Until this folder holds a record, the service runs but `/readiness` reports
`no decision records to serve` and every answer is UNRESOLVED.
