# Flooded migration operations

| Metric | DABstep | tau2-bench | mini-swe-agent |
| --- | ---: | ---: | ---: |
| Total agents in cohort | 49 | 50 | 50 |
| Agents admitted | 49 | 47 | 50 |
| New agents admitted after pressure | 13 | 12 | 14 |
| Never admitted | 0 | 3 | 0 |
| Completed | 41 | 11 | 7 |
| Failed or stopped by memory guard | 0 | 0 | 14 |
| Cut off at end of run | 8 | 36 | 29 |
| Met SLO | 40 | 11 | 7 |
| Observed SLO misses | 5 | 0 | 0 |
| Cut off before SLO | 4 | 36 | 29 |
| RAM promotions (node 1 → 0) | 3 | 2 | 15 |
| RAM demotions (node 0 → 1) | 19 | 15 | 22 |
| CPU-only promotions | 0 | 0 | 0 |
| CPU-only demotions | 0 | 0 | 0 |
| Successful disk spills | 4 | 15 | 4 |
| Successful disk restores | 4 | 14 | 3 |
| Move errors | 0 | 0 | 0 |
| Spill errors | 0 | 0 | 18 |
| Restore errors | 7 | 33 | 7 |
| Placement requests without a logged result | 0 | 1 | 1 |

New agents are sessions admitted after the first pressure marker. Placement counts are actions, so a VM can count more than once.
Promotions and demotions count live moves. Restores are tracked in their own row, including restores onto a different NUMA node.
A cutoff before the deadline leaves that session’s SLO outcome unknown.
