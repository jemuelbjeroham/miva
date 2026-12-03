/**
 * What the HTTP and socket adapters need from the sign-in, without depending on React: the session's CSRF token
 * (sent as X-CSRF-Token on every change; the session cookie itself is httpOnly and never visible here), and a way to
 * get a one-minute ticket for the voice agent's sockets. The auth provider (state/auth.tsx) fills these in.
 */
type TicketFn = (console: "operator" | "sre") => Promise<string | null>;

let csrf: string | null = null;
let ticketFn: TicketFn = async () => null;

export function setCsrf(token: string | null): void {
  csrf = token;
}

export function csrfToken(): string | null {
  return csrf;
}

export function setTicketProvider(fn: TicketFn): void {
  ticketFn = fn;
}

/** A ticket for the voice / chat socket of this console, or null (sign-in off, sample data). */
export function wsTicket(console: "operator" | "sre"): Promise<string | null> {
  return ticketFn(console);
}

/** The backend said the session is gone (401): the app goes back to the sign-in page. */
export const SIGNED_OUT_EVENT = "miva:signed-out";

export function signalSignedOut(): void {
  if (typeof window !== "undefined") window.dispatchEvent(new Event(SIGNED_OUT_EVENT));
}
