/**
 * Sign-in over the backend's /auth/* and /admin/users routes. The session is an httpOnly cookie set by the backend;
 * this adapter only ever sees the CSRF token (kept in lib/session for every change the console makes).
 */
import type { AuthConfig, LoginRequest, PasswordChange, SessionInfo, UserCreate, UserProfile, UserUpdate, WsTicket } from "../../contracts";
import { nullLogger, type Logger } from "../../lib/log";
import { setCsrf } from "../../lib/session";
import type { AuthPort } from "../ports";
import { Http, HttpError } from "./httpAdapters";

export class HttpAuth implements AuthPort {
  private readonly http: Http;

  constructor(
    private readonly baseUrl: string,
    fetcher?: typeof fetch,
    log: Logger = nullLogger,
  ) {
    this.http = new Http(baseUrl, fetcher, log);
  }

  config(signal?: AbortSignal): Promise<AuthConfig> {
    return this.http.get("/auth/config", signal);
  }

  async me(signal?: AbortSignal): Promise<SessionInfo | null> {
    try {
      const s = await this.http.get<SessionInfo>("/auth/me", signal);
      setCsrf(s.csrf_token);
      return s;
    } catch (e) {
      if (e instanceof HttpError && e.status === 401) {
        setCsrf(null);
        return null;
      }
      throw e;
    }
  }

  async login(username: string, password: string): Promise<SessionInfo> {
    const body: LoginRequest = { username, password };
    const s = (await (await this.http.post("/auth/login", body)).json()) as SessionInfo;
    setCsrf(s.csrf_token);
    return s;
  }

  async logout(): Promise<void> {
    try {
      await this.http.post("/auth/logout", {});
    } finally {
      setCsrf(null);
    }
  }

  async changePassword(current: string, next: string): Promise<void> {
    const body: PasswordChange = { current, new: next };
    await this.http.post("/auth/password", body);
  }

  async wsTicket(console: "operator" | "sre"): Promise<string | null> {
    const t = (await (await this.http.post("/auth/ws-ticket", { console })).json()) as WsTicket;
    return t.ticket;
  }

  ssoUrl(): string {
    return `${this.baseUrl}/auth/sso/login`;
  }

  users(signal?: AbortSignal): Promise<UserProfile[]> {
    return this.http.get("/admin/users", signal);
  }

  async createUser(body: UserCreate): Promise<UserProfile> {
    return (await (await this.http.post("/admin/users", body)).json()) as UserProfile;
  }

  async updateUser(id: string, body: UserUpdate): Promise<UserProfile> {
    return (await (await this.http.request("PATCH", `/admin/users/${encodeURIComponent(id)}`, body)).json()) as UserProfile;
  }

  async deleteUser(id: string): Promise<void> {
    await this.http.request("DELETE", `/admin/users/${encodeURIComponent(id)}`);
  }
}
