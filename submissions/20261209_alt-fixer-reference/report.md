# FastAPI BugBench: alt-fixer

**Resolved: 14/14 (100.0%)**

- Security regressions introduced: 0
- Deploy failures: 0
- Mean partial reward: 1.000
- Mean steps: 2.0

## By category

| category | resolved |
|---|---|
| api-contract | 1/1 |
| async/background-tasks | 1/1 |
| caching | 2/2 |
| concurrency | 1/1 |
| config/deployment | 1/1 |
| data-integrity/business-logic | 1/1 |
| data-integrity/transactions | 1/1 |
| error-handling | 1/1 |
| security/authn | 1/1 |
| security/authz | 2/2 |
| security/data-exposure | 1/1 |
| validation | 1/1 |

## By difficulty

| difficulty | resolved |
|---|---|
| easy | 7/7 |
| hard | 2/2 |
| medium | 5/5 |

## Per task

| task | difficulty | result | F2P | P2P | steps | lines changed |
|---|---|---|---|---|---|---|
| audit-background-task | medium | resolved | 5/5 | 34/34 | 2 | 2 |
| cache-invalidated-before-commit | hard | resolved | 1/1 | 38/38 | 2 | 1 |
| cache-stale-after-update | medium | resolved | 2/2 | 37/37 | 2 | 1 |
| cancel-no-restock | easy | resolved | 2/2 | 37/37 | 2 | 6 |
| duplicate-username-500 | easy | resolved | 2/2 | 37/37 | 2 | 6 |
| jwt-expiry-ignored | medium | resolved | 2/2 | 37/37 | 2 | 2 |
| negative-quantity | easy | resolved | 2/2 | 37/37 | 2 | 2 |
| order-idor | easy | resolved | 1/1 | 38/38 | 2 | 2 |
| order-partial-commit | medium | resolved | 2/2 | 37/37 | 2 | 1 |
| oversell-race | hard | resolved | 1/1 | 38/38 | 2 | 2 |
| pagination-offset | easy | resolved | 2/2 | 37/37 | 2 | 2 |
| password-hash-leak | easy | resolved | 1/1 | 38/38 | 2 | 1 |
| product-delete-authz | easy | resolved | 1/1 | 38/38 | 2 | 2 |
| redis-config | medium | resolved | 17/17 | 22/22 | 2 | 2 |

## Fixer score

**3233 points** (max 3250)  
Badges: Gatekeeper, Race Tamer, Ledger Keeper, Cache Whisperer, Ops Medic, Async Wrangler, Contract Keeper, Full Clear, Do No Harm, Surgeon, Speedrunner
