"use client";
// Auth context — one place that knows who is logged in.
// The backend decides roles; this context only mirrors them so
// pages can hide buttons a role cannot use. Hiding a button is
// a convenience, never security: every route re-checks RBAC and
// answers 403, and the UI shows that error honestly.
import { createContext, useContext, useEffect, useState, type ReactNode } from "react";
import { useRouter } from "next/navigation";
import { fetchMe, getStoredUser, login as apiLogin, logout as apiLogout, type User } from "./api";

interface AuthCtx {
  user: User | null;
  loading: boolean;
  login: (email: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
}

const Ctx = createContext<AuthCtx>({ user: null, loading: true, login: async () => {}, logout: async () => {} });

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const [loading, setLoading] = useState(true);
  const router = useRouter();

  useEffect(() => {
    const stored = getStoredUser();
    if (!stored) { setLoading(false); return; }
    setUser(stored);
    // Confirm the stored session is still valid; if not, drop it.
    fetchMe().then(setUser).catch(() => setUser(null)).finally(() => setLoading(false));
  }, []);

  async function login(email: string, password: string) {
    const me = await apiLogin(email, password);
    setUser(me);
  }
  async function logout() {
    await apiLogout();
    setUser(null);
    router.push("/login");
  }
  return <Ctx.Provider value={{ user, loading, login, logout }}>{children}</Ctx.Provider>;
}

export function useAuth() {
  return useContext(Ctx);
}

// Small guard for pages: redirect to /login when logged out.
export function useRequireAuth() {
  const { user, loading } = useAuth();
  const router = useRouter();
  useEffect(() => {
    if (!loading && !user) router.replace("/login");
  }, [user, loading, router]);
  return { user, loading };
}
