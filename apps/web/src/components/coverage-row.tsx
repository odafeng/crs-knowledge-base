import Link from "next/link";
import { Status } from "@/components/reading";
import { longDate } from "@/lib/dates";
import { latestCoverage, topicPath } from "@/lib/site";

/** One row of the home page's NHI coverage board; an unknown effective date drops the date only. */
export function CoverageRow({
  row,
}: {
  row: ReturnType<typeof latestCoverage>[number];
}) {
  const effective = longDate(row.effective);
  return (
    <li>
      <Link href={topicPath(row.topic)}>{row.regimen}</Link>
      <span className="board__states">
        <Status regulator="nhi" value={row.nhi} prefix="健保 " />
        {effective && (
          <span>
            <time dateTime={row.effective}>{effective}</time>
            生效
          </span>
        )}
      </span>
      {row.rule ? (
        <a className="board__rule" href={row.rule} rel="noopener noreferrer">
          給付規定 {row.clause}
        </a>
      ) : (
        <span className="board__rule">給付規定 {row.clause}</span>
      )}
    </li>
  );
}
