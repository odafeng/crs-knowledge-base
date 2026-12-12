import logging
from typing import Literal, Self

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger("guthub_api.settings")

# The shortest reviewer token accepted, after surrounding whitespace is dropped (32 random URL-safe characters carry
# about 190 bits); a shorter one is treated as unset.
REVIEWER_TOKEN_MIN_LENGTH = 32


class Settings(BaseSettings):
    """Runtime configuration. Values come from GUTHUB_* environment variables; secrets are never committed.

    The identity pepper is never rotated in place: a rotation adds a new version beside the old (identity_pepper_v2).
    """

    model_config = SettingsConfigDict(env_prefix="GUTHUB_", frozen=True)

    environment: Literal["development", "test", "staging", "production"] = "development"
    # Connects as a login role granted guthub_api (supabase/README.md). Optional only for local runs without data.
    database_url: SecretStr | None = None
    # Supabase project URL (e.g. http://127.0.0.1:54321). Access tokens are verified against its Auth JWKS; without
    # it, endpoints that need a signed-in user answer 503.
    supabase_url: str | None = None
    # Browser origins allowed to call the API (JSON list). Tokens travel in the Authorization header, never cookies.
    cors_origins: list[str] = []
    # Comment posting limits per account (ADR-0017); counted in the database, so they hold across instances.
    comment_burst_limit: int = Field(default=5, ge=1)
    comment_burst_minutes: int = Field(default=10, ge=1)
    comment_daily_limit: int = Field(default=50, ge=1)
    # Like and unlike changes a reader may make per burst window (H1 #123); repeats that change nothing are free.
    comment_like_limit: int = Field(default=60, ge=1)
    # Maintenance switch for cutover and rollback (F3 #78, docs/runbook-cutover.md): every write answers 503 with
    # Retry-After while reads keep working.
    writes_paused: bool = False
    # Web Push sender (C5 #95): the VAPID private key (base64url, Secret Manager) and a contact the push services can
    # reach (mailto: or https:). Only the announce-news job needs them; the public key lives in the web build.
    vapid_private_key: SecretStr | None = None
    vapid_subject: str | None = None
    # LINE daily broadcast (G3 #114): the GutHub official account's Messaging API channel access token (Secret Manager),
    # and the site origin the message links to.
    line_channel_access_token: SecretStr | None = None
    # Who follows the account (G17): the channel secret that signs LINE's webhook calls (Secret Manager
    # line-channel-secret). Unset: the webhook answers 503 and nothing is recorded.
    line_channel_secret: SecretStr | None = None
    # Maintainer alerts for a skipped or thin LINE quota, and the Monday stats (ADR-0044). The Paper Watch
    # account (Secret Manager paper-watch-line-token and paper-watch-line-user-id), never the reader official
    # account. Unset: a skipped broadcast fails the job so the job-failure email still fires.
    maintainer_line_token: SecretStr | None = None
    maintainer_line_user_id: SecretStr | None = None
    # Profile pictures (D6 #354): the Anthropic key for the vision check every new picture passes (Secret Manager
    # anthropic-api-key). Unset: uploads answer 503 and no unchecked picture is ever stored.
    anthropic_api_key: SecretStr | None = None
    site_origin: str = "https://guthub.tw"
    # Daily comment digest email (G8 #119): the Resend API key for the guthub.tw sending domain (Secret Manager).
    resend_api_key: SecretStr | None = None
    # The content-requests Cloud Run job an admin's review or unpublish button starts (E6 #159), as
    # projects/<project>/locations/<region>/jobs/content-requests. Unset: requests wait for the job's next run.
    content_requests_job: str | None = None
    # The society's public doctor map, read to approve colorectal surgeons automatically (H10 #168). Unset: every
    # application waits for the maintainer.
    surgeon_roster_url: str | None = "https://www.crs.org.tw/zh-tw/map"
    # Approve at once when the map and a hospital mailbox match. Off until Supabase email confirmations are on: with
    # them off, an email change applies without confirming the new address, so the token's email proves nothing.
    # Turning it off stops new grants only: provisional members stay members and stay in the spot-check queue.
    surgeon_auto_approve: bool = False
    # At most this many automatic (provisional) grants per Asia/Taipei calendar day (surgeon_autoapprove.py), counted
    # from the audit rows in the database so every instance shares one count; the maintainer's approvals never count.
    # The rest wait for the maintainer. 0 turns automatic approval off. The variable is
    # GUTHUB_SURGEON_AUTO_APPROVE_DAILY_CAP (the production variable would be SURGEON_AUTO_APPROVE_DAILY_CAP, but
    # deploy.yml does not pass it yet, so production runs with this default).
    surgeon_auto_approve_daily_cap: int = Field(default=5, ge=0)
    # The HMAC keys for surgeon identity fingerprints (surgeon_identity.py), by version: identity_pepper is version 1
    # (Secret Manager identity-pepper, a random 32-byte value), identity_pepper_v2 version 2 (identity-pepper-v2).
    # Never logged. NEVER rotate a pepper in place, neither the env value nor a new version of the same Secret
    # Manager secret: fingerprints made under the old value stop matching, so every rejected, revoked or earlier
    # applicant could come back in automatically. To rotate, create the next secret (identity-pepper-v2) and keep the
    # old one set beside it; new fingerprints use the newest version, and each is compared within its own version.
    # Stored fingerprints of a version whose pepper is unset stop all automatic grants. Unset entirely: nobody is
    # granted automatically and no fingerprint is stored (ADR-0047).
    identity_pepper: SecretStr | None = None
    identity_pepper_v2: SecretStr | None = None
    # The outside reviewer's bearer token (surgeon_reviewer.py, ADR-0022): opens GET /admin/surgeon-reviewer/queue, a
    # read-only, de-identified view of the surgeon queue, and no other route; it can never write. Only from the
    # environment (Secret Manager), never in the repo or a log; surrounding whitespace is ignored. Unset, blank or
    # shorter than REVIEWER_TOKEN_MIN_LENGTH (logged once, without the value): the route answers 404. Rotate every 90
    # days: add a new random Secret Manager version, redeploy, and the old token stops working at once, since only the
    # value deployed is accepted. It also keys the hash of a caller that keeps getting 401 (reviewer_alerts.py), so a
    # rotation starts those counts again.
    reviewer_token: SecretStr | None = None
    # Natural-language search (H3 #125): the Voyage AI key (Secret Manager voyage-api-key). Unset: the endpoint
    # answers 503 and the site offers keyword search only.
    voyage_api_key: SecretStr | None = None
    # Tokens per month shared with the indexer: USD 5 at USD 0.06 per million (ADR-0022).
    search_monthly_tokens: int = Field(default=80_000_000, ge=0)
    # Below this cosine similarity a passage is not a result. Calibrated 2026-11-18 on voyage-4 with the real content:
    # questions written as sentences scored 0.50-0.66 at the top, terse keyword queries 0.39-0.44, and unrelated ones
    # (weather, restaurants, haemorrhoid care) at most 0.26; the closest wrong match seen was 0.34.
    search_min_score: float = Field(default=0.35, ge=0, le=1)
    # Searches per client address per minute on one instance (429 beyond).
    search_per_minute: int = Field(default=20, ge=1)
    # Home-page feedback (G15 #350): messages per client address per minute on one instance, and per Taiwan day across
    # the site, so a flood can neither fill the table nor the maintainer's inbox (429 beyond either).
    feedback_per_minute: int = Field(default=3, ge=1)
    feedback_daily_limit: int = Field(default=100, ge=1)
    # Messages per Taiwan day mailed to the maintainers the moment they arrive; the rest wait for the 07:30 email. Resend
    # sends at most 100 emails a day on our plan, sign-in links included, so a flood must not use them up.
    feedback_instant_limit: int = Field(default=10, ge=0)
    # Self-counted page views (ADR-0053): per client address per minute on one instance (429 beyond), per Taiwan day
    # across the site, and per visitor hash per Taiwan day (ADR-0055). Views past a daily limit are dropped without an
    # error, so a flood cannot fill the table, and counted in app.page_view_daily_drops for the daily report.
    page_views_per_minute: int = Field(default=60, ge=1)
    page_view_daily_limit: int = Field(default=20000, ge=1)
    page_view_visitor_daily_limit: int = Field(default=300, ge=1)
    # The site's on-demand revalidation route (K3 #253), called after a correction is written or removed (Q2 #397), as
    # https://guthub.tw/api/revalidate/, and its shared Bearer secret (Secret Manager revalidate-secret, the web's
    # GUTHUB_REVALIDATE_SECRET). Either unset: no call is made, and pages pick the change up within their cache TTL.
    revalidate_url: str | None = None
    revalidate_secret: SecretStr | None = None

    @property
    def identity_peppers(self) -> dict[int, str]:
        """The configured identity peppers by version; empty when none is set."""
        keys = {1: self.identity_pepper, 2: self.identity_pepper_v2}
        return {version: key.get_secret_value() for version, key in keys.items() if key is not None}

    @field_validator("reviewer_token")
    @classmethod
    def short_reviewer_token_is_unset(cls, token: SecretStr | None) -> SecretStr | None:
        value = token.get_secret_value().strip() if token is not None else ""
        if not value:
            return None
        if len(value) < REVIEWER_TOKEN_MIN_LENGTH:
            logger.warning(
                "GUTHUB_REVIEWER_TOKEN is shorter than %d characters; treated as unset, so the reviewer route answers"
                " 404",
                REVIEWER_TOKEN_MIN_LENGTH,
            )
            return None
        return token

    @model_validator(mode="after")
    def deployed_environments_need_a_database(self) -> Self:
        if self.environment in ("staging", "production") and self.database_url is None:
            raise ValueError(f"GUTHUB_DATABASE_URL is required in {self.environment}")
        return self
