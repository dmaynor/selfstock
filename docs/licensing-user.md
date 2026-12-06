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
regardless of tier.
