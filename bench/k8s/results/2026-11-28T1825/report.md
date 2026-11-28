# FastAPI + MongoDB on Kubernetes

- Date: 2026-11-28T18:25:52, repository 268982d-dirty
- Mix: read 40, comment 35, profile 15, document 10; 35 s per rate, 2 round(s), medians over rounds
- Client: RTT 50 ms (jitter 0 ms), uplink 20mbit per connection; MongoDB RTT 1 ms
- App: 2 pods × 1 CPU (CFS limit), uvicorn + uvloop + httptools, 1 process per pod

## Throughput and CPU

| Rate (req/s) | Parser | Achieved | Failed | Dropped | App CPU (ms/req) | App CPU (cores) | Throttled periods | MongoDB CPU (ms/req) | p50 (ms) | p99 (ms) |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 500 | python-multipart | 497.7 | 0.00% | 82 | 3.30 | 1.64 | 18.5% | 0.77 | 61.7 | 1450.6 |
| 500 | kirimi | 498.6 | 0.00% | 50 | 3.22 | 1.60 | 15.6% | 0.73 | 57.3 | 1347.9 |
| 500 | kirimi-streaming | 497.2 | 0.00% | 99 | 2.11 | 1.05 | 0.0% | 0.68 | 54.9 | 1454.5 |
| 800 | python-multipart | 736.9 | 0.00% | 2208 | 2.66 | 1.96 | 61.0% | 0.95 | 756.3 | 5592.3 |
| 800 | kirimi | 773.5 | 0.00% | 930 | 2.55 | 1.97 | 61.1% | 0.91 | 494.1 | 3539.4 |
| 800 | kirimi-streaming | 793.5 | 0.00% | 229 | 2.14 | 1.70 | 0.6% | 0.87 | 135.6 | 1902.2 |

## Latency by request type

Total time (sending the body included) and time to first byte after the
body was sent (`waiting`), in ms.

| Rate | Parser | read p50 | read p99 | read wait p99 | comment p50 | comment p99 | comment wait p99 | profile p50 | profile p99 | profile wait p99 | document p50 | document p99 | document wait p99 |
|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 500 | python-multipart | 55.6 | 473.1 | 473.0 | 60.7 | 677.1 | 677.1 | 187.7 | 951.9 | 935.8 | 398.8 | 4169.0 | 1722.4 |
| 500 | kirimi | 54.3 | 366.0 | 365.9 | 56.6 | 609.6 | 609.5 | 177.5 | 889.2 | 886.7 | 364.9 | 4137.5 | 1561.8 |
| 500 | kirimi-streaming | 53.4 | 545.1 | 545.1 | 55.1 | 882.5 | 882.4 | 168.1 | 1091.8 | 1082.8 | 361.3 | 4122.2 | 1669.0 |
| 800 | python-multipart | 542.5 | 4249.8 | 4249.6 | 711.7 | 4286.6 | 4286.5 | 947.5 | 4716.2 | 4699.1 | 1532.4 | 9583.2 | 8032.9 |
| 800 | kirimi | 343.4 | 2424.0 | 2423.9 | 461.0 | 2536.8 | 2536.7 | 709.3 | 2754.6 | 2754.5 | 1132.2 | 6901.4 | 5123.3 |
| 800 | kirimi-streaming | 85.9 | 1158.4 | 1158.3 | 129.8 | 1314.1 | 1314.1 | 234.6 | 1584.3 | 1568.5 | 533.7 | 4827.2 | 2708.3 |

## Network checks

- TCP connect time at 5 req/s, new connection per request (= client RTT): 50.5 ms (set: 50 ms)
