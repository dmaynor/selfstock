# Licensing — User Guide

Lantern features are licensed per instance: your client has its own
license key, and the key decides which features you can use. This
guide is all most users need.

## Getting your key

Your administrator issues keys and will give you yours. A key looks
like `SSK-` followed by twelve characters. Keep it somewhere safe —
treat it like a password.

## Entering your key

Give the key to the client when you connect, in either of two ways:

```bash
# environment variable
export LANTERN_LICENSE_KEY=SSK-XXXXXX
# or on the command line
python3 -m lantern.client session --node pump-7 --license-key SSK-XXXXXX
```

## What the features mean for you

| Feature | What it lets you do |
|---|---|
| Publishing | Send telemetry and events to the server. Included in every tier. |
| Subscriptions | Receive other nodes' published messages. Included in every tier. |
| Remote configuration | Change settings (for example the sample interval) through the client. |
| History queries | Ask the server for past records — what was published, when, by whom. |
| Telemetry reporting | Send the server reports about your own client's health and performance. |

If you try to use a feature your key doesn't include, the server
refuses with a **"feature not licensed"** error. That is licensing
working as intended, not a fault: ask your administrator to add the
feature to your key, or upgrade your tier.

## Your key also sets your operating mode

Your mode is a property of your key, like the feature set, and
separate from it: a key can include every feature in either mode.

**What the modes do — in plain terms.** Your license key sets your operating mode: **secured** or **unsecured**. In secured mode, every message you exchange with the server after sign-in carries an integrity tag, and each side checks the other side's tags. A message that was altered in transit, replayed, or sent by someone who does not hold the session's key material fails the check, is rejected, and is recorded. That gives you two things: **integrity** (messages arrive as they were sent) and **authentication** (messages really come from the party that signed in). It does **not** give you confidentiality: secured mode does not encrypt your traffic, and anyone who can observe the connection can still read it — run the connection over TLS or a private network if the content itself must be private. In unsecured mode, messages are exchanged exactly as before, with no per-message integrity tag and no check: the handshake still identifies your node, but after that, nothing in the protocol itself detects a message being altered in transit. Unsecured mode is plain operation, and it is labelled as unsecured everywhere the system shows your session, so you are never in it unknowingly. Neither mode changes what your key's features let you do; the mode and the feature set are separate properties of the key.

| Mode | What you will notice |
|---|---|
| Secured | The client shows **SECURED** when you connect; messages that fail their integrity check are rejected with an "integrity check failed" error. |
| Unsecured | The client shows **UNSECURED** when you connect; operation is otherwise identical. |
| Demo | With no licensing service in play, sessions show **DEMO MODE**; demo sessions run unsecured. |

### How to tell which mode you are in

1. **The client banner.** When you connect, the client shows your
   mode — SECURED, UNSECURED, or DEMO MODE — and keeps showing it
   for the whole session.
2. **The `WELCOME` announcement and the control sites.** The
   server announces the mode in its `WELCOME` message when you
   connect, and the client and server control sites show each
   session's mode.
3. **The monitor.** The safety monitor's site lists sessions with
   their modes, so an operator can confirm which mode a session
   ran in after the fact.

### How to get a secure-mode key

You cannot switch your own mode, and no client setting changes
it. Ask your operator to add the **Secure Mode** feature to your
key. The change takes effect the next time you connect — mode
never changes in the middle of a session — and switching keys
switches mode on the next session.

### If you see integrity errors

In secured mode, an occasional "integrity check failed" error
means a message was rejected rather than applied; re-send the
request (the retry rules are unchanged). Repeated failures on a
healthy network are not normal — tell your operator; the safety
monitor also watches for them (rule S13).

## If activation fails

1. **Check the key was copied in full** — all twelve characters
   after `SSK-`, no spaces or line breaks.
2. **Check the key is yours.** A key only works for the instance it
   was issued to. A key issued for a different node will not
   activate for yours.
3. **Check the key hasn't been withdrawn.** Keys can be revoked;
   your administrator can tell you whether yours is still active
   and issue a replacement if not.
4. **If a feature stops working after working before**, your key's
   feature set may have been changed. Ask your administrator what
   your key currently includes — restoring a feature is a change
   they can make to your existing key; you do not need a new one.

## Tiers

Tier names and pricing are your administrator's business; from your
side a tier is simply the set of features in the table above that
your key includes. Everything in this guide applies the same way
regardless of tier. A tier is a feature set; operating mode is
separate from tier — your key's mode comes from whether its
feature set includes the Secure Mode feature, at any tier.
