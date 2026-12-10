local modifiers = {"ctrl", "alt", "cmd"}
local bundle = "com.openai.codex"
local previous
local run = 0
local timer

local function focusCodex()
  local front = hs.application.frontmostApplication()
  if front and front:bundleID() ~= bundle then previous = front end
  return hs.application.launchOrFocusByBundleID(bundle)
end

hs.hotkey.bind(modifiers, "c", function()
  run = run + 1
  local front = hs.application.frontmostApplication()
  if front and front:bundleID() == bundle then
    if previous and previous:isRunning() then previous:activate() else front:hide() end
  else
    focusCodex()
  end
end)

local function normalizeLabel(value)
  if type(value) ~= "string" then return "" end
  return value:gsub("\194\160", " "):gsub("\226\128\175", " "):gsub("%s+", " "):match("^%s*(.-)%s*$")
end

-- The composer and its menus are near the end of the accessibility tree.
local function controls(window, model)
  local ui = {}
  local function visit(el)
    local role = el.AXRole
    if role == "AXPopUpButton" then
      local title = normalizeLabel(el.AXTitle)
      local namedEffort = false
      for _, suffix in ipairs({"Extra High", "Minimal", "Medium", "High", "Low", "None"}) do
        if title:lower():sub(-#suffix-1) == " " .. suffix:lower() then namedEffort = true end
      end
      if namedEffort or title:match("^GPT%-") or title == "Select effort" or title == "Select model" then
        ui.trigger, ui.title = el, title
      end
    elseif role == "AXMenuItem" then
      local title = normalizeLabel(el.AXTitle)
      if title == model then ui.model = el
      elseif title == "Select model" then ui.choose = el
      elseif title == "Power" then ui.power = el end
    elseif role == "AXStaticText" then
      local value = normalizeLabel(el.AXValue)
      if type(value) == "string" and value:sub(1,#model+1) == model.." " then
        ui.level = ui.level or tonumber(value:match(", (%d+) of %d+%.$"))
      end
    end
    if ui.trigger then return end
    local children = el.AXChildren or {}
    for i = #children, 1, -1 do
      visit(children[i])
      if ui.trigger then break end
    end
  end
  visit(window)
  return ui
end

local function click(el)
  local pos, size = el.AXPosition, el.AXSize
  if not pos or not size or el.AXEnabled == false then return false end
  local point = {x=pos.x + size.w/2, y=pos.y + size.h/2}
  local old = hs.mouse.absolutePosition()
  hs.eventtap.leftClick(point)
  hs.mouse.absolutePosition(old)
  return true
end

local function supports(el, action)
  if not el.actionNames then return false end
  for _, name in ipairs(el:actionNames() or {}) do
    if name == action then return true end
  end
  return false
end

local function pressMenuItem(item)
  if item.AXEnabled == false then return "disabled" end
  if supports(item, "AXPress") then
    return item:performAction("AXPress") and "AXPress" or "AXPress rejected"
  end
  return click(item) and "click" or "no usable position"
end

local function powerAction(power, action)
  for _, child in ipairs(power.AXChildren or {}) do
    if child.AXRole == "AXSlider" and supports(child, action) then return child end
  end
  if supports(power, action) then return power end
end

local function focusComposer(window)
  local function find(el)
    if el.AXRole == "AXTextArea" and el.AXEnabled ~= false and el.AXEditable ~= false then
      return el
    end
    local children = el.AXChildren or {}
    for i = #children, 1, -1 do
      local input = find(children[i])
      if input then return input end
    end
  end
  local input = window and find(window)
  if not input then return false end
  input:setAttributeValue("AXFocused", true)
  return input.AXFocused == true
end

-- A callback reports actual completion of the asynchronous UI steps.
-- Keep the existing menu-selection logic shared by URL requests and hotkeys.
local function preset(model, effort, level, report, capture)
  run = run + 1
  local token, attempts, pressed, seenFrontmost = run, 0, nil, false
  local powerFocus
  local menuActions = {}
  local menuMethod
  local function pressMenu(action, item)
    local previous = menuActions[action]
    if previous and (previous.count >= 3 or attempts - previous.at < 4) then return end
    menuMethod = pressMenuItem(item)
    menuActions[action] = {at=attempts, count=previous and previous.count+1 or 1}
  end
  local function emit(phase, detail, ui)
    local observation = {model=model, effort=effort, attempt=attempts,
      title=ui and ui.title, level=level, observedLevel=ui and ui.level, action=pressed, menuMethod=menuMethod,
      powerFocused=ui and ui.power and ui.power.AXFocused,
      powerActions=ui and ui.power and ui.power.actionNames and ui.power:actionNames()}
    print("Codex preset: " .. phase .. " — " .. detail)
    if report then report(phase, detail, observation) end
  end
  local function fail(detail)
    emit("failed", detail)
    hs.alert.show("Codex: " .. detail)
  end
  local step
  local function schedule()
    timer = hs.timer.doAfter(0.18, function()
      local ok, err = pcall(step)
      if not ok then fail("Preset error: " .. tostring(err)) end
    end)
  end
  emit("running", "Waiting for Codex focus")
  focusCodex()
  step = function()
    if run ~= token then fail("Preset interrupted by another shortcut"); return end
    attempts = attempts + 1
    local app = hs.application.get(bundle)
    if not app or not app:isFrontmost() then
      if seenFrontmost then fail("Codex lost focus during preset selection")
      elseif attempts < 24 then schedule()
      else fail("Codex did not become frontmost") end
      return
    end
    seenFrontmost = true
    local ax = hs.axuielement.applicationElement(app)
    ax:setAttributeValue("AXManualAccessibility", true)
    ax:setAttributeValue("AXEnhancedUserInterface",true)
    local window = ax.AXFocusedWindow or ax.AXMainWindow or (ax.AXWindows or {})[1]
    local ui = window and controls(window, model) or {}
    if capture and model == "" and ui.title then
      for _, suffix in ipairs({"Extra High", "Minimal", "Medium", "High", "Low", "None"}) do
        if ui.title:lower():sub(-#suffix-1) == " " .. suffix:lower() then
          model, effort = ui.title:sub(1, -#suffix-2), suffix
          ui = controls(window, model)
          break
        end
      end
      if model == "" then fail("Cannot capture this model's reasoning control before switching"); return end
    end
    local action
    if not ui.power or ui.level ~= powerFocus then powerFocus = nil end
    if capture and ui.power and ui.level then
      level = ui.level
      hs.eventtap.keyStroke({}, "escape", 0, app)
      emit("verified_ui", "Original preset captured", ui)
      return
    elseif ui.model then
      action = "model"
      pressMenu(action, ui.model)
    elseif ui.power then
      if not ui.level then
        action = "choose"
        if ui.choose then pressMenu(action, ui.choose) end
      elseif ui.level == level then
        action = "close"
        if pressed ~= action then hs.eventtap.keyStroke({}, "escape", 0, app) end
      else
        local increase = ui.level < level
        local axAction = increase and "AXIncrement" or "AXDecrement"
        local target = powerAction(ui.power, axAction)
        action = "power"..ui.level
        if pressed ~= action then
          if target and target:performAction(axAction) then
            -- A new level must be observed before another adjustment.
          elseif not powerFocus then
            ui.power:setAttributeValue("AXFocused",true)
            powerFocus = ui.level
            action = "focus-power"..ui.level
          elseif ui.power.AXFocused == true or ax.AXFocusedUIElement == ui.power then
            hs.eventtap.keyStroke({}, increase and "right" or "left", 0, app)
          else
            action = "focus-power"..ui.level
          end
        end
      end
    elseif not capture and ui.title and ui.title:lower() == (model.." "..effort):lower() then
      if not focusComposer(window) then
        if attempts < 24 then schedule()
        else fail("Model selected, but could not focus the chat input") end
        return
      end
      emit("verified_ui", "Active composer shows " .. ui.title, ui)
      hs.alert.show(ui.title)
      return
    elseif ui.trigger then
      action = "open"
      if pressed ~= action then click(ui.trigger) end
    end
    if action ~= pressed then
      pressed = action
      emit("running", "UI step: " .. (action or "controls not found"), ui)
    end
    if attempts < 24 then schedule()
    else
      emit("failed", "Could not confirm " .. model .. " " .. effort .. "; last action: " .. tostring(pressed), ui)
      hs.alert.show("Codex: Could not confirm " .. model .. " " .. effort)
    end
  end
  schedule()
end

local presets = {
  ["1"]={"GPT-6 Astra","Extra High",4},
  ["2"]={"GPT-6 Astra","Medium",2},
  ["3"]={"GPT-6.2 Sol","Medium",2},
}
local function apply(key, report)
  local values = presets[key]
  if not values then return false, "Unknown preset key" end
  preset(values[1], values[2], values[3], report)
  return true
end
for key, _ in pairs(presets) do
  hs.hotkey.bind(modifiers,key,nil,function() apply(key) end)
end
local function applyValues(values, report)
  if type(values) ~= "table" or type(values.model) ~= "string" or #values.model > 120
      or type(values.effort) ~= "string" or type(values.level) ~= "number"
      or values.level < 1 or values.level > 10 or values.level % 1 ~= 0 then
    return false, "Invalid captured preset"
  end
  preset(values.model, values.effort, values.level, report)
  return true
end
local function capture(report)
  preset("", "", 0, report, true)
  return true
end
-- AX text can live in Description/Help or be split into child text nodes.
local function resumeQueue(report)
  run = run + 1
  local token, attempts = run, 0
  local function normalize(value)
    if type(value) ~= "string" then return "" end
    return value:gsub("\194\160", " "):gsub("%s+", " "):match("^%s*(.-)%s*$"):lower()
  end
  local phrase = "queue paused because you interrupted"
  local function scan(window)
    local visited, candidates, labels = 0, {}, {}
    local function visit(el, depth)
      visited = visited + 1
      if visited > 15000 or depth > 100 then error("Queue UI tree exceeds scan limit") end
      local own, parts, buttons = {}, {}, {}
      for _, key in ipairs({"AXTitle", "AXValue", "AXDescription", "AXHelp"}) do
        local value = normalize(el[key])
        if value ~= "" then own[#own+1] = value end
      end
      local direct = table.concat(own, " ")
      local banner = direct:find(phrase, 1, true) ~= nil
      for _, child in ipairs(el.AXChildren or {}) do
        local info = visit(child, depth+1)
        parts[#parts+1] = info.text
        banner = banner or info.banner
        for _, button in ipairs(info.buttons) do buttons[#buttons+1] = button end
      end
      local childText = normalize(table.concat(parts, " "))
      banner = banner or childText:find(phrase, 1, true) ~= nil
      if el.AXRole == "AXButton" then
        local isResume = normalize(el.AXTitle)=="resume" or normalize(el.AXDescription)=="resume"
          or normalize(el.AXValue)=="resume" or childText=="resume"
        if isResume then buttons = {el}; labels[#labels+1] = "Resume" end
      end
      if banner and #buttons == 1 then
        candidates[#candidates+1] = {button=buttons[1], depth=depth}
      end
      -- Aggregate leaf text only: repeated container descriptions must not
      -- prevent matching text split across neighbouring AXStaticText nodes.
      return {text=#parts > 0 and childText or direct, banner=banner, buttons=buttons}
    end
    local result=visit(window,0)
    table.sort(candidates,function(a,b) return a.depth>b.depth end)
    local candidate=candidates[1]
    if candidate and candidates[2] and candidate.depth==candidates[2].depth and candidate.button~=candidates[2].button then
      error("Multiple paused queues found; refusing ambiguous Resume")
    end
    return candidate and candidate.button, {visited=visited,bannerMatched=result.banner,resumeButtons=#labels,attempt=attempts}
  end
  local step
  step=function()
    local ok, err=pcall(function()
      if run ~= token then error("Queue scan interrupted by another preset") end
      attempts=attempts+1
      local app=hs.application.get(bundle)
      if not app or not app:isFrontmost() then error("Codex lost focus during queue scan") end
      local ax=hs.axuielement.applicationElement(app)
      ax:setAttributeValue("AXManualAccessibility",true)
      ax:setAttributeValue("AXEnhancedUserInterface",true)
      local window=ax.AXFocusedWindow or ax.AXMainWindow or (ax.AXWindows or {})[1]
      if not window then error("Codex window unavailable") end
      local button, observation=scan(window)
      if button and button.AXEnabled ~= false then
        if not click(button) then error("Resume button has no usable position") end
        observation.resumeClicked=true
        report("verified_ui","Resume clicked next to interruption banner; awaiting turn start",observation)
        return
      end
      if attempts < 20 then
        timer=hs.timer.doAfter(0.2,step)
      else
        observation.resumeClicked=false
        report("verified_ui","Queue scan finished without a click; see bannerMatched/resumeButtons",observation)
      end
    end)
    if not ok then report("failed",tostring(err),{attempt=attempts,resumeClicked=false}) end
  end
  timer=hs.timer.doAfter(0.2,step)
  return true
end
return { apply = apply, applyValues = applyValues, capture = capture, resumeQueue = resumeQueue, version = 5 }
