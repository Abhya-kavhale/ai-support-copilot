import type { Metadata } from "next";
import "./globals.css";
import { AuthProvider } from "../lib/auth";
import Nav from "../components/Nav";

export const metadata: Metadata = {
  title: "AI Support Copilot",
  description: "Multi-tenant AI customer support platform — tickets, RAG copilot, agents with human approval.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
        <AuthProvider>
          <Nav />
          <main className="container">{children}</main>
        </AuthProvider>
      </body>
    </html>
  );
}
