import { describe, expect, it } from "vitest";
import {
  contentSecurityPolicyReportOnly,
  securityHeaders,
} from "./security-headers";

const ORIGINS = {
  apiUrl: "https://api.example.run.app/v1",
  supabaseUrl: "https://project.supabase.co",
};

const directive = (policy: string, name: string) =>
  policy
    .split("; ")
    .find((d) => d.startsWith(`${name} `))
    ?.split(" ")
    .slice(1);

describe("securityHeaders", () => {
  const headers = Object.fromEntries(
    securityHeaders(ORIGINS).map((h) => [h.key, h.value]),
  );

  it("sends the hardening headers", () => {
    expect(headers["Strict-Transport-Security"]).toBe(
      "max-age=63072000; includeSubDomains",
    );
    expect(headers["X-Content-Type-Options"]).toBe("nosniff");
    expect(headers["Referrer-Policy"]).toBe("strict-origin-when-cross-origin");
    expect(headers["X-Frame-Options"]).toBe("DENY");
    for (const feature of ["camera", "microphone", "geolocation"])
      expect(headers["Permissions-Policy"]).toContain(`${feature}=()`);
  });

  it("enforces only directives that cannot block a page resource", () => {
    expect(headers["Content-Security-Policy"]).toBe(
      "frame-ancestors 'none'; base-uri 'self'; object-src 'none'",
    );
  });

  it("names the report endpoint for report-to", () => {
    expect(headers["Reporting-Endpoints"]).toBe('csp="/api/csp-report/"');
  });
});

describe("contentSecurityPolicyReportOnly", () => {
  it("allows the API and Supabase origins, not their paths", () => {
    const policy = contentSecurityPolicyReportOnly(ORIGINS);
    expect(directive(policy, "connect-src")).toEqual([
      "'self'",
      "https://api.example.run.app",
      "https://project.supabase.co",
    ]);
    expect(directive(policy, "img-src")).toContain(
      "https://api.example.run.app",
    );
    expect(directive(policy, "frame-src")).toEqual(["'none'"]);
    expect(policy).not.toContain("vercel.live");
  });

  it("keeps the enforced directives so the report covers the whole policy", () => {
    const policy = contentSecurityPolicyReportOnly(ORIGINS);
    expect(directive(policy, "frame-ancestors")).toEqual(["'none'"]);
    expect(directive(policy, "object-src")).toEqual(["'none'"]);
  });

  it("sends violation reports to /api/csp-report/", () => {
    const policy = contentSecurityPolicyReportOnly(ORIGINS);
    expect(directive(policy, "report-uri")).toEqual(["/api/csp-report/"]);
    expect(directive(policy, "report-to")).toEqual(["csp"]);
  });

  it("allows the vercel.live toolbar on preview builds only", () => {
    const policy = contentSecurityPolicyReportOnly({
      ...ORIGINS,
      preview: true,
    });
    expect(directive(policy, "script-src")).toContain("https://vercel.live");
    expect(directive(policy, "frame-src")).toEqual(["https://vercel.live"]);
  });

  it("builds without origins (local builds without env)", () => {
    expect(
      directive(contentSecurityPolicyReportOnly({}), "connect-src"),
    ).toEqual(["'self'"]);
  });
});
