import { avatarUrl } from "@/lib/avatar";
import { authorInitials, avatarTone } from "@/lib/forum";
import styles from "./avatar.module.css";

const SIZE_CLASS = {
  xs: styles.xs,
  sm: styles.sm,
  md: styles.md,
  lg: styles.lg,
} as const;

const TONE_CLASS = {
  0: styles.tone0,
  1: styles.tone1,
  2: styles.tone2,
  3: styles.tone3,
  4: styles.tone4,
} as const;

export function Avatar({
  name,
  anonymous = false,
  ai = false,
  size = "md",
  picture,
}: {
  name?: string | null;
  anonymous?: boolean;
  ai?: boolean;
  size?: "xs" | "sm" | "md" | "lg";
  /** The member's picture key (D6). Ignored on anonymous and AI posts, which always show their badge. */
  picture?: string | null;
}) {
  if (picture && !anonymous && !ai) {
    return (
      // eslint-disable-next-line @next/next/no-img-element -- served by the API, already 256 px WebP
      <img
        className={`${styles.avatar} ${styles.picture} ${SIZE_CLASS[size]}`}
        src={avatarUrl(picture)}
        alt=""
        loading="lazy"
        decoding="async"
      />
    );
  }
  const initials = authorInitials(name, { anonymous, ai });
  const toneClass = ai
    ? styles.ai
    : anonymous
      ? styles.anon
      : TONE_CLASS[avatarTone(name ?? "member")];
  return (
    <span
      className={`${styles.avatar} ${SIZE_CLASS[size]} ${toneClass}`}
      aria-hidden="true"
    >
      {initials}
    </span>
  );
}
