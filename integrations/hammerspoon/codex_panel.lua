-- User-run adapter to the existing Hammerspoon preset function. No synthetic hotkey dispatch.
local M = {}
local keys = { review = "1", restore = "2", ping = "ping", capture = "capture", resume_queue = "resume_queue", test_delete_queue="test_delete_queue", test_stop_turn="test_stop_turn", delete_queue="delete_queue", stop_turn="stop_turn" }
local statusPath = hs.configdir .. "/codex-panel-status.json"
local healthPath = hs.configdir .. "/codex-panel-health.json"
local healthTimer
local function writeHealth()
    local ok, report = pcall(function()
        local apps = hs.application.applicationsForBundleID("com.openai.codex")
        local app = apps[1]
        local accessibility = hs.accessibilityState(false)
        local mods = hs.eventtap.checkKeyboardModifiers()
        return {
            version=1, time=os.time(),
            adapterReady=codexPresets ~= nil and codexPresets.version == 5
                and type(codexPresets.applyValues) == "function",
            desktopRunning=app ~= nil,
            windowAvailable=accessibility and app ~= nil and app:mainWindow() ~= nil,
            accessibility=accessibility,
            secureInput=hs.eventtap.isSecureInputEnabled(),
            modifiersHeld=not not (mods.cmd or mods.ctrl or mods.alt or mods.shift or mods.fn)
        }
    end)
    if not ok then report={version=1,time=os.time(),error=tostring(report)} end
    local file, err = io.open(healthPath .. ".tmp", "w")
    if not file then hs.printf("Codex Panel health: %s", tostring(err)); return end
    file:write(hs.json.encode(report)); file:close()
    local renamed, reason = os.rename(healthPath .. ".tmp", healthPath)
    if not renamed then hs.printf("Codex Panel health: %s", tostring(reason)) end
end
local function record(requestId, preset, phase, detail, observation, trace)
    local file, err = io.open(statusPath .. ".tmp", "w")
    if not file then error("Cannot write status: " .. tostring(err)) end
    file:write(hs.json.encode({version=7, requestId=requestId, preset=preset,
        phase=phase, detail=detail, observation=observation, trace=trace, time=os.time()}))
    file:close()
    assert(os.rename(statusPath .. ".tmp", statusPath))
end
function M.applyPreset(name, requestId)
    local key = keys[name]
    if not key then return false, "Unknown preset" end
    requestId = requestId or "manual"
    if type(requestId) ~= "string" or #requestId > 64 or not requestId:match("^[%w%-]+$") then
        return false, "Invalid request ID"
    end
    if name == "ping" then
        record(requestId, name, "dispatched", "pong: URL handler v7 is loaded; no UI action")
        return true
    end
    local function fail(message)
        record(requestId, name, "failed", message)
        return false, message
    end
    if not codexPresets or type(codexPresets.apply) ~= "function" then
        return fail("Preset function unavailable; Reload Config after installing the updated loader")
    end
    if codexPresets.version ~= 5 then
        return fail("Preset completion callback unavailable; install updated codex-presets.lua and Reload Config")
    end
    if not hs.accessibilityState() then return fail("Accessibility permission missing") end
    if hs.eventtap.isSecureInputEnabled() then return fail("Secure Input is enabled") end
    local mods = hs.eventtap.checkKeyboardModifiers()
    if mods.cmd or mods.ctrl or mods.alt or mods.shift or mods.fn then
        return fail("Release modifier keys and retry")
    end
    record(requestId, name, "received", "Calling existing preset function")
    local trace = {}
    local report = function(phase, detail, observation)
        trace[#trace+1] = {phase=phase, detail=detail, observation=observation, time=os.time()}
        record(requestId, name, phase, detail, observation, trace)
    end
    local invoke = function() return codexPresets.apply(key, report) end
    if name == "test_delete_queue" or name == "test_stop_turn" or name == "delete_queue" or name == "stop_turn" then
      local file = io.open(hs.configdir .. "/codex-panel-target.json", "r")
      if not file then return fail("Missing test target") end
      local raw=file:read("*a"); file:close()
      local target=hs.json.decode(raw)
      if not target or target.requestId~=requestId then return fail("Test target mismatch") end
      local source=debug.getinfo(M.applyPreset,"S").source:sub(2)
      invoke=function() return dofile(source:match("^(.*)/").."/queue_test.lua").perform(name,target.values,report) end
    elseif name == "resume_queue" then
      invoke = function() return codexPresets.resumeQueue(report) end
    elseif name == "capture" then
      invoke = function() return codexPresets.capture(report) end
    elseif name == "restore" then
      local file = io.open(hs.configdir .. "/codex-panel-target.json", "r")
      if file then
        local raw = file:read("*a"); file:close()
        local target = hs.json.decode(raw)
        if target and target.requestId == requestId then
          invoke = function() return codexPresets.applyValues(target.values, report) end
        elseif requestId ~= "manual" then
          return fail("Restore target request ID mismatch")
        end
      elseif requestId ~= "manual" then
        return fail("Captured restore target missing")
      end
    end
    local ok, result, err = pcall(invoke)
    if not ok then return fail(tostring(result)) end
    if not result then return fail(tostring(err)) end
    return true
end
function M.stop()
    if healthTimer then healthTimer:stop(); healthTimer=nil end
    hs.urlevent.bind("codex-panel-preset", nil)
end
hs.urlevent.bind("codex-panel-preset", function(_, params)
    print("Codex Panel URL: " .. hs.json.encode(params))
    local ok, result, err = pcall(M.applyPreset, params.preset, params.requestId or params.requestid)
    if not ok or not result then
        hs.alert.show("Codex Panel: " .. tostring(ok and err or result))
    end
end)
local ready = assert(io.open(hs.configdir .. "/codex-panel-ready.json", "w"))
ready:write(hs.json.encode({version=7, loadedAt=os.time(),
    presetFunctionAvailable=codexPresets ~= nil and type(codexPresets.apply) == "function",
    presetVersion=codexPresets and codexPresets.version}))
ready:close()
writeHealth()
healthTimer = hs.timer.doEvery(5, writeHealth)
return M
