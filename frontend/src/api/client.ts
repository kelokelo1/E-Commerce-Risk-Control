import axios from "axios";
import { notify } from "./notify";

export const TOKEN_KEY = "rc_access_token";

export const api = axios.create({
  baseURL: "/api/v1",
  timeout: 60000,
});

api.interceptors.request.use((config) => {
  const token = localStorage.getItem(TOKEN_KEY);
  if (token) config.headers.Authorization = `Bearer ${token}`;
  return config;
});

api.interceptors.response.use(
  (resp) => resp,
  (error) => {
    const status = error?.response?.status;
    const payload = error?.response?.data;
    const msg =
      payload?.error?.message ||
      payload?.detail?.[0]?.msg ||
      payload?.detail ||
      error.message ||
      "请求失败";
    if (status === 401) {
      localStorage.removeItem(TOKEN_KEY);
      if (!location.pathname.startsWith("/login")) {
        location.href = "/login";
      }
    }
    // 403 等权限错误交给调用方展示，这里只做一次轻提示
    if (status && status !== 401) {
      notify.error(typeof msg === "string" ? msg : "请求失败");
    }
    return Promise.reject(error);
  }
);

export function apiErrorMessage(error: unknown): string {
  const e = error as any;
  const payload = e?.response?.data;
  if (payload?.error?.message) {
    const detail = payload.error.detail;
    if (Array.isArray(detail) && detail.length) {
      const fields = detail
        .slice(0, 3)
        .map((d: any) => (typeof d === "string" ? d : d.msg || JSON.stringify(d)))
        .join("；");
      return `${payload.error.message}（${fields}）`;
    }
    return payload.error.message;
  }
  if (Array.isArray(payload?.detail)) {
    return payload.detail.map((d: any) => `${(d.loc || []).join(".")}: ${d.msg}`).join("；");
  }
  return e?.message || "请求失败";
}
