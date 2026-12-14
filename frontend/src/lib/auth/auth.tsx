import React, { createContext, useContext, useState, useEffect, useCallback } from "react";
import { api, clearStoredSession, REFRESH_TOKEN_KEY, SESSION_ENDED_EVENT } from "@/lib/api/client";

type LoginPayload = {
  token: string;
  userId: string;
  organizationId: string;
  role: string;
  refreshToken?: string | null;
};

type AuthContextType = {
  token: string | null;
  userId: string | null;
  organizationId: string | null;
  role: string | null;
  login: (payload: LoginPayload) => void;
  logout: () => void;
};

const AuthContext = createContext<AuthContextType | null>(null);

export const AuthProvider = ({ children }: { children: React.ReactNode }) => {
  const [token, setToken] = useState<string | null>(null);
  const [userId, setUserId] = useState<string | null>(null);
  const [organizationId, setOrganizationId] = useState<string | null>(null);
  const [role, setRole] = useState<string | null>(null);

  useEffect(() => {
    const t = localStorage.getItem("VITE_CURRENT_USER_TOKEN");
    const u = localStorage.getItem("VITE_CURRENT_USER_ID");
    const o = localStorage.getItem("VITE_CURRENT_USER_ORG");
    const r = localStorage.getItem("VITE_CURRENT_USER_ROLE");
    if (t) setToken(t);
    if (u) setUserId(u);
    if (o) setOrganizationId(o);
    if (r) setRole(r);
  }, []);

  const resetState = useCallback(() => {
    setToken(null);
    setUserId(null);
    setOrganizationId(null);
    setRole(null);
  }, []);

  // The API client ends the session when the refresh token is rejected; other
  // tabs signing out (or in) are mirrored through the storage event.
  useEffect(() => {
    const onEnded = () => resetState();
    const onStorage = (e: StorageEvent) => {
      if (e.key !== "VITE_CURRENT_USER_TOKEN") return;
      if (e.newValue) setToken(e.newValue);
      else resetState();
    };
    window.addEventListener(SESSION_ENDED_EVENT, onEnded);
    window.addEventListener("storage", onStorage);
    return () => {
      window.removeEventListener(SESSION_ENDED_EVENT, onEnded);
      window.removeEventListener("storage", onStorage);
    };
  }, [resetState]);

  const login = (payload: LoginPayload) => {
    localStorage.setItem("VITE_CURRENT_USER_TOKEN", payload.token);
    if (payload.refreshToken) localStorage.setItem(REFRESH_TOKEN_KEY, payload.refreshToken);
    else localStorage.removeItem(REFRESH_TOKEN_KEY);
    localStorage.setItem("VITE_CURRENT_USER_ID", payload.userId);
    localStorage.setItem("VITE_CURRENT_USER_ORG", payload.organizationId);
    localStorage.setItem("VITE_CURRENT_USER_ROLE", payload.role);
    setToken(payload.token);
    setUserId(payload.userId);
    setOrganizationId(payload.organizationId);
    setRole(payload.role);
  };
  const logout = () => {
    // Revoke server-side first: it reads the stored tokens synchronously.
    void api.auth.logout();
    clearStoredSession();
    resetState();
  };

  return <AuthContext.Provider value={{ token, userId, organizationId, role, login, logout }}>{children}</AuthContext.Provider>;
};

export const useAuth = () => {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used within AuthProvider");
  return ctx;
};
