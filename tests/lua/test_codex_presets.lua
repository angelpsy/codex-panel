-- Pure Lua regression tests. All Hammerspoon/UI APIs below are stubs.
-- Run in Hammerspoon Console with dofile(<absolute path to this file>).
local source = debug.getinfo(1, "S").source:sub(2)
local root = source:match("^(.*)/tests/lua/[^/]+$")
local modulePath = root .. "/integrations/hammerspoon/codex-presets.lua"
local cases = 0

local function runCase(options)
  local queue, events, hotkeys = {}, {}, {}
  local frontChecks, menu, level = 0, false, options.level or 2
  local scans = 0
  local clicks, keys = 0, 0
  local app = {}
  function app:isFrontmost()
    frontChecks = frontChecks + 1
    return options.frontmost == nil or options.frontmost(frontChecks)
  end
  function app:bundleID() return "com.openai.codex" end
  function app:hide() end
  local trigger = {AXRole="AXPopUpButton", AXTitle=options.title or "GPT-6 Astra Medium",
    AXPosition={x=0,y=0}, AXSize={w=20,h=20}}
  local input = {AXRole="AXTextArea", AXFocused=false}
  function input:setAttributeValue(key, value) self[key]=value end
  local power = {AXRole="AXMenuItem", AXTitle="Power", AXFocused=false}
  local choose, astra, submenu, presses = nil, nil, false, 0
  if options.modelMenu then
    choose = {AXRole="AXMenuItem", AXTitle="Select model"}
    function choose:actionNames() return {"AXPress"} end
    function choose:performAction(action)
      assert(action == "AXPress")
      submenu = true
      return self
    end
    astra = {AXRole="AXMenuItem", AXTitle="GPT-6 Astra", AXPosition={x=50,y=0}, AXSize={w=20,h=20}}
    function astra:actionNames() return {"AXPress"} end
    function astra:performAction(action)
      assert(action == "AXPress")
      presses = presses + 1
      submenu = false
      trigger.AXTitle = options.missedFirstPress and presses == 1 and "GPT-6 Sol Light" or "GPT-6 Astra Light"
      return self
    end
  end
  function power:setAttributeValue(key, value)
    if options.delayedPowerFocus then
      queue[#queue+1] = function() self[key] = value end
    elseif not options.refusePowerFocus then
      self[key] = value
    end
  end
  if options.directPower then
    function power:actionNames() return {"AXIncrement", "AXDecrement"} end
    function power:performAction(action)
      level = level + (action == "AXIncrement" and 1 or -1)
      return self
    end
  end
  local window = setmetatable({}, {__index=function(_, key)
    if options.crash then error("simulated AX failure") end
    if key == "AXChildren" then
      if options.resume then
        scans=scans+1
        if options.delayed and scans<4 then return {} end
        local button={AXRole="AXButton",AXTitle="Resume",AXPosition={x=0,y=0},AXSize={w=20,h=20}}
        if options.nested then button.AXTitle=""; button.AXChildren={{AXRole="AXStaticText",AXValue="Resume"}} end
        if options.noBanner then return {} end
        if options.split then return {{AXRole="AXGroup",AXChildren={{AXRole="AXStaticText",AXValue="Queue paused"},{AXRole="AXStaticText",AXValue="because you interrupted"},button}}} end
        if options.description then return {{AXRole="AXGroup",AXDescription="Queue  paused because you interrupted",AXChildren={button}}} end
        return {{AXRole="AXStaticText",AXValue="Queue paused because you interrupted"},button}
      end
      if menu then
        if options.modelMenu and submenu then return {trigger, astra} end
        if options.modelMenu and not trigger.AXTitle:find("GPT-6 Astra", 1, true) then
          return {trigger, power, choose}
        end
        return {trigger, power, {AXRole="AXStaticText", AXValue="GPT-6 Astra Power, " .. level .. " of 4."}}
      end
      return {input, trigger}
    end
  end})
  local fake = {
    application={frontmostApplication=function() return app end,
      launchOrFocusByBundleID=function() return true end, get=function() return app end},
    hotkey={bind=function(_, key, pressed, released) hotkeys[key]=released or pressed end},
    timer={doAfter=function(_, fn) queue[#queue+1]=fn; return {} end},
    axuielement={applicationElement=function()
      return {AXFocusedWindow=window, setAttributeValue=function() end}
    end},
    mouse={absolutePosition=function() return {x=0,y=0} end},
    eventtap={leftClick=function(point)
        clicks=clicks+1
        if options.modelMenu and point.x>20 then trigger.AXTitle="GPT-6 Sol Light" end
        menu=true
      end,
      keyStroke=function(_, key)
        keys=keys+1
        if key == "right" then
          if options.delayedPowerFocus then assert(power.AXFocused, "arrow sent before focus settled") end
          level=level+1
        elseif key == "escape" then
          menu=false
          trigger.AXTitle="GPT-6 Astra" .. (options.spacedLabel and " \194\160  " or " ") .. ({ "Light", "Medium", "High", "Extra High" })[level]
        end
      end},
    alert={show=function() end},
  }
  local env=setmetatable({hs=fake, print=function() end}, {__index=_G})
  local module=assert(loadfile(modulePath, "t", env))()
  assert(module.version == 5)
  local start = options.resume and module.resumeQueue or options.capture and module.capture
    or function(report) return module.apply(options.preset or "1", report) end
  assert(start(function(phase, detail, observation)
    events[#events+1]={phase=phase, detail=detail, observation=observation}
  end))
  if options.cancel then hotkeys.c() end
  local count=0
  while #queue > 0 do
    count=count+1; assert(count < 100, "unbounded retry")
    table.remove(queue, 1)()
  end
  local last=events[#events]
  assert(last.phase == options.expected, last.phase .. ": " .. last.detail)
  if options.detail then assert(last.detail:find(options.detail, 1, true), last.detail) end
  if options.expected == "verified_ui" then
    if options.resume then
      assert(last.observation.resumeClicked == not options.noBanner)
    elseif options.capture then
      assert(last.observation.model == "GPT-6 Astra" and last.observation.effort == "Medium" and last.observation.level == 2)
    else
      assert(last.observation.title == (options.preset == "2" and "GPT-6 Astra Medium" or "GPT-6 Astra Extra High"))
      assert(input.AXFocused, "chat input must be focused after model selection")
    end
  end
  cases=cases+1
  return clicks, keys, presses
end

assert(runCase({title="GPT-6 Astra Extra High", expected="verified_ui"}) == 0)
local clicks, keys=runCase({expected="verified_ui"})
assert(clicks == 1 and keys == 3, "expected open, two increments, close")
local _, refusedKeys=runCase({refusePowerFocus=true, expected="failed", detail="focus-power2"})
assert(refusedKeys == 0, "never send an arrow without Power focus")
local _, directKeys=runCase({refusePowerFocus=true, directPower=true, expected="verified_ui"})
assert(directKeys == 1, "use the accessibility action without an arrow")
local _, restoreKeys=runCase({title="GPT-6 Astra Light", level=1, preset="2",
  delayedPowerFocus=true, expected="verified_ui"})
assert(restoreKeys == 2, "restore sends one increment after focus, then closes the menu")
local menuClicks, _, modelPresses=runCase({title="GPT-6 Luna Light", level=1, preset="2",
  modelMenu=true, missedFirstPress=true, expected="verified_ui"})
assert(menuClicks == 1 and modelPresses == 2, "select Astra by AX action and recover from a mismatched model")
runCase({frontmost=function(n) return n > 2 end, expected="verified_ui"})
runCase({frontmost=function(n) return n == 1 end, expected="failed", detail="lost focus"})
runCase({frontmost=function() return false end, expected="failed", detail="did not become frontmost"})
runCase({crash=true, expected="failed", detail="simulated AX failure"})
runCase({cancel=true, expected="failed", detail="interrupted"})
local captureClicks, captureKeys=runCase({capture=true, expected="verified_ui"})
assert(captureClicks == 1 and captureKeys == 1, "capture must only open and close, never change reasoning")
assert(runCase({resume=true,expected="verified_ui"}) == 1)
assert(runCase({resume=true,noBanner=true,expected="verified_ui"}) == 0)
assert(runCase({resume=true,nested=true,split=true,expected="verified_ui"}) == 1)
assert(runCase({resume=true,description=true,expected="verified_ui"}) == 1)
assert(runCase({resume=true,delayed=true,expected="verified_ui"}) == 1)
runCase({spacedLabel=true, title="GPT-6 Astra \194\160 Medium", expected="verified_ui"})
assert(runCase({title="GPT-6 Astra \226\128\175  Extra High ", expected="verified_ui"}) == 0)
print("Codex preset tests: " .. cases .. " passed; all UI APIs mocked")
return cases
