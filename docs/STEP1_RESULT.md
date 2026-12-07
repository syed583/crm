# Step 1 result: MT5 Manager API connection

This file is written by `python -m mt5_probe` on every run. Do not edit by hand.

- Last run (UTC): 2026-12-07T13:01:32Z
- Status: **VERIFIED**
- Probe version: 0.1.0

## Integration route

The probe uses the official MetaQuotes **MT5 Manager API for Python** (pip package `mt5manager`, imports as `MT5Manager`). It ships the MetaQuotes `MT5APIManager64.dll`, so no separate C++ or .NET SDK is needed. It is Windows only and needs a *manager* login on the broker's MT5 server. The `MetaTrader5` pip package is a different thing: it drives a desktop terminal with a *client* login and cannot list groups or other accounts.

## Environment on the build machine

- Python: 3.14.4 on Windows 11
- `mt5manager`: installed, version 5.0.6180
- Environment variables: all required variables set (values not recorded here)

## What the server returned

- Server time: 1796655634
- Groups: 243
- Accounts (all groups): 342

| Group | Currency | Accounts | Sampled | Balance total | Equity total | Open positions |
|---|---|---:|---:|---:|---:|---:|
| `real\stgmu\b2c\classic-usd` | USD | 25 | 25 | 207.96 | 60.33 | 5 |
| `coverage\pxm` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\stgmu\b2c\10xPrimeX10-copy` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\B\std` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\B\std_Hedge` | USD | 3 | 3 | -336.33 | 13.67 | 0 |
| `real\B\VR\std_Hedge` | USD | 1 | 1 | -0.87 | 1.28 | 0 |
| `real\B\VR\Classic_Hedge` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\B\VR\Pro_Hedge` | USD | 1 | 1 | 91.65 | 91.65 | 0 |
| `real\B\VR\Prime_Hedge` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\B\VR\Ecn_Hedge` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\B\CC\1` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\B\Std\STG` | USD | 1 | 1 | 294.58 | 1,294.58 | 0 |
| `real\B\RS\STG` | USD | 5 | 5 | 0.00 | 0.00 | 0 |
| `real\B\Pre\STG` | USD | 5 | 5 | 10.00 | 10.00 | 0 |
| `real\B\Std\STG - 30000` | USD | 11 | 11 | -1,750.19 | 8,273.07 | 4 |
| `real\B\std_Hedge+15` | USD | 2 | 2 | 0.00 | 0.00 | 0 |
| `real\B\Std\Spot` | USD | 2 | 2 | -21,897.88 | 18,082.68 | 4 |
| `real\B\Std\STG_Hedge` | USD | 2 | 2 | -714.60 | 1,285.40 | 0 |
| `real\B\std_Raw` | USD | 1 | 1 | -128.27 | 871.73 | 0 |
| `real\MX\MX-B\MX-PRM-USD-B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\MX\MX-B\MX-STD-USD-B` | USD | 1 | 1 | -4,940.08 | 59.92 | 0 |
| `real\MX\MX-B\MX-RAW-USD-B` | USD | 1 | 1 | -62.84 | 437.16 | 0 |
| `real\MX\MX-A\MX-PRM-USD-A` | USD | 12 | 12 | 0.00 | 0.00 | 0 |
| `real\MX\MX-A\MX-STD-USD-A` | USD | 1 | 1 | 2,983.09 | 2,622.53 | 2 |
| `real\MX\MX-A\MX-RAW-USD-A` | USD | 7 | 7 | 85.38 | 85.38 | 0 |
| `real\MX\MX-10A90B\MX-PRM-USD-10A90B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\MX\MX-10A90B\MX-STD-USD-10A90B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\MX\MX-10A90B\MX-RAW-USD-10A90B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\MX\MX-30A70B\MX-PRM-USD-30A70B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\MX\MX-30A70B\MX-STD-USD-30A70B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\MX\MX-30A70B\MX-RAW-USD-30A70B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\MX\MX-50A50B\MX-PRM-USD-50A50B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\MX\MX-50A50B\MX-STD-USD-50A50B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\MX\MX-50A50B\MX-RAW-USD-50A50B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\MX\MX-90A10B\MX-RAW-USD-90A10B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\MX\MX-90A10B\MX-STD-USD-90A10B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\MX\MX-90A10B\MX-PRM-USD-90A10B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\MX\MX-10A90B\MX-30-USD-10A90B` | USD | 5 | 5 | 2,536.58 | 39,715.26 | 7 |
| `real\MX\MX-A\MX-STD-NETT-USD-A` | USD | 17 | 17 | 0.14 | 0.14 | 0 |
| `real\MX\MX-A\MX-STD-NETT-USD-A-SF` | USD | 1 | 1 | 0.00 | 0.00 | 0 |
| `real\MX\SPOT-100A-FUTURE-80A-USD` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\MX\S\MX-B\MX-OR-USD-B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\MX\S\MX-B\MX-BK-USD-B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\MX\S\MX-B\MX-RD-USD-B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\MX\S\MX-A\MX-OR-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\MX\S\MX-A\MX-BK-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\MX\S\MX-A\MX-RD-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\MX\MX-10A90B\MX-STD-USD-10A90B-NT-CME-Fut` | USD | 1 | 1 | 53.46 | 53.46 | 0 |
| `real\SG\SG-B\SG-PRM-USD-B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SG\SG-B\SG-STD-USD-B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SG\SG-B\SG-RAW-USD-B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SG\SG-A\SG-PRM-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SG\SG-A\SG-STD-USD-A` | USD | 1 | 1 | 0.04 | 0.04 | 0 |
| `real\SG\SG-A\SG-RAW-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SG\SG-10A90B\SG-PRM-USD-10A90B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SG\SG-10A90B\SG-STD-USD-10A90B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SG\SG-10A90B\SG-RAW-USD-10A90B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SG\SG-30A70B\SG-PRM-USD-30A70B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SG\SG-30A70B\SG-STD-USD-30A70B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SG\SG-30A70B\SG-RAW-USD-30A70B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SG\SG-50A50B\SG-PRM-USD-50A50B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SG\SG-50A50B\SG-STD-USD-50A50B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SG\SG-50A50B\SG-RAW-USD-50A50B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SG\SG-90A10B\SG-RAW-USD-90A10B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SG\SG-90A10B\SG-STD-USD-90A10B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SG\SG-90A10B\SG-PRM-USD-90A10B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\BB\BB-B\BB-PRM-USD-B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\BB\BB-B\BB-STD-USD-B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\BB\BB-B\BB-RAW-USD-B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\BB\BB-A\BB-PRM-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\BB\BB-A\BB-STD-USD-A` | USD | 4 | 4 | 4,000.26 | 4,108.24 | 7 |
| `real\BB\BB-A\BB-RAW-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\BB\BB-10A90B\BB-PRM-USD-10A90B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\BB\BB-10A90B\BB-STD-USD-10A90B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\BB\BB-10A90B\BB-RAW-USD-10A90B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\BB\BB-30A70B\BB-PRM-USD-30A70B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\BB\BB-30A70B\BB-STD-USD-30A70B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\BB\BB-30A70B\BB-RAW-USD-30A70B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\BB\BB-50A50B\BB-PRM-USD-50A50B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\BB\BB-50A50B\BB-STD-USD-50A50B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\BB\BB-50A50B\BB-RAW-USD-50A50B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\BB\BB-90A10B\BB-PRM-USD-90A10B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\BB\BB-90A10B\BB-STD-USD-90A10B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\BB\BB-90A10B\BB-RAW-USD-90A10B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SG\S\SG-B\SG-OR-USD-B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SG\S\SG-B\SG-BK-USD-B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SG\S\SG-B\SG-RD-USD-B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SG\S\SG-A\SG-OR-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SG\S\SG-A\SG-BK-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SG\S\SG-A\SG-RD-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\BB\S\BB-B\BB-OR-USD-B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\BB\S\BB-B\BB-BK-USD-B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\BB\S\BB-B\BB-RD-USD-B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\BB\S\BB-A\BB-OR-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\BB\S\BB-A\BB-BK-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\BB\S\BB-A\BB-RD-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\B\Std\STG_test` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\MX\MX-B\MX-STD-NETT-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\B\Std\STG-HG-USD` | USD | 1 | 1 | 1,688.86 | 31,688.86 | 0 |
| `real\MX\AMPM\MX-AMPM-USD-B` | USD | 3 | 3 | -157.30 | 9,842.70 | 0 |
| `real\MX\SYN-A\MX-SYN-USD-A` | USD | 1 | 1 | 0.00 | 50,000.00 | 0 |
| `real\MX\SYN-B\MX-SYN-USD-B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\VG\VG-B\VG-PRM-USD-B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\VG\VG-B\VG-STD-USD-B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\VG\VG-B\VG-RAW-USD-B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\VG\VG-A\VG-PRM-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\VG\VG-A\VG-STD-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\VG\VG-A\VG-RAW-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\VG\VG-10A90B\VG-PRM-USD-10A90B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\VG\VG-10A90B\VG-STD-USD-10A90B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\VG\VG-10A90B\VG-RAW-USD-10A90B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\VG\VG-30A70B\VG-PRM-USD-30A70B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\VG\VG-30A70B\VG-STD-USD-30A70B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\VG\VG-30A70B\VG-RAW-USD-30A70B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\VG\VG-50A50B\VG-PRM-USD-50A50B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\VG\VG-50A50B\VG-STD-USD-50A50B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\VG\VG-50A50B\VG-RAW-USD-50A50B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\VG\VG-90A10B\VG-STD-USD-90A10B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\VG\VG-90A10B\VG-RAW-USD-90A10B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\VG\VG-90A10B\VG-PRM-USD-90A10B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\VG\S\VG-B\VG-OR-USD-B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\VG\S\VG-B\VG-BK-USD-B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\VG\S\VG-B\VG-RD-USD-B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\VG\S\VG-A\VG-OR-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\VG\S\VG-A\VG-BK-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\VG\S\VG-A\VG-RD-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\MX\MX-A\MX10-NETT-USD-A` | USD | 1 | 1 | 0.00 | 5,000.00 | 0 |
| `real\MX\MX-A\MX-5xPrimeXMCOPY-2S15C-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\MX\MX-10A90B\MX-30-USD-10A90B-CME` | USD | 12 | 12 | 0.00 | 45,000.00 | 0 |
| `real\MX\MX-A\MX-10-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\MX\MX-A\MX-10-NETT-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\BB\BB-A\BB-NOONPATEL-35-USD-A` | USD | 2 | 2 | 518.14 | 518.14 | 0 |
| `real\SG\SG-A\SG-10-NETT-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\BB\BB-65A35B\BB-RAW-USD-65A35B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\BB\BB-60A40B\BB-RAW-USD-60A40B` | USD | 1 | 1 | 21,363.80 | 18,389.80 | 2 |
| `real\MX\MX-B\MX-CME-USD-B` | USD | 1 | 1 | 476.91 | 10,476.91 | 0 |
| `real\BB\BB-A\BB-SpotFuture-RAW-USD-A` | USD | 2 | 2 | 0.00 | 25,000.00 | 0 |
| `real\SC\SC-B\SC-PRM-USD-B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SC\SC-B\SC-RAW-USD-B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SC\SC-B\SC-STD-USD-B` | USD | 4 | 4 | 1,420.85 | 1,436.41 | 2 |
| `real\SC\SC-A\SC-PRM-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SC\SC-A\SC-RAW-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SC\SC-A\SC-STD-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SC\SC-10A90B\SC-PRM-USD-10A90B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SC\SC-10A90B\SC-STD-USD-10A90B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SC\SC-10A90B\SC-RAW-USD-10A90B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SC\SC-30A70B\SC-PRM-USD-30A70B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SC\SC-30A70B\SC-RAW-USD-30A70B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SC\SC-30A70B\SC-STD-USD-30A70B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SC\SC-50A50B\SC-PRM-USD-50A50B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SC\SC-50A50B\SC-STD-USD-50A50B` | USD | 1 | 1 | 8,359.50 | 8,359.50 | 0 |
| `real\SC\SC-50A50B\SC-RAW-USD-50A50B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SC\SC-90A10B\SC-STD-USD-90A10B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SC\SC-90A10B\SC-RAW-USD-90A10B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SC\SC-90A10B\SC-PRM-USD-90A10B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SC\S\SC-B\SC-RD-USD-B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SC\S\SC-B\SC-OR-USD-B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SC\S\SC-B\SC-BK-USD-B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SC\S\SC-A\SC-RD-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SC\S\SC-A\SC-OR-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SC\S\SC-A\SC-BK-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\AG\AG-B\AG-PRM-USD-B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\AG\AG-B\AG-STD-USD-B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\AG\AG-B\AG-RAW-USD-B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\AG\AG-A\AG-PRM-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\AG\AG-A\AG-STD-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\AG\AG-A\AG-RAW-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\AG\AG-10A90B\AG-PRM-USD-10A90B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\AG\AG-10A90B\AG-STD-USD-10A90B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\AG\AG-10A90B\AG-RAW-USD-10A90B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\AG\AG-30A70B\AG-PRM-USD-30A70B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\AG\AG-30A70B\AG-STD-USD-30A70B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\AG\AG-30A70B\AG-RAW-USD-30A70B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\AG\AG-50A50B\AG-PRM-USD-50A50B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\AG\AG-50A50B\AG-STD-USD-50A50B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\AG\AG-50A50B\AG-RAW-USD-50A50B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\AG\AG-90A10B\AG-RAW-USD-90A10B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\AG\AG-90A10B\AG-STD-USD-90A10B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\AG\AG-90A10B\AG-PRM-USD-90A10B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\AG\S\AG-B\AG-OR-USD-B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\AG\S\AG-B\AG-BK-USD-B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\AG\S\AG-B\AG-RD-USD-B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\AG\S\AG-A\AG-OR-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\AG\S\AG-A\AG-BK-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\AG\S\AG-A\AG-RD-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\BB\BB-A\BB-35S-USD-A` | USD | 1 | 1 | 0.00 | 0.00 | 0 |
| `real\SG\SG-20A80B\SG-50-USD-20A80B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\BB\BB-A\BB-SYED-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\BB\BB-20A80B\BB-50-USD-20A80B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\BB\BB-10A90B\BB-50-USD-10A90B` | USD | 5 | 5 | 0.00 | 5,000.00 | 0 |
| `real\B\VR\Pro_Hedge-Lev 500` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\STG-CNT\STG-CNT-RAW-USD-A` | CNT | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\STG-CNT\STG-CNT-RAW-USD-B` | CNT | 1 | 1 | 10,000.00 | 10,000.00 | 0 |
| `real\SC\SC-A\SC-STGMU-B2C-10xACCELERATOR-COPY-USD-A` | USD | 9 | 9 | 14.54 | 126.14 | 0 |
| `real\SC\SC-A\SC-STGMU-B2C-10xPRIMEX10-COPY-USD-A` | USD | 5 | 5 | 57,786.53 | 963,564.07 | 10 |
| `real\SC\SC-A\SC-STGMU-B2C-5xPRIMEXN-COPY-USD-A` | USD | 11 | 11 | 0.00 | 0.00 | 0 |
| `real\SC\SC-A\SC-STGMU-B2C-AGT-COPY-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SC\SC-A\SC-10xMumin-USD-A` | USD | 5 | 5 | 9,781.04 | 98,215.98 | 1 |
| `real\SC\SC-A\SC-STGMU-B2C-PAMM-AGT-COPY-USD-A` | USD | 4 | 4 | 267.10 | 283.84 | 0 |
| `real\MX\MX-10A90B\MX-VR-STD-HEDGE-USD-10A90B` | USD | 6 | 6 | 56.10 | 556.10 | 0 |
| `real\MX\MX-10A90B\MX-VR-CLASSIC-HEDGE-USD-10A90B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\MX\MX-10A90B\MX-VR-PRO-HEDGE-USD-10A90B` | USD | 57 | 50 | 5,011.42 | 5,034.58 | 1 |
| `real\MX\MX-10A90B\MX-VR-PRIME-HEDGE-USD-10A90B` | USD | 3 | 3 | 122.40 | 122.40 | 0 |
| `real\MX\MX-10A90B\MX-VR-ECN-HEDGE-USD-10A90B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\MX\MX-A\MX-SYED-USD-A` | USD | 1 | 1 | -959.28 | 39,022.72 | 0 |
| `real\MX\MX-A\MX-HDXB-USD-A` | USD | 1 | 1 | -702.09 | 4,297.91 | 0 |
| `real\SC\SC-A\SC-STGMU-B2C-10xSTANDARD-COPY-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SC\SC-A\SC-STGMU-B2C-10xPRIME-COPY-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SC\SC-A\SC-STGMU-B2C-10xPRIMEX-COPY-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\MX\MX-A\MX-FB-15-USD-A` | USD | 2 | 2 | -75.00 | 254,721.04 | 2 |
| `real\SC\SC-A\SC-10-NETT-USD-A` | USD | 3 | 3 | -2,355.74 | 87,644.26 | 0 |
| `real\BB\BB-85A15B\BB-SYED-USD-85A15B` | USD | 1 | 1 | -102.00 | 29,898.00 | 0 |
| `real\VG\VG-A\VG-RAW-15-USD-A` | USD | 3 | 3 | 0.00 | 0.00 | 0 |
| `real\MX\MX-A\MX-STD-TEST-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SN\SN-B\SN-PRM-USD-B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SN\SN-B\SN-RAW-USD-B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SN\SN-B\SN-STD-USD-B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SN\SN-A\SN-PRM-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\SN\SN-A\SN-RAW-USD-A` | USD | 1 | 1 | -0.05 | 9,988.94 | 1 |
| `real\SN\SN-A\SN-STD-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\VG\VG-A\VG-STD-DNL-USD-A` | USD | 1 | 1 | -230.00 | 130,609.00 | 21 |
| `real\SN\SN-A\SN-STD-GN-USD-A` | USD | 1 | 1 | 0.00 | 0.00 | 0 |
| `real\SN\SN-B\SN-STD-GN-USD-B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\MX\S\MX-A\MX-STD-NETT-GN-USD-A` | USD | 1 | 1 | 100.33 | 100.33 | 0 |
| `real\SC\SC-A\SC-CRYPTO-DNL-USD-A` | USD | 1 | 1 | 0.00 | 0.00 | 0 |
| `real\MX\MX-A\MX-PC103-USD-A` | USD | 1 | 1 | 0.00 | 0.00 | 0 |
| `real\SN\SN-A\SN-INDICES-USD-A` | USD | 1 | 1 | 0.00 | 254,073.00 | 8 |
| `real\SN\SN-B\SN-INDICES-USD-B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\MX\MX-S-10A90B\MX-VR-PRO-HEDGE-USD-10A90B` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\BB\BB-75A25B\BB-SYED-USD-75A25B` | USD | 1 | 1 | 636.10 | 20,665.60 | 1 |
| `real\SC\SC-A\SC-SPOT-FUTURE-USD-A` | USD | 1 | 1 | 396.40 | 30,396.40 | 0 |
| `real\MX\S\MX-A\MX-VR-PRO-HEDGE-USD-A` | USD | 1 | 1 | 0.73 | 0.73 | 0 |
| `real\SG\SG-A\SG-FUTURES-USD-A` | USD | 2 | 2 | 0.00 | 100.00 | 0 |
| `real\MX\MX-A\MX-Spot-NETT-USD-A` | USD | 1 | 1 | -48.50 | 81,687.56 | 1 |
| `real\MX\MX-A\MX-Spot-NETT-60sp-USD-A` | USD | 1 | 1 | 0.00 | 100.00 | 0 |
| `real\BB\BB-S-10A90B\BB-30-USD-10A90B` | USD | 1 | 1 | 0.00 | 0.00 | 0 |
| `real\GW\T4B-Coverage-B` | USD | 1 | 1 | 10,000.22 | 10,000.22 | 0 |
| `real\B\Std\STG_NETT` | USD | 66 | 50 | -5,665.80 | 64,334.20 | 0 |
| `real\AG\AG-A\AG-SPOT&FUTURES-3D-USD-A` | USD | 0 | 0 | 0.00 | 0.00 | 0 |
| `real\VG\VG-90A10B\VG-GOLDY-USD-90A10B` | USD | 1 | 1 | 0.00 | 50,000.00 | 0 |
| `real\MX\MX-A\MX-FAIZAL-USD-A` | USD | 1 | 1 | 0.00 | 100.00 | 0 |
| `real\SC\SC-A\SC-CRYPTO-USD-A` | USD | 1 | 1 | 0.00 | 0.00 | 0 |
| `demo\CRM\STG-Demo` | USD | 0 | 0 | 0.00 | 0.00 | 0 |

Balance and equity totals cover the sampled accounts only (`MT5_PROBE_MAX_ACCOUNTS_PER_GROUP`, default 50).

**Check against PRD 5C (accounts are always USD):** these groups are not USD: `real\STG-CNT\STG-CNT-RAW-USD-A`, `real\STG-CNT\STG-CNT-RAW-USD-B`

## Field names returned by the server

- **group** (44): `AuthMode`, `AuthOTPMode`, `AuthPasswordMin`, `Company`, `CompanyCatalog`, `CompanyDepositPage`, `CompanyEmail`, `CompanyPage`, `CompanySupportEmail`, `CompanySupportPage`, `CompanyWithdrawalPage`, `Currency`, `CurrencyDigits`, `DemoDeposit`, `DemoInactivityPeriod`, `DemoLeverage`, `Group`, `LimitHistory`, `LimitOrders`, `LimitPositions`, `LimitSymbols`, `MailMode`, `MarginCall`, `MarginFlags`, `MarginFloatingLeverage`, `MarginFreeMode`, `MarginFreeProfitMode`, `MarginMode`, `MarginSOMode`, `MarginStopOut`, `NewsCategory`, `NewsMode`, `PermissionsFlags`, `ReportsEmail`, `ReportsFlags`, `ReportsMode`, `ReportsSMTP`, `ReportsSMTPLogin`, `ReportsSMTPPass`, `Server`, `TradeFlags`, `TradeInterestrate`, `TradeTransferMode`, `TradeVirtualCredit`
- **user** (48): `Account`, `Address`, `Agent`, `Balance`, `BalancePrevDay`, `BalancePrevMonth`, `CertSerialNumber`, `City`, `ClientID`, `Color`, `Comment`, `CommissionAgentDaily`, `CommissionAgentMonthly`, `CommissionDaily`, `CommissionMonthly`, `Company`, `Country`, `Credit`, `EMail`, `EquityPrevDay`, `EquityPrevMonth`, `FirstName`, `Group`, `ID`, `InterestRate`, `Language`, `LastAccess`, `LastIP`, `LastName`, `LastPassChange`, `LeadCampaign`, `LeadSource`, `Leverage`, `LimitOrders`, `LimitPositionsValue`, `Login`, `MQID`, `MiddleName`, `Name`, `OTPSecret`, `Phone`, `PhonePassword`, `Registration`, `Rights`, `State`, `Status`, `VisitorID`, `ZIPCode`
- **account** (24): `Assets`, `Balance`, `BlockedCommission`, `BlockedProfit`, `Credit`, `CurrencyDigits`, `Equity`, `Floating`, `Liabilities`, `Login`, `Margin`, `MarginFree`, `MarginInitial`, `MarginLevel`, `MarginLeverage`, `MarginMaintenance`, `ObsoleteValue`, `Profit`, `SOActivation`, `SOEquity`, `SOLevel`, `SOMargin`, `SOTime`, `Storage`
- **position** (36): `Action`, `ActionGateway`, `ActivationFlags`, `ActivationMode`, `ActivationPrice`, `ActivationTime`, `Comment`, `ContractSize`, `Dealer`, `Digits`, `DigitsCurrency`, `ExpertID`, `ExpertPositionID`, `ExternalID`, `Login`, `ModificationFlags`, `ObsoleteValue`, `Position`, `PriceCurrent`, `PriceGateway`, `PriceOpen`, `PriceSL`, `PriceTP`, `Profit`, `RateMargin`, `RateProfit`, `Reason`, `Storage`, `Symbol`, `TimeCreate`, `TimeCreateMsc`, `TimeUpdate`, `TimeUpdateMsc`, `Volume`, `VolumeExt`, `VolumeGatewayExt`

## Read-only guarantee

Only these Manager API methods were called: `Connect`, `TimeServer`, `NetworkServer`, `GroupRequestArray`, `UserRequestByGroup`, `UserAccountRequestByLogins`, `PositionRequestByGroup`, `Disconnect`.
No create, update or delete method was used.

## Next step

The group list in `mt5_groups_verified.json` now drives the group mapping in PRD section 5B. Build step 1 has passed; account creation, KYC and the client view can start.
