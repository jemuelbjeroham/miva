"""The call audio client (miva_phone.audio): which calls stream, the socket protocol, reconnects, and the VM's
PipeWire / WirePlumber drop-ins. No PipeWire, no network: fake pipes and an in-memory socket."""

import asyncio
import re
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

import httpx
from miva_contracts.call_audio import CallAudioEnd, CallAudioFlush, CallAudioHello, CallAudioReady, parse_control
from miva_contracts.events import CloudEvent
from miva_phone.audio.calls import CallTracker, EdgeCallEvents, LiveCall, parse_sse
from miva_phone.audio.client import CallAudioClient, CallStream
from miva_phone.audio.pipes import play_cmd, record_cmd

DEPLOY = Path(__file__).parents[1] / "deploy"
NOW = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)
SUBJ = "call/c-0123456789ab"


def ev(kind: str, subject: str = SUBJ, seq: int = 1, **data) -> CloudEvent:
    return CloudEvent(id=f"e-{kind}-{seq}", source="/miva/phone-edge", type=f"com.miva.{kind}.v1", subject=subject,
                      time=NOW, seq=seq, data={"call_id": "c-0123456789ab", "line": "call1", **data})  # fmt: skip


# ----------------------------------------------------------------------------------------------- which calls stream


def test_a_call_streams_from_active_until_it_ends():
    t = CallTracker()
    assert t.apply(ev("call.dialing")) is None
    assert t.apply(ev("call.alerting", seq=2)) is None
    kind, call = t.apply(ev("call.active", seq=3))
    assert kind == "start" and call == LiveCall(SUBJ, "call1", "outgoing")
    assert t.apply(ev("call.held", seq=4)) is None and t.apply(ev("call.resumed", seq=5)) is None
    assert t.apply(ev("call.ended", seq=6)) == ("stop", None) and t.live == {}


def test_the_party_travels_with_the_call():
    t = CallTracker()
    t.apply(ev("call.incoming", number="+919845000001", name="Asha Rao"))
    call = t.apply(ev("call.active", seq=2))[1]
    assert (call.number, call.name, call.direction) == ("+919845000001", "Asha Rao", "incoming")


def test_an_incoming_call_is_marked_incoming_and_a_missed_call_never_streams():
    t = CallTracker()
    t.apply(ev("call.incoming"))
    assert t.apply(ev("call.active", seq=2))[1].direction == "incoming"
    t2 = CallTracker()
    t2.apply(ev("call.incoming", subject="call/c-aaaaaaaaaaaa"))
    assert t2.apply(ev("call.missed", subject="call/c-aaaaaaaaaaaa", seq=2)) is None and t2.live == {}


def test_a_snapshot_keeps_only_calls_still_up():
    old = [ev("call.active", "call/c-111111111111"), ev("call.ended", "call/c-111111111111", 2)]
    t = CallTracker.from_events([*old, ev("call.dialing", seq=1), ev("call.active", seq=2)])
    assert list(t.live) == [SUBJ]


def test_sse_lines():
    assert parse_sse(["id: e1", "event: com.miva.call.active.v1", 'data: {"a": 1}']) == ("e1", '{"a": 1}')


# ----------------------------------------------------------------------------------------------- a call's stream


class FakePipes:
    def __init__(self, frames: int = 3, frame: int = 640) -> None:
        self.to_read = [bytes([i]) * frame for i in range(frames)]
        self.written: list[bytes] = []
        self.flushes = self.closes = 0
        self.started = False

    async def start(self):
        self.started = True

    async def read(self, n):
        if self.to_read:
            return self.to_read.pop(0)
        await asyncio.sleep(3600)

    async def write(self, pcm):
        self.written.append(pcm)

    async def flush(self):
        self.flushes += 1

    async def close(self):
        self.closes += 1


class FakeSocket:
    def __init__(self, incoming: list) -> None:
        self.sent: list = []
        self.incoming: asyncio.Queue = asyncio.Queue()
        for m in incoming:
            self.incoming.put_nowait(m)

    async def send(self, m):
        self.sent.append(m)

    def __aiter__(self):
        return self

    async def __anext__(self):
        m = await self.incoming.get()
        if m is None:
            raise StopAsyncIteration
        return m


def connector(sockets: list, seen: list):
    @asynccontextmanager
    async def connect(url, headers):
        seen.append((url, headers))
        s = sockets.pop(0)
        if isinstance(s, Exception):
            raise s
        yield s

    return connect


async def no_sleep(_):
    return None


def make_stream(sockets, seen, pipes):
    call = LiveCall(SUBJ, "call1", "outgoing")
    return CallStream(call, url="ws://miva/phone/call-audio", token="tok", connect=connector(sockets, seen),
                      pipes=lambda: pipes, backoff_max_s=0.01)  # fmt: skip


async def test_hello_first_then_the_callers_audio_up_and_mivas_voice_down_until_miva_ends():
    pipes = FakePipes()
    ws = FakeSocket([CallAudioReady(session_id="s1", agent="sample").model_dump_json(), b"\x01" * 960,
                     CallAudioFlush().model_dump_json(), b"\x02" * 960])  # fmt: skip
    seen: list = []
    s = make_stream([ws], seen, pipes)
    task = asyncio.create_task(s.run())
    for _ in range(50):
        await asyncio.sleep(0.01)
        if len(pipes.written) == 2 and s.frames_up == 3:
            break
    ws.incoming.put_nowait(CallAudioEnd(reason="agent").model_dump_json())
    await asyncio.wait_for(task, 2)
    hello = parse_control(ws.sent[0])
    assert isinstance(hello, CallAudioHello) and (hello.call_id, hello.subject) == ("call1", SUBJ)
    assert hello.direction == "outgoing"
    assert [m for m in ws.sent[1:] if isinstance(m, bytes)] == [bytes([i]) * 640 for i in range(3)]
    assert pipes.written == [b"\x01" * 960, b"\x02" * 960] and pipes.flushes == 1 and pipes.closes == 1
    assert seen == [("ws://miva/phone/call-audio", {"Authorization": "Bearer tok"})]
    assert s.connects == 1, "MIVA ended the session: no reconnect"


async def test_the_call_ending_sends_end_and_stops():
    pipes = FakePipes(frames=0)
    ws = FakeSocket([])
    s = make_stream([ws], [], pipes)
    task = asyncio.create_task(s.run())
    await asyncio.sleep(0.05)
    s.stop.set()
    await asyncio.wait_for(task, 2)
    assert isinstance(parse_control(ws.sent[-1]), CallAudioEnd) and pipes.closes == 1


async def test_miva_wss_unreachable_then_back_during_the_call():
    pipes = FakePipes(frames=0)
    ws = FakeSocket([None])  # connects, then MIVA closes the socket: reconnect while the call lasts
    ws2 = FakeSocket([CallAudioEnd().model_dump_json()])
    s = make_stream([OSError("refused"), ws, ws2], [], pipes)
    await asyncio.wait_for(s.run(), 5)
    assert s.connects == 2


# ----------------------------------------------------------------------------------------------- the client


async def test_the_client_starts_and_stops_a_stream_per_call():
    started: list[LiveCall] = []

    class Stub:
        def __init__(self, call):
            self.call, self.stop = call, asyncio.Event()
            started.append(call)

        async def run(self):
            await self.stop.wait()

    items = [[ev("call.dialing"), ev("call.active", seq=2)], ev("call.dtmf_sent", seq=3), ev("call.ended", seq=4)]

    async def events():
        for i in items:
            yield i
            await asyncio.sleep(0.01)

    c = CallAudioClient(events, Stub)  # type: ignore[arg-type]
    await c.run()
    assert [x.subject for x in started] == [SUBJ] and c.streams == {}


async def test_edge_events_snapshot_then_live_stream():
    recent = [ev("call.active").model_dump(mode="json")]
    live = ev("call.ended", seq=2)

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.headers["authorization"] == "Bearer edge"
        if req.url.path == "/events/recent":
            return httpx.Response(200, json=recent)
        body = f"id: {live.id}\ndata: {live.model_dump_json()}\n\n"
        return httpx.Response(200, content=body.encode(), headers={"content-type": "text/event-stream"})

    src = EdgeCallEvents("http://edge", "edge", transport=httpx.MockTransport(handler), sleep=no_sleep)
    out = []
    async for item in src.follow():
        out.append(item)
        if len(out) == 2:
            break
    assert isinstance(out[0], list) and out[0][0].type.endswith("call.active.v1")
    assert out[1].id == live.id and src.last_id == live.id


# ----------------------------------------------------------------------------------------------- the VM's wiring


def test_pipewire_streams_never_fall_back_to_a_sound_card():
    rec = " ".join(record_cmd("pw-record", "miva_in", 16000))
    play = " ".join(play_cmd("pw-play", "miva_out", 24000))
    assert "--target miva_in" in rec and "stream.capture.sink = true" in rec and "node.dont-fallback = true" in rec
    assert "--target miva_out" in play and "node.dont-fallback = true" in play and "--raw" in play


def test_wireplumber_wires_every_call_to_the_virtual_devices():
    wp = DEPLOY / "wireplumber"
    lua = (wp / "scripts" / "miva-call-routing.lua").read_text()
    assert '{ pattern = "bluez_input.*", class = "Stream/Output/Audio", target = "miva_in" }' in lua
    assert '{ pattern = "bluez_output.*", class = "Stream/Input/Audio", target = "miva_out" }' in lua
    assert '"target.object"' in lua and '"node-added"' in lua
    conf = (wp / "60-miva-call-routing.conf").read_text()
    assert "name = miva-call-routing.lua, type = script/lua" in conf and "custom.miva-call-routing = required" in conf
    assert "state.restore-target = false" in conf, "a remembered target must never override the routing"
    pw = (DEPLOY / "pipewire" / "60-miva-call-audio.conf").read_text()
    assert pw.count("support.null-audio-sink") == 2 and '"miva_in"' in pw and '"miva_out"' in pw
    assert pw.count("priority.session        = 0") == 2, "never the VM's default device"
    address = re.compile(r"([0-9A-Fa-f]{2}[:_]){5}[0-9A-Fa-f]{2}")
    assert not any(address.search(x) for x in (lua, conf, pw)), "no Bluetooth address in the repo"


def test_the_vm_is_a_hands_free_unit_only():
    """No A2DP: the phone's media audio must never reach the VM or MIVA, only calls."""
    hfp = (DEPLOY / "wireplumber" / "60-miva-hfp-only.conf").read_text()
    assert "bluez5.roles = [ hfp_hf ]" in hfp and "a2dp_sink =" not in hfp


async def test_taking_the_call_on_the_handset_stops_miva_without_hanging_up():
    started, t = [], [0.0]

    class Stub:
        def __init__(self, call):
            self.call, self.stop = call, asyncio.Event()
            started.append(call)

        async def run(self):
            await self.stop.wait()

    c = CallAudioClient(lambda: None, Stub, clock=lambda: t[0])  # type: ignore[arg-type]
    await c.handle([ev("call.dialing"), ev("call.active", seq=2)])
    audio_idle = CloudEvent(id="a1", source="/miva/phone-edge", type="com.miva.audio.transport_changed.v1",
                            subject="audio", time=NOW, seq=1, data={"state": "idle"})  # fmt: skip
    await c.handle(audio_idle)
    assert SUBJ in c.streams, "idle in the call's first seconds is the link settling, not the handset"
    t[0] = 5.0
    await c.handle(audio_idle)
    assert c.streams == {} and SUBJ in c.on_handset
    await c.handle([ev("call.dialing"), ev("call.active", seq=2)])  # a snapshot after a reconnect
    assert c.streams == {} and len(started) == 1, "MIVA never rejoins a call the owner took"
    await c.handle(ev("call.ended", seq=3))
    assert SUBJ not in c.on_handset
