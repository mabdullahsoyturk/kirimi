# FastAPI + MongoDB on Kubernetes

- Date: 2026-11-28T18:05:08, repository dd0367c-dirty
- Mix: read 40, comment 35, profile 15, document 10; 50 s per rate, 2 round(s), medians over rounds
- Client: RTT 50 ms (jitter 0 ms), uplink 20mbit per connection; MongoDB RTT 1 ms
- App: 2 pods × 1 CPU (CFS limit), uvicorn + uvloop + httptools, 1 process per pod

## Throughput and CPU

| Rate (req/s) | Parser | Achieved | Failed | Dropped | App CPU (ms/req) | App CPU (cores) | Throttled periods | MongoDB CPU (ms/req) | p50 (ms) | p99 (ms) |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 500 | python-multipart | 499.2 | 0.00% | 40 | 3.34 | 1.67 | 19.6% | 0.82 | 60.5 | 1471.8 |
| 500 | kirimi | 499.1 | 0.00% | 46 | 3.17 | 1.58 | 14.8% | 0.80 | 58.1 | 1454.1 |
| 800 | python-multipart | 738.1 | 0.00% | 3095 | 2.69 | 1.99 | 68.4% | 1.00 | 755.1 | 6015.1 |
| 800 | kirimi | 754.2 | 0.00% | 2288 | 2.60 | 1.96 | 67.4% | 1.02 | 545.2 | 4505.1 |

## Latency by request type

Total time (sending the body included) and time to first byte after the
body was sent (`waiting`), in ms.

| Rate | Parser | read p50 | read p99 | read wait p99 | comment p50 | comment p99 | comment wait p99 | profile p50 | profile p99 | profile wait p99 | document p50 | document p99 | document wait p99 |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 500 | python-multipart | 55.2 | 467.1 | 467.0 | 59.0 | 974.5 | 974.5 | 184.3 | 1288.4 | 1282.7 | 398.6 | 4123.9 | 1986.5 |
| 500 | kirimi | 54.4 | 490.4 | 490.4 | 57.2 | 969.2 | 969.1 | 183.6 | 1316.5 | 1307.4 | 390.7 | 4117.3 | 1965.6 |
| 800 | python-multipart | 557.8 | 4652.8 | 4652.7 | 699.0 | 4740.8 | 4740.8 | 933.2 | 4839.0 | 4831.3 | 1560.4 | 10330.7 | 8975.1 |
| 800 | kirimi | 408.4 | 3454.1 | 3454.0 | 519.8 | 3723.9 | 3723.9 | 742.9 | 3889.6 | 3888.9 | 1250.9 | 7809.4 | 6418.6 |

## Network checks

- TCP connect time: not measured in this run (the probe was added afterwards; 50.4 ms in a separate probe with the same settings)
