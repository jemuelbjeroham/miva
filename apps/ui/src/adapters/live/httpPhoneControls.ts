/** The phone controls: GET /phone/controls, POST /phone/controls/bluetooth and /phone/controls/auto-answer. */
import type { PhoneAutoAnswerChange, PhoneBluetoothAction, PhoneControls } from "../../contracts";
import { nullLogger, type Logger } from "../../lib/log";
import type { PhoneControlsPort } from "../ports";
import { Http } from "./httpAdapters";

export class HttpPhoneControls implements PhoneControlsPort {
  private readonly http: Http;

  constructor(baseUrl: string, log: Logger = nullLogger, http?: Http) {
    this.http = http ?? new Http(baseUrl, undefined, log);
  }

  state(signal?: AbortSignal): Promise<PhoneControls> {
    return this.http.get<PhoneControls>("/phone/controls", signal);
  }

  async bluetooth(action: "connect" | "disconnect"): Promise<PhoneControls> {
    const body: PhoneBluetoothAction = { action };
    return (await (await this.http.post("/phone/controls/bluetooth", body)).json()) as PhoneControls;
  }

  async autoAnswer(enabled: boolean): Promise<PhoneControls> {
    const body: PhoneAutoAnswerChange = { enabled };
    return (await (await this.http.post("/phone/controls/auto-answer", body)).json()) as PhoneControls;
  }
}
