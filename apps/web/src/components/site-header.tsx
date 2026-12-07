import Link from "next/link";
import { AccountLink } from "@/components/account";
import { ThemeToggle } from "@/components/display-settings";
import { Icon } from "@/components/reading";
import { SiteNav } from "@/components/site-nav";

export function SiteHeader() {
  return (
    <header className="site-header">
      <div className="container site-header__inner">
        <Link className="brand" href="/">
          {/* Shown at 28-30 px. Lossless WebP copies of icons/mark-96.png (tools/icons.js); next/image would only add
              an optimisation round trip. */}
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img
            className="brand__mark"
            src="/icons/mark-30.webp"
            srcSet="/icons/mark-30.webp 1x, /icons/mark-60.webp 2x, /icons/mark-96.webp 3x"
            alt=""
            width={32}
            height={32}
          />
          <span className="brand__text">
            <span className="brand__name">GutHub</span>
            <span className="brand__desc">大腸直腸外科實證更新</span>
          </span>
        </Link>
        <SiteNav />
        <div className="site-header__utils">
          <Link
            className="btn btn--quiet btn--icon"
            href="/updates/#q"
            aria-label="關鍵字搜尋消息與文獻"
            title="關鍵字搜尋"
          >
            <Icon name="search" />
          </Link>
          <ThemeToggle />
          <AccountLink />
        </div>
      </div>
    </header>
  );
}
