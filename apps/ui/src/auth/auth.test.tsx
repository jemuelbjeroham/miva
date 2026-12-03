import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";
import { MockAuth } from "../adapters/mock/mockAuth";
import { App, allowedRoute } from "../App";
import { AdaptersProvider } from "../state/adapters";
import { testAdapters } from "../testing/mockAdapters";

afterEach(() => {
  window.location.hash = "";
});

function renderApp(auth = new MockAuth(), hash = "#/sre") {
  window.location.hash = hash;
  const adapters = testAdapters({ auth });
  render(
    <AdaptersProvider adapters={adapters}>
      <App />
    </AdaptersProvider>,
  );
  return { adapters, auth };
}

async function signIn(username: string, password: string) {
  await userEvent.type(await screen.findByLabelText("Username"), username);
  await userEvent.type(screen.getByLabelText("Password"), password);
  await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
}

describe("sign-in", () => {
  it("shows the sign-in page first, refuses a wrong password, then opens the console", async () => {
    const { adapters } = renderApp();
    expect(await screen.findByRole("heading", { name: "Sign in to MIVA" })).toBeTruthy();
    expect((screen.getByRole("button", { name: "Sign in with SSO" }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText("SSO is not set up for this MIVA yet.")).toBeTruthy();
    await signIn("admin", "nope");
    expect((await screen.findByRole("alert")).textContent).toMatch(/wrong username or password/);
    await userEvent.clear(screen.getByLabelText("Password"));
    await userEvent.type(screen.getByLabelText("Password"), "admin");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("navigation", { name: "Account" })).toBeTruthy();
    expect(screen.getByText(/default password/)).toBeTruthy(); // the bootstrap admin is asked to change it
    expect(JSON.stringify(adapters.logs.records)).not.toMatch(/"admin","password"|nope/); // never the password
  });

  it("sends each role to its own consoles", () => {
    const op = (c: string) => ({ operator: "full", sre: "none", admin: "none" })[c] as "full" | "none";
    const sre = (c: string) => ({ operator: "read", sre: "full", admin: "none" })[c] as "full" | "read" | "none";
    expect(allowedRoute({ page: "sre" }, op)).toEqual({ page: "operator" });
    expect(allowedRoute({ page: "admin" }, sre)).toEqual({ page: "sre" });
    expect(allowedRoute({ page: "operator" }, sre)).toEqual({ page: "operator" });
  });

  it("an SRE sees the operator console read-only", async () => {
    renderApp(new MockAuth("sre"), "#/operator");
    expect(await screen.findByRole("region", { name: "Multiview wall" })).toBeTruthy();
    expect(screen.getByText(/Read-only: your role can watch the operator console/)).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Config" })).toBeNull();
    expect(screen.getByRole("link", { name: "Operator console (view)" })).toBeTruthy();
  });

  it("an operator never reaches the SRE console", async () => {
    renderApp(new MockAuth("operator"), "#/sre");
    expect(await screen.findByRole("region", { name: "Multiview wall" })).toBeTruthy();
    expect(screen.queryByRole("link", { name: "SRE console" })).toBeNull();
  });

  it("signing out brings the sign-in page back", async () => {
    renderApp(new MockAuth("admin"));
    await userEvent.click(await screen.findByRole("button", { name: "Sign out" }));
    expect(await screen.findByRole("heading", { name: "Sign in to MIVA" })).toBeTruthy();
  });
});

describe("config: user management", () => {
  it("the admin adds, edits and deletes a user, with the backend's guards", async () => {
    const auth = new MockAuth("admin");
    const { adapters } = renderApp(auth, "#/admin");
    const section = await screen.findByRole("region", { name: "User management" });
    await userEvent.click(within(section).getByRole("button", { name: "Add user" }));
    const form = screen.getByRole("form", { name: "Add a user" });
    await userEvent.type(within(form).getByLabelText("Username"), "sam");
    await userEvent.type(within(form).getByLabelText("Name"), "Sam Reyes");
    await userEvent.selectOptions(within(form).getByLabelText("Role"), "sre");
    await userEvent.type(within(form).getByLabelText("Password"), "short");
    await userEvent.click(within(form).getByRole("button", { name: "Add user" }));
    expect((await within(form).findByRole("alert")).textContent).toMatch(/at least 8/);
    await userEvent.type(within(form).getByLabelText("Password"), "-enough-now");
    await userEvent.click(within(form).getByRole("button", { name: "Add user" }));
    expect(await screen.findByText("Sam Reyes")).toBeTruthy();

    await userEvent.click(screen.getByRole("button", { name: "Edit sam" }));
    const edit = screen.getByRole("form", { name: "Edit sam" });
    await userEvent.selectOptions(within(edit).getByLabelText("Role"), "operator");
    await userEvent.click(within(edit).getByRole("button", { name: "Save changes" }));
    await waitFor(async () => expect((await auth.users()).find((u) => u.username === "sam")?.role).toBe("operator"));

    expect((screen.getByRole("button", { name: "Delete admin" }) as HTMLButtonElement).disabled).toBe(true); // not yourself
    await userEvent.click(screen.getByRole("button", { name: "Delete sam" }));
    await userEvent.click(screen.getByRole("button", { name: "Confirm delete sam" }));
    await waitFor(() => expect(screen.queryByText("Sam Reyes")).toBeNull());
    const events = adapters.logs.records.map((r) => r.event);
    expect(events).toEqual(expect.arrayContaining(["users.created", "users.updated", "users.deleted"]));
    expect(JSON.stringify(adapters.logs.records)).not.toMatch(/enough-now/);
  });

  it("is not reachable for an SRE", async () => {
    renderApp(new MockAuth("sre"), "#/admin");
    expect(await screen.findByRole("navigation", { name: "Account" })).toBeTruthy();
    expect(screen.queryByRole("region", { name: "User management" })).toBeNull();
  });
});
