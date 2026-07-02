# Crash notifications

WALoader distinguishes a genuine production crash from deployment and operator
activity. A notification candidate exists only when an app recorded as
`running` transitions to `failed`. Staging, installation, test, deployment,
rollback, explicit stop, and disabled notification paths do not send mail.

The configured post-start grace period suppresses early failures. Each failure
uses a stable key derived from the app and recorded failure timestamp. A unique
database constraint claims that event before external delivery, so concurrent
controller iterations call the adapter at most once. A later distinct crash
inside the configured cooldown is retained as `suppressed`.

`notifications.adapter = "null"` is the default no-op. The `corporate` adapter
accepts a function with this shape:

```python
send_mail(subject, sender, recipients, html_body)
```

The runtime wraps it with `CorporateMailAdapter`. Enabling corporate delivery
requires a sender address; if the function is not wired or raises, WALoader
records `failed` and the redacted one-line error without crashing the
controller.

Messages go only to the app's platform owner. Dynamic values are HTML-escaped,
subject newlines are removed, and body text contains no uploaded data,
credentials, or raw traceback.
