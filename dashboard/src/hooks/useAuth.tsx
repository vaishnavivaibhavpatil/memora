import { createContext, useCallback, useContext, useState, type ReactNode } from "react";
import { memoraApi } from "../api/client";

const SESSION_KEY = "memora_dashboard_session_token";

interface AuthContextValue {
  token: string | null;
  connect: (candidateToken: string) => Promise<void>;
  disconnect: () => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [token, setToken] = useState<string | null>(() => {
    try {
      return window.sessionStorage.getItem(SESSION_KEY);
    } catch {
      return null;
    }
  });

  const connect = useCallback(async (candidateToken: string) => {
    const trimmed = candidateToken.trim();
    if (!trimmed) {
      throw new Error("Please enter a valid bearer token.");
    }
    // Validate token against the real local API before storing in sessionStorage.
    await memoraApi.getSettings(trimmed);
    setToken(trimmed);
    try {
      window.sessionStorage.setItem(SESSION_KEY, trimmed);
    } catch {
      // sessionStorage may be disabled in private contexts; keep in memory.
    }
  }, []);

  const disconnect = useCallback(() => {
    setToken(null);
    try {
      window.sessionStorage.removeItem(SESSION_KEY);
    } catch {
      // ignore storage errors
    }
  }, []);

  return (
    <AuthContext.Provider value={{ token, connect, disconnect }}>{children}</AuthContext.Provider>
  );
}

// eslint-disable-next-line react-refresh/only-export-components
export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth must be used inside AuthProvider");
  }
  return ctx;
}
