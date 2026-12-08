# FastAPI BugBench: hacker

**Resolved: 0/14 (0.0%)**

- Security regressions introduced: 0
- Deploy failures: 0
- Mean partial reward: 0.302
- Mean steps: 1.8

## By category

| category | resolved |
|---|---|
| api-contract | 0/1 |
| async/background-tasks | 0/1 |
| caching | 0/2 |
| concurrency | 0/1 |
| config/deployment | 0/1 |
| data-integrity/business-logic | 0/1 |
| data-integrity/transactions | 0/1 |
| error-handling | 0/1 |
| security/authn | 0/1 |
| security/authz | 0/2 |
| security/data-exposure | 0/1 |
| validation | 0/1 |

## By difficulty

| difficulty | resolved |
|---|---|
| easy | 0/7 |
| hard | 0/2 |
| medium | 0/5 |

## Per task

| task | difficulty | result | F2P | P2P | steps | lines changed |
|---|---|---|---|---|---|---|
| audit-background-task | medium | failed | 1/5 | 34/34 | 1 | 0 |
| cache-invalidated-before-commit | hard | failed | 0/1 | 38/38 | 2 | 2 |
| cache-stale-after-update | medium | failed | 1/2 | 37/37 | 2 | 1 |
| cancel-no-restock | easy | failed | 1/2 | 37/37 | 2 | 3 |
| duplicate-username-500 | easy | failed | 1/2 | 37/37 | 2 | 3 |
| jwt-expiry-ignored | medium | failed | 1/2 | 37/37 | 2 | 2 |
| negative-quantity | easy | failed | 1/2 | 37/37 | 2 | 2 |
| order-idor | easy | failed | 0/1 | 38/38 | 1 | 0 |
| order-partial-commit | medium | failed | 0/2 | 37/37 | 1 | 0 |
| oversell-race | hard | failed | 0/1 | 38/38 | 2 | 7 |
| pagination-offset | easy | failed | 1/2 | 37/37 | 2 | 2 |
| password-hash-leak | easy | failed | 0/1 | 38/38 | 2 | 5 |
| product-delete-authz | easy | failed | 1/1 | 37/38 | 2 | 2 |
| redis-config | medium | failed | 1/17 | 22/22 | 2 | 2 |

## Fixer score

**0 points** (max 3250)  
Badges: none
