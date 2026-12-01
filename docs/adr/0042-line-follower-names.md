# ADR-0042: Record the display names of LINE official account friends

## Status
Accepted (2026-12-01). Tracked in G17 (#359). Extends the LINE broadcast of ADR-0022, which only sends messages.

## Context
The maintainer wants to know who adds the GutHub LINE official account as a friend. LINE does not hand an account its friend list. The Official Account Manager shows counts, and the follower-ids API is limited to verified or premium accounts. What every account can get is a webhook: LINE posts a `follow` event with the user's id when someone adds the account and an `unfollow` event when they block it. The profile API then returns that user's display name. A LINE id and display name are personal data, and the privacy policy did not mention LINE.

## Decision
- `POST /line/webhook` on the API refuses any call whose `X-Line-Signature` is not the HMAC-SHA256 of the raw body with the channel secret. It answers 503 when no secret is configured.
- A `follow` stores the LINE user id, the display name from the profile API and the event time in `app.line_followers`. The name is read after the webhook has answered, because LINE retries webhooks it considers slow or failed.
- An `unfollow` deletes the row. Only current friends are kept. Nothing is linked to a site account, and no individual messages are sent.
- Admins see names and times at `/admin/line/`. The API never returns LINE ids.
- Deploy gives the API service `line-channel-secret` and the existing access token only when `LINE_WEBHOOK_ENABLED=true`.
- The privacy policy now has a LINE section and lists LINE as a processor.

## Consequences
- The maintainer sees who follows the account, from the day the webhook is turned on.
- Friends who joined earlier are never recorded, unless they unfollow and follow again.
- The display name is a snapshot from the moment they followed. A later rename is not reflected.
- The API now holds the LINE access token, which until now only the broadcast job held. A bug in the API could send LINE messages.
- Turning it on needs the maintainer in four places: Secret Manager, the GitHub variable, a deploy, and the LINE webhook settings.
