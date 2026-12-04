"""MIVA caller agent HTTP entrypoint (:8040).

- POST /calls                          PhoneCallRequest -> PhoneCallResult (bearer MEET_BOT_TOKEN: the MCP server)
- GET  /calls/{call_id}                PhoneCall: who was tried, who answered, who took it (bearer)
- POST /twilio/calls/{call_id}/status  Twilio status callback  } X-Twilio-Signature checked against the public URL
- POST /twilio/calls/{call_id}/keypad  Twilio <Gather> result  } (caller.public_url) with the auth token
- GET  /healthz

Run: make caller   (uvicorn miva_caller.main:app --port 8040)
"""

import secrets
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from miva_contracts.caller import PhoneCall, PhoneCallRequest, PhoneCallResult
from miva_observability import get_logger
from twilio.request_validator import RequestValidator

from .application import CallerApplication

log = get_logger(__name__)


def create_app(factory: Callable[[], CallerApplication] = CallerApplication) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with factory() as ca:
            app.state.ca = ca
            yield

    app = FastAPI(title="MIVA caller agent", lifespan=lifespan)

    def ca(request: Request) -> CallerApplication:
        return request.app.state.ca

    def require_token(request: Request, authorization: str = Header(default="")) -> None:
        tok = ca(request).cfg.meet_bot_token
        if tok and not secrets.compare_digest(authorization, f"Bearer {tok.get_secret_value()}"):
            raise HTTPException(status_code=401, detail="unauthorised")

    async def twilio_form(request: Request, signature: str = Header(default="", alias="X-Twilio-Signature")) -> dict:
        """Twilio's form, only if Twilio signed it (HMAC-SHA1 of the public URL + params with the auth token)."""
        cfg = ca(request).cfg
        if not (cfg.caller.public_url and cfg.twilio_auth_token):
            raise HTTPException(status_code=404, detail="webhooks are not enabled")
        form = {k: str(v) for k, v in (await request.form()).items()}
        query = f"?{request.url.query}" if request.url.query else ""
        url = cfg.caller.public_url.rstrip("/") + request.url.path + query
        if not RequestValidator(cfg.twilio_auth_token.get_secret_value()).validate(url, form, signature):
            log.warning("twilio webhook refused: bad signature", extra={"path": request.url.path})
            raise HTTPException(status_code=403, detail="bad signature")
        return form

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True}

    @app.post("/calls", dependencies=[Depends(require_token)])
    async def place(req: PhoneCallRequest, request: Request) -> PhoneCallResult:
        return await ca(request).desk.request(req)

    @app.get("/calls/{call_id}", dependencies=[Depends(require_token)])
    def get_call(call_id: str, request: Request) -> PhoneCall:
        call = ca(request).desk.get(call_id)
        if call is None:
            raise HTTPException(status_code=404, detail="no such call")
        return call

    @app.post("/twilio/calls/{call_id}/status")
    async def status(call_id: str, request: Request, form: Annotated[dict, Depends(twilio_form)]) -> Response:
        await ca(request).desk.on_status(call_id, form)
        return Response(status_code=204)

    @app.post("/twilio/calls/{call_id}/keypad")
    async def keypad(call_id: str, request: Request, form: Annotated[dict, Depends(twilio_form)]) -> Response:
        xml = await ca(request).desk.on_keypad(call_id, form)
        return Response(content=xml, media_type="application/xml")

    return app


app = create_app()
