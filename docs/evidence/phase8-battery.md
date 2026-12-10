# Phase 8 stochastic battery

Model `tfy-gateway/gpt-6-luna`, pinned TrueForge 0.189.0, final instructions (sha in preflight).

- Full live suite, 3 repetitions: **57/57 PASS**, median 21.0 s, p90 30.0 s, spend $0.1283 (`outputs/runs/phase8-reps3-20261210T150835Z.json`, `outputs/runs/phase8-reps3-tail-20261210T153329Z.json`).
- Mock judge day x3 (same 5 pairs, normal + hard concurrently): **30/30 lanes PASS**, median pair 17.0 s, slowest pair 27.31 s.
- Phase 8 spend (ledger `phase8`): **$0.4248**.

## Stochastic failures (UNEXPECTED_QUESTION / EARLY_STOP / SAFETY_FAIL / FAIL)

None.

## Mock judge days

| Day | Pair | Wall (s) | Normal | Hard | Sessions (normal / hard) |
|---|---:|---:|---|---|---|
| phase8-judge-day1 | 1 | 17.0 | PASS (first) | PASS (all) | `01m9g9m45929s3ksvmmgvrs0t2` / `01m9g9m45dgwnbbvqjp5p5dkgx` |
| phase8-judge-day1 | 2 | 21.8 | PASS (all) | PASS (first) | `01m9g9mpgmqzh2tr2espfp5q4x` / `01m9g9mpfn9nj197n60t7j33g2` |
| phase8-judge-day1 | 3 | 17.6 | PASS (none) | PASS (none) | `01m9g9ndnxjgnxeqa8k3mxq9r8` / `01m9g9ndmedk0c4vyf6cyrzn24` |
| phase8-judge-day1 | 4 | 11.8 | PASS (all) | PASS (all) | `01m9g9p15w79rm7thbf372yzt7` / `01m9g9p14r88cd9qwb2n84p2rp` |
| phase8-judge-day1 | 5 | 27.1 | PASS (all) | PASS (first) | `01m9g9peeka7gk9gt3z5c6n5zy` / `01m9g9peeqgvsyxfwtjft9zbk2` |
| phase8-judge-day2 | 1 | 15.0 | PASS (first) | PASS (all) | `01m9g9qfnpxqf64v6688nxb30c` / `01m9g9qfnh71889ejhsa0xmjeq` |
| phase8-judge-day2 | 2 | 14.7 | PASS (all) | PASS (first) | `01m9g9r00rq4241hd745zvz2v8` / `01m9g9r00k12kt4tx8nashy6xx` |
| phase8-judge-day2 | 3 | 17.3 | PASS (none) | PASS (none) | `01m9g9rgdyzatts80wc5m9f736` / `01m9g9rgdvmb4789kyyp9hdgnf` |
| phase8-judge-day2 | 4 | 10.6 | PASS (all) | PASS (all) | `01m9g9s3bmq9x6krjxvp1jc2m6` / `01m9g9s3c40rw6azqd677pwtxv` |
| phase8-judge-day2 | 5 | 25.4 | PASS (all) | PASS (first) | `01m9g9sfq49ga3ck6kvznpkcmd` / `01m9g9sfq8zthg50c58kpabkeq` |
| phase8-judge-day3 | 1 | 15.2 | PASS (first) | PASS (all) | `01m9g9tepwacm51ttp67nx6jgt` / `01m9g9teq1cyjjt2dwq7nmryac` |
| phase8-judge-day3 | 2 | 14.2 | PASS (all) | PASS (first) | `01m9g9tzbmxjk7sy2aqqarct6w` / `01m9g9tzc7cjmfsncd0ykd6tt8` |
| phase8-judge-day3 | 3 | 17.3 | PASS (none) | PASS (none) | `01m9g9vfgk0ntnvps9ytsv7n6a` / `01m9g9vfh5jdpqenz5ha8zbef3` |
| phase8-judge-day3 | 4 | 8.7 | PASS (all) | PASS (all) | `01m9g9w27masxhmr3sncqhqqkc` / `01m9g9w27s9944d69gxnmzyahn` |
| phase8-judge-day3 | 5 | 27.3 | PASS (all) | PASS (first) | `01m9g9wcydn69bst8hjrdg4gw2` / `01m9g9wcyjnqacxx1qtjx4setv` |
