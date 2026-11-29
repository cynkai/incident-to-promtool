## Alertmanager routing comparison

**Failed** under the <code>removal</code> gate. 1 of 2 alerts changed receivers. 1 lost at least one receiver.

| Config | Source | SHA-256 |
| --- | --- | --- |
| Before | <code>alertmanager.yml</code> | <code>1c7a68c20913b2f829b945e97adcccdccc4208847118f2569fe97a7b5e5eff7d</code> |
| After | <code>audit-stop.yml</code> | <code>d0a7697ee42d7497847e2ab24f17c12709067c65688915dbb5f71a8dbaf946d4</code> |

### <code>reviewed.webhook.json</code>

SHA-256 <code>6930421726e1592378b72637e4649cec3f76f260845e7428d9ef99a14e148a87</code>

| Alert | Labels | Before | After | Added | Removed | Gate |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | <code>{"alertname": "PaymentErrorsHigh", "severity": "page"}</code> | <code>"payments-oncall"</code> | <code>"payments-audit"</code> | <code>"payments-audit"</code> | <code>"payments-oncall"</code> | Fail |

### <code>edited.webhook.json</code>

SHA-256 <code>583362b46ff64f682c60c4e8a94c32165e854351111a9c02fb0c12f7e6a9b559</code>

| Alert | Labels | Before | After | Added | Removed | Gate |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | <code>{"alertname": "PaymentErrorsHigh", "severity": "warning"}</code> | <code>"payments-triage"</code> | <code>"payments-triage"</code> | — | — | Pass |
