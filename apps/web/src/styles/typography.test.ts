import { readdirSync, readFileSync } from "node:fs";
import { join, relative } from "node:path";
import { describe, expect, it } from "vitest";

// Chinese typography rules (#465): tracking spreads dense CJK glyphs apart, and PingFang TC has no Bold face, so
// 700 renders as 600 on a Mac anyway while Archivo shows a fourth weight. Text below 12px is hard to read in Chinese.
const SRC = join(__dirname, "..");

function cssFiles(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) return cssFiles(path);
    return entry.name.endsWith(".css") ? [path] : [];
  });
}

/** Every line of every stylesheet, with the selector of the rule it sits in. */
const declarations = cssFiles(SRC).flatMap((file) => {
  let selector = "";
  return readFileSync(file, "utf8")
    .split("\n")
    .map((raw, i) => {
      const line = raw.trim();
      if (line.endsWith("{")) selector = line;
      return { where: `${relative(SRC, file)}:${i + 1}`, selector, line };
    });
});

describe("site typography", () => {
  it("never adds positive letter-spacing", () => {
    const tracked = declarations.filter(({ line }) =>
      /^letter-spacing:\s*(0?\.\d*[1-9]|[1-9])/.test(line),
    );
    expect(tracked.map((d) => d.where)).toEqual([]);
  });

  it("uses weights 400 to 600 only", () => {
    const heavy = declarations.filter(({ line }) =>
      /^font-weight:\s*(700|800|900|bold)/.test(line),
    );
    expect(heavy.map((d) => d.where)).toEqual([]);
  });

  it("keeps interface text at 12px or more, outside the conference map's labels", () => {
    const small = declarations.filter(({ line, selector }) => {
      const rem = /^font-size:\s*(0?\.\d+)rem/.exec(line);
      return (
        rem !== null &&
        Number(rem[1]) < 0.75 &&
        !selector.startsWith(".conf-map")
      );
    });
    expect(small.map((d) => d.where)).toEqual([]);
  });
});
