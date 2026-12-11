"""Call forms: code reads each value the voice proposes, says exactly what is still to ask, and refuses a submit
while anything required is missing; the call's console view shows the form; a submitted form is kept; a cue with a
form switches the voice to fill_report / submit_report only. The form here is a made-up example (the real ones are
local rules, never in the repo). No model."""

from fastapi.testclient import TestClient
from miva_contracts.call_audio import ReportEntry, ReportUpdate
from miva_voice.phone.cues import CueBook, CueRule, CueTemplate
from miva_voice.phone.forms import UNKNOWN, FormSpec, FormState, form_instructions
from miva_voice.phone.reporter import MemoryReporter
from miva_voice.phone.server import PhoneDeps, create_app
from miva_voice.phone.session import CallSession
from miva_voice.phone.store import MemoryCallStore

from .test_phone_cues import CUE, on_a_line, play
from .test_phone_turn_taking import agent_with, settle, start, stop
from .test_phone_wss import AUTH, cfg, hello

SIDE = {"kind": "choice", "options": ["N", "S"], "aliases": {"up": "N", "down": "S"}, "required": True}
SPEC = FormSpec.model_validate({
    "id": "fault_report", "title": "Fault report", "fields": [
        {"id": "urgent", "label": "Urgent", "kind": "yes_no", "required": True},
        {"id": "rack", "label": "Rack", "kind": "numbers", "min": 1, "max": 9, "required": True},
        {"id": "ports", "label": "Ports", "kind": "numbers", "min": 1, "required": True},
        {"id": "side", "label": "Side", **SIDE},
        {"id": "name", "label": "Name", "kind": "text", "required": True},
        {"id": "since", "label": "Since", "kind": "text", "ask_once": True},
        {"id": "notes", "label": "Notes", "kind": "text"},
    ],
})  # fmt: skip


def fill(form: FormState, **values: str):
    return form.status(form.fill(list(values.items())))


def test_values_are_read_by_code_and_the_voice_hears_exactly_what_to_ask_next():
    f = FormState(SPEC)
    r = fill(f, rack="3 and 5", side="the up side", name="Asha")
    assert f.values == {"rack": "3, 5", "side": "N", "name": "Asha"}, "numbers as a list; an alias becomes its option"
    assert r.ask_next == ["Urgent", "Ports", "Since (optional: 'not known' is fine)"] and not r.complete
    r = fill(f, rack="12", ports="none", urgent="maybe", side="up or down", colour="red")
    assert f.values["rack"] == "3, 5", "an invalid answer never replaces a good one"
    assert set(r.unclear) == {"Rack", "Ports", "Urgent", "Side"} and r.not_in_form == ["colour"]
    assert "outside" in r.unclear["Rack"] and "which one" in r.unclear["Side"]
    r = fill(f, urgent="Yes, it is", ports="port 7", side="down")
    assert (
        f.values["urgent"] == "yes"
        and f.values["side"] == "S"
        and r.ask_next == ["Since (optional: 'not known' is fine)"]
    )
    r = fill(f, since="no idea")
    assert f.values["since"] == UNKNOWN and r.ask_next == []
    assert not r.complete and "Rack" in r.unclear, "a rejected answer to a filled field stays open until cleared up"
    r = fill(f, rack="5")
    assert f.values["rack"] == "5" and r.complete and r.next and "read" in r.next.lower()


def test_a_submit_is_refused_until_complete_and_a_later_change_needs_confirming_again():
    f = FormState(SPEC)
    fill(f, urgent="no", rack="1", ports="2", side="N")
    r = f.submit()
    assert not r.ok and not f.submitted and r.ask_next == ["Name", "Since (optional: 'not known' is fine)"]
    fill(f, name="Sam", since="about ten minutes ago")
    assert f.submit().submitted and f.view().submitted
    fill(f, ports="2, 4")
    assert not f.submitted, "corrected after submitting: read back and submit again"
    fill(f, ports="2, 4")
    assert f.submit().submitted


def test_the_voice_is_told_the_form_from_the_rule():
    text = form_instructions(SPEC)
    assert "[rack] Rack: number(s), digits (1-9); REQUIRED" in text
    assert (
        "[side] Side: N / S; up = N, down = S; REQUIRED" in text and "[since] Since: text; optional, ask once" in text
    )


def test_miva_wss_fills_the_calls_form_shows_it_and_keeps_a_submitted_one():
    store, reporter = MemoryCallStore(), MemoryReporter()
    app = create_app(cfg(agent="sample"), PhoneDeps(agent=lambda: None, store=store, reporter=reporter))
    with TestClient(app) as c:
        session = CallSession("PCA-F", hello("incoming", name="Asha Rao"), reporter)
        app.state.calls["PCA-F"] = session
        body = ReportUpdate(session_id="PCA-F", entries=[ReportEntry(field="rack", value="4")]).model_dump()
        assert (
            c.post("/phone/calls/PCA-F/report", json=body, headers=AUTH).json()["error"]
            == "there is no form on this call"
        )
        session.start_form(FormState(SPEC))
        r = c.post("/phone/calls/PCA-F/report", json=body, headers=AUTH).json()
        assert r["ok"] and "Urgent" in r["ask_next"] and session.view.report.fields[1].value == "4"
        sub = c.post("/phone/calls/PCA-F/report", json={"session_id": "PCA-F", "submit": True}, headers=AUTH).json()
        assert not sub["ok"] and store.reports == []
        rest = {"urgent": "yes", "ports": "1", "side": "S", "name": "Asha", "since": "not sure"}
        entries = [{"field": k, "value": v} for k, v in rest.items()]
        c.post("/phone/calls/PCA-F/report", json={"session_id": "PCA-F", "entries": entries}, headers=AUTH)
        sub = c.post("/phone/calls/PCA-F/report", json={"session_id": "PCA-F", "submit": True}, headers=AUTH).json()
        assert sub["submitted"] and store.reports[0].report.submitted and store.reports[0].party == "Asha Rao"
        assert c.post("/phone/calls/PCA-F/report", json=body).status_code == 401
    shown = [f.call.report for f in reporter.frames if f.type == "call" and f.call.report is not None]
    assert shown[0].title == "Fault report" and shown[-1].submitted, "the console saw it fill, then submitted"


async def test_a_cue_with_a_form_gives_the_new_voice_only_the_form_and_end_call():
    agent, resp, clock, box = agent_with("gemini", True, silence_prompt_s=1000)
    rule = CueRule(id="test_menu", audio="x.wav", key="1", prompt="test_desk.local", form=SPEC)
    agent.cues = CueBook([CueTemplate(rule, CUE)])
    session, out, q, run = await start(agent, hello("outgoing", simulated=True))
    await play(q, on_a_line(CUE))
    for _ in range(50):
        if len(resp.connects) == 2:
            break
        await settle(10)
    c = resp.connects[1]
    assert set(c["tools"]) == {"end_call", "fill_report", "submit_report", "take_message"}, "never the key"
    assert "THE FORM: Fault report" in c["instructions"] and "[rack] Rack" in c["instructions"]
    assert session.form is not None and session.view.report is None, "no form on the console until it is used"
    session.report(ReportUpdate(session_id=session.session_id, entries=[ReportEntry(field="rack", value="2")]))
    assert session.view.report.title == "Fault report"
    await stop(run, q)
