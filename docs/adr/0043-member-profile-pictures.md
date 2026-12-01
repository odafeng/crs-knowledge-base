# ADR-0043: Members' profile pictures, processed and checked by the API and kept in Postgres

## Status
Accepted (2026-12-01). Tracked in D6 (#354). The maintainer left the choices to Claude, which took its recommendations with one change: pictures live in Postgres, not Supabase Storage. Applies ADR-0033 (AI-only review) to pictures. Keeps ADR-0017's rule that anonymous posts reveal nothing about their author.

## Context
Members were shown only as initials on a coloured badge (`components/avatar.tsx`). A picture makes the forum feel inhabited. It also adds risks:
- EXIF location data in phone photos
- unsuitable images on a professional forum
- a picture that unmasks an anonymous post
- a Google profile photo appearing without the member choosing it

The API reaches the database only as `guthub_api`. It holds no Supabase Storage credentials, and adding them would mean a new secret and a second place where account data must be deleted.

## Decision
- **Upload.** A member uploads a JPEG, PNG or WebP of at most 2 MB (`PUT /me/avatar`). A Google sign-in can instead choose its Google picture (`POST /me/avatar/google`). The URL for that is taken only from a Google session's metadata, which a member can edit. It is fetched only from `lh3.googleusercontent.com` over HTTPS, with redirects refused. At worst a member fetches another Google picture, and it is checked like an upload. It is never used without the member asking.
- **Processing.** The API decodes the image with Pillow. It refuses anything over 25 MP from the header alone, before any pixel is decoded, and Pillow's decompression-bomb warning counts as a refusal. It crops to a centred 256 px square and re-encodes as WebP, so no EXIF or other metadata survives.
- **Check.** Before storing, a vision model (`claude-haiku-5-5`, structured output) decides whether the picture suits a professional forum. A refused picture is not stored. With no Anthropic key the upload answers 503, so an unchecked picture is never stored. Readers can still report posts as before.
- **Storage.** `app.avatars` holds the WebP (at most 64 KB), keyed by account, with a random public `key` that changes with each new picture. A trigger deletes it as soon as the account is marked deleted, and the row also cascades when the account row goes. The view and the image route both require a live account.
- **Serving.** `GET /avatars/{key}.webp` serves the picture with a one-year immutable cache.
- **Where it shows.** `app.visible_forum_posts` exposes `avatar_key` only for signed, non-AI posts. Forum payloads, `/me` and the account page carry the key, and the badge stays for anonymous and AI posts.
- **Deploy.** The API gets `anthropic-api-key` only when `AVATAR_UPLOADS_ENABLED=true`. `api-runtime` needs read access to that secret.

## Consequences
- Members can show a face or logo without the maintainer reviewing anything. Location and device data never reach the site.
- The database grows by up to 64 KB per member with a picture, and the API serves image traffic itself. Both are small at this scale. A large community would move pictures to a CDN or Storage.
- Every upload costs one small vision call. A refused picture gives the member only a general reason.
- The model can be wrong in both directions. Readers' reports and the maintainer's moderation are the fallback.
- Uploads stay off until the maintainer grants `api-runtime` the Anthropic secret and sets the variable.
- Paper comments still show no avatars. Only the forum and the account page do.
