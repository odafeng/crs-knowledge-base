// Maintainer shortcuts shown on /account/ to admins only; the role check lives in the dashboard.
export const ADMIN_LINKS = [
  { href: "/admin/comments/", label: "留言審核" },
  { href: "/admin/forum/", label: "論壇審核" },
  { href: "/admin/surgeons/", label: "醫師審核" },
  { href: "/admin/stats/", label: "每週活動" },
  { href: "/admin/newsroom/", label: "Newsroom 未上架" },
  { href: "/admin/news-events/", label: "新聞待審" },
] as const;
