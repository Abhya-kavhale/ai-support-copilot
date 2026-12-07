"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useAuth } from "../lib/auth";

const LINKS = [
  { href: "/dashboard", label: "Dashboard", roles: ["admin", "agent"] },
  { href: "/tickets", label: "Tickets", roles: ["admin", "agent", "customer"] },
  { href: "/copilot", label: "Copilot", roles: ["admin", "agent", "customer"] },
  { href: "/documents", label: "Documents", roles: ["admin", "agent", "customer"] },
  { href: "/agent", label: "Agent", roles: ["admin", "agent", "customer"] },
  { href: "/admin", label: "Admin", roles: ["admin", "super_admin"] },
];

export default function Nav() {
  const { user, logout } = useAuth();
  const path = usePathname();
  if (!user) return null;
  return (
    <header className="nav">
      <Link href="/dashboard" className="brand">AI Support Copilot</Link>
      <nav>
        {LINKS.filter((l) => l.roles.includes(user.role)).map((l) => (
          <Link key={l.href} href={l.href} className={path === l.href || path.startsWith(l.href + "/") ? "active" : ""}>
            {l.label}
          </Link>
        ))}
      </nav>
      <span className="who">
        {user.email} · {user.role}
        <button onClick={() => void logout()}>Log out</button>
      </span>
    </header>
  );
}
