-- MIVA call routing (WirePlumber 0.5 hook on the phone edge VM), installed by deploy/remote.sh into
-- ~/.local/share/wireplumber/scripts/ and loaded by wireplumber.conf.d/60-miva-call-routing.conf.
--
-- EVERY call is wired to MIVA: when the phone's hands-free call streams appear,
--   bluez_input.*   (Stream/Output/Audio: the caller's voice)   -> target miva_in   (MIVA's virtual speaker)
--   bluez_output.*  (Stream/Input/Audio: what the caller hears)  -> target miva_out  (MIVA's virtual mic, its monitor)
-- through the default metadata's "target.object", which WirePlumber's linking honours (find-defined-target.lua).
-- monitor.bluez.rules cannot do this: these streams are made by PipeWire's bluez5 plugin (api.bluez5.sco.*), not by
-- WirePlumber's monitor, so those rules never reach them (found on a 121 call, 2026-12-09).
-- Remembering a stream's last target is off for them (stream.rules in the .conf), so nothing overrides this.

cutils = require ("common-utils")
log = Log.open_topic ("s-miva-call-routing")

local ROUTES = {
  { pattern = "bluez_input.*", class = "Stream/Output/Audio", target = "miva_in" },
  { pattern = "bluez_output.*", class = "Stream/Input/Audio", target = "miva_out" },
}

nodes_om = ObjectManager {
  Interest { type = "node", Constraint { "node.name", "matches", "miva_*" } },
}
nodes_om:activate ()

local function route (node, r)
  local target = nodes_om:lookup { Constraint { "node.name", "=", r.target, type = "pw" } }
  local metadata = cutils.get_default_metadata_object ()
  local name = node.properties ["node.name"]
  if target == nil or metadata == nil then
    log:warning (node, "MIVA call routing: " .. r.target .. " or the default metadata is missing; " ..
        name .. " is not routed to MIVA")
    return
  end
  metadata:set (node ["bound-id"], "target.object", "Spa:Id", target.properties ["object.serial"])
  log:notice (node, "MIVA call routing: " .. name .. " -> " .. r.target)
end

for _, r in ipairs (ROUTES) do
  SimpleEventHook {
    name = "miva/call-routing/" .. r.target,
    after = "node/restore-stream",
    interests = {
      EventInterest {
        Constraint { "event.type", "=", "node-added" },
        Constraint { "media.class", "=", r.class },
        Constraint { "node.name", "matches", r.pattern },
      },
    },
    execute = function (event)
      route (event:get_subject (), r)
    end
  }:register ()
end
