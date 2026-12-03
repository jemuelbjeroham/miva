/**
 * Sign-in for sample-data mode (no backend): the same rules as the backend, in memory. The default account is
 * admin / admin; the admin adds, edits and deletes users on the Config page. Roles and console access mirror
 * policies/permissions.yaml (admin: everything; sre: SRE console + read-only operator console; operator: operator
 * console). Passwords are only compared here, never logged.
 */
import type { ConsoleAccess, ConsoleName, SessionInfo, UserCreate, UserProfile, UserRole, UserUpdate } from "../../contracts";
import { setCsrf } from "../../lib/session";
import type { AuthPort } from "../ports";

const CONSOLES: Record<UserRole, Record<ConsoleName, ConsoleAccess>> = {
  admin: { operator: "full", sre: "full", admin: "full" },
  sre: { operator: "read", sre: "full", admin: "none" },
  operator: { operator: "full", sre: "none", admin: "none" },
};

interface Account {
  profile: UserProfile;
  password: string;
  defaultPassword: boolean;
}

export class MockAuth implements AuthPort {
  private accounts = new Map<string, Account>();
  private current: string | null = null;
  private seq = 1;

  /** `signedInAs`: start already signed in with that role (component tests). */
  constructor(signedInAs: UserRole | null = null, private readonly clock: () => number = Date.now) {
    this.add({ username: "admin", display_name: "Administrator", role: "admin", password: "admin" }, true);
    if (signedInAs) {
      const name = signedInAs === "admin" ? "admin" : signedInAs === "sre" ? "sam" : "opal";
      if (signedInAs !== "admin") this.add({ username: name, display_name: name === "sam" ? "Sam Reyes" : "Opal Diaz", role: signedInAs, password: "sample-pass" }, false);
      this.current = [...this.accounts.values()].find((a) => a.profile.username === name)!.profile.id;
    }
  }

  private add(body: UserCreate, defaultPassword: boolean): UserProfile {
    const now = new Date(this.clock()).toISOString();
    const profile: UserProfile = {
      id: `USR-${String(this.seq++).padStart(4, "0")}`, username: body.username.toLowerCase(), display_name: body.display_name,
      role: body.role, email: body.email ?? null, provider: "local", disabled: false, created_at: now, updated_at: now, last_login_at: null,
    };
    this.accounts.set(profile.id, { profile, password: body.password, defaultPassword });
    return profile;
  }

  private session(a: Account): SessionInfo {
    return {
      user: structuredClone(a.profile),
      consoles: CONSOLES[a.profile.role],
      permissions: a.profile.role === "admin" ? ["*"] : [],
      csrf_token: "sample-csrf",
      expires_at: new Date(this.clock() + 8 * 3600_000).toISOString(),
      default_password: a.defaultPassword,
    };
  }

  private me_(): Account {
    const a = this.current ? this.accounts.get(this.current) : undefined;
    if (!a) throw new Error("sign in first");
    return a;
  }

  private admin(): void {
    if (this.me_().profile.role !== "admin") throw new Error("your role can't do that");
  }

  async config() {
    return { local_enabled: true, sso_enabled: false, sso_label: "Sign in with SSO" };
  }

  async me() {
    const a = this.current ? this.accounts.get(this.current) : undefined;
    if (!a) return null;
    setCsrf("sample-csrf");
    return this.session(a);
  }

  async login(username: string, password: string) {
    const a = [...this.accounts.values()].find((x) => x.profile.username === username.trim().toLowerCase());
    if (!a || a.password !== password || a.profile.disabled) throw new Error("wrong username or password");
    a.profile.last_login_at = new Date(this.clock()).toISOString();
    this.current = a.profile.id;
    setCsrf("sample-csrf");
    return this.session(a);
  }

  async logout() {
    this.current = null;
    setCsrf(null);
  }

  async changePassword(current: string, next: string) {
    const a = this.me_();
    if (a.password !== current) throw new Error("the current password is wrong");
    if (next.length < 8) throw new Error("use at least 8 characters");
    a.password = next;
    a.defaultPassword = false;
  }

  async wsTicket() {
    return null; // sample mode: the scripted voice needs no ticket
  }

  ssoUrl() {
    return "#/signin?error=sso_unavailable";
  }

  async users() {
    this.admin();
    return [...this.accounts.values()].map((a) => structuredClone(a.profile)).sort((a, b) => a.username.localeCompare(b.username));
  }

  async createUser(body: UserCreate) {
    this.admin();
    if ([...this.accounts.values()].some((a) => a.profile.username === body.username.toLowerCase())) {
      throw new Error(`the username '${body.username}' is taken`);
    }
    if (body.password.length < 8) throw new Error("use at least 8 characters for the password");
    return structuredClone(this.add(body, false));
  }

  private admins(without: string): number {
    return [...this.accounts.values()].filter((a) => a.profile.role === "admin" && !a.profile.disabled && a.profile.id !== without).length;
  }

  async updateUser(id: string, body: UserUpdate) {
    this.admin();
    const a = this.accounts.get(id);
    if (!a) throw new Error("no such user");
    const demoting = body.role && body.role !== "admin" && a.profile.role === "admin";
    const disabling = body.disabled === true && !a.profile.disabled;
    if (id === this.current && (demoting || disabling)) throw new Error("you can't remove your own admin role or disable yourself");
    if ((demoting || disabling) && this.admins(id) === 0) throw new Error("this is the last admin: make someone else an admin first");
    if (body.display_name) a.profile.display_name = body.display_name;
    if (body.role) a.profile.role = body.role;
    if (body.email !== undefined) a.profile.email = body.email || null;
    if (body.disabled !== undefined && body.disabled !== null) a.profile.disabled = body.disabled;
    if (body.password) {
      if (body.password.length < 8) throw new Error("use at least 8 characters for the password");
      a.password = body.password;
      a.defaultPassword = false;
    }
    a.profile.updated_at = new Date(this.clock()).toISOString();
    return structuredClone(a.profile);
  }

  async deleteUser(id: string) {
    this.admin();
    const a = this.accounts.get(id);
    if (!a) throw new Error("no such user");
    if (id === this.current) throw new Error("you can't delete your own account");
    if (a.profile.role === "admin" && this.admins(id) === 0) throw new Error("this is the last admin: make someone else an admin first");
    this.accounts.delete(id);
  }
}
