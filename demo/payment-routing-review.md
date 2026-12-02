## Payment on-call routing replay

The first two changes test whether the payment page keeps its on-call receiver.

| Proposed change | Page receivers before | Page receivers after | Alerts checked | Alerts losing on-call | Gate |
| --- | --- | --- | ---: | ---: | --- |
| Stop after the audit copy | `payments-audit`, `payments-oncall` | `payments-audit` | 2 | 1 | Fail |
| Retire the audit copy | `payments-audit`, `payments-oncall` | `payments-oncall` | 2 | 0 | Pass |

The warning kept `payments-triage` in both comparisons.

### Changes that keep the same receiver names

| Proposed change | Payment page | Payment warning |
| --- | --- | --- |
| Remove the on-call notification webhook | Fail · `webhook_configs` fell from 1 to 0 | Pass · `payments-triage` |
| Add an overlapping on-call route | Fail · `payments-oncall` matched twice, up from once | Pass · `payments-triage` |

When both changes ship together, 1 of 2 alerts fails. The payment page loses its webhook and matches `payments-oncall` twice. The warning passes.

Replacing the destination keeps one webhook on `payments-oncall`. The integration count check passes. The webhook target check fails for the payment page because its original destination is gone. The warning passes.

Setting `send_resolved: false` keeps the firing notification on the same `payments-oncall` webhook. The page loses its configured recovery notification. The warning still passes.

### Start with an Alertmanager API snapshot

`retire-audit.yml` matched the recorded receivers for both alerts in `alerts.api.json`. The prepared fixture, `api-capture.json`, keeps only `alertname` and `severity`. Replaying it against `stop.yml` sends the page only to `payments-audit` and the warning to `payments-triage`.

### Reduce a Grafana webhook to routing labels

`grafana-capture.json` retains `alertname`, `cluster`, `severity` from `grafana.webhook.json` and drops `pod`, `tenant`. The payment page matches `payments-oncall` once under `retire-audit.yml` and twice under `overlap.yml`. The warning still matches `payments-triage` once. See `grafana-replay.json` for both alerts.

### Check the receiver recorded in a delivered webhook

`oncall-delivery.webhook.json` records two alerts sent to `payments-oncall`. `baseline.yml` matches both alerts to `payments-audit` and `payments-oncall`, so it passes the recorded receiver check. Trying `stop.yml` as the historical baseline fails because both alerts match only `payments-audit`. No fixture is written for that attempt.

`delivery-capture.json` keeps both alerts. When `stop.yml` is the proposed change, both lose `payments-oncall`. See `delivery-replay.json` for each alert’s receiver sets.
