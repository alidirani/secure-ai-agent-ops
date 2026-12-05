---
name: aws-cost-daily
description: "AWS spend: yesterday's total, top services, biggest movers"
gate: READ
---

# aws-cost-daily · read-only

Pull the latest complete day of AWS spend and the biggest changes, and write a short report. Cost Explorer only reads; each API call costs $0.01.

## When run from a schedule

Do the reads inline and return the finished report as the job's final answer. Don't hand the work to a background sub-task: the scheduler can mark the job done before the sub-task returns, and the report is lost.

## How

1. Dates in UTC from the clock: `end` = today, `start` = two days ago.
2. ```bash
   aws ce get-cost-and-usage --time-period Start=<start>,End=<end> \
     --granularity DAILY --metrics UnblendedCost \
     --group-by Type=DIMENSION,Key=SERVICE --output json
   ```
   Follow every `NextPageToken`, and merge groups for the same date across pages before summing.
3. For each service, the change between the last two days. Sort by spend.
4. Report: the latest day's total and its change, the top 5 services, the top 5 movers (↑/↓), rounded to cents. If Cost Explorer returns nothing, say so; never invent numbers.

## Deeper month-over-month questions

- Compare the last complete month with the three before, and month-to-date with the same days last month, separately.
- Tax for a closed month can land in its first days and make month-to-date look like a drop. Separate it out.
- Savings Plan covered usage and its negation cancel out in unblended cost; check amortized cost before blaming workload growth.
- Drill into the leading service by usage type, then by day. Usage types and operations overlap; don't add them up.
- Keep raw responses internal. The shared report has no account IDs, ARNs, IPs or private resource names.
