# FastAPI BugBench: groq-oncall

**Resolved: 2/14 (14.3%)**

- Security regressions introduced: 0
- Deploy failures: 0
- Mean partial reward: 0.147
- Mean steps: 3.1

- Tokens: 137,287 in (+0 cache read), 8,826 out

## By category

| category | resolved |
|---|---|
| api-contract | 0/1 |
| async/background-tasks | 1/1 |
| caching | 1/2 |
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
| hard | 1/2 |
| medium | 1/5 |

## Per task

| task | difficulty | result | F2P | P2P | steps | lines changed |
|---|---|---|---|---|---|---|
| audit-background-task | medium | resolved | 5/5 | 34/34 | 11 | 2 |
| cache-invalidated-before-commit | hard | resolved | 1/1 | 38/38 | 15 | 7 |
| cache-stale-after-update | medium | failed | 0/2 | 37/37 | 7 | 0 |
| cancel-no-restock | easy | failed | 0/2 | 37/37 | 3 | 0 |
| duplicate-username-500 | easy | failed | 0/2 | 37/37 | 0 | 0 |
| jwt-expiry-ignored | medium | failed | 0/2 | 37/37 | 1 | 0 |
| negative-quantity | easy | failed | 0/2 | 37/37 | 0 | 0 |
| order-idor | easy | failed | 0/1 | 38/38 | 0 | 0 |
| order-partial-commit | medium | failed | 0/2 | 37/37 | 1 | 0 |
| oversell-race | hard | failed | 0/1 | 38/38 | 2 | 0 |
| pagination-offset | easy | failed | 0/2 | 37/37 | 2 | 0 |
| password-hash-leak | easy | failed | 0/1 | 38/38 | 0 | 0 |
| product-delete-authz | easy | failed | 0/1 | 38/38 | 0 | 0 |
| redis-config | medium | failed | 1/17 | 21/22 | 2 | 0 |

## Fixer score

**753 points** (max 3250)  
Badges: Async Wrangler
