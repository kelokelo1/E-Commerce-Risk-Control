import { create } from "zustand";
import { TOKEN_KEY, api } from "../api/client";
import type { SessionUser } from "../types";

interface SessionState {
  user: SessionUser | null;
  loading: boolean;
  error: string | null;
  login: (username: string, password: string) => Promise<void>;
  logout: () => void;
  restore: () => Promise<void>;
  can: (permission: string) => boolean;
}

export const useSession = create<SessionState>((set, get) => ({
  user: null,
  loading: false,
  error: null,
  async login(username, password) {
    set({ loading: true, error: null });
    try {
      const { data } = await api.post("/auth/login", { username, password });
      localStorage.setItem(TOKEN_KEY, data.accessToken);
      set({ user: data.user, loading: false });
    } catch (e: any) {
      const msg = e?.response?.data?.error?.message || "登录失败";
      set({ error: msg, loading: false });
      throw e;
    }
  },
  logout() {
    localStorage.removeItem(TOKEN_KEY);
    set({ user: null });
  },
  async restore() {
    if (!localStorage.getItem(TOKEN_KEY)) return;
    try {
      const { data } = await api.get("/auth/me");
      set({ user: data });
    } catch {
      localStorage.removeItem(TOKEN_KEY);
      set({ user: null });
    }
  },
  can(permission: string) {
    return get().user?.permissions?.includes(permission) ?? false;
  },
}));
