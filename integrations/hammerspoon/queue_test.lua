-- Shared targeted queue operations. Production clicks require a read-only guard.
-- No Resume and no keyboard/coordinate fallback.
local M = {}

local function configuredTestChat()
  local source=debug.getinfo(1,"S").source:sub(2)
  local root=source:match("^(.*)integrations/hammerspoon/[^/]+$")
  if not root then return nil end
  local file=io.open(root..".local/test-chat-id","r")
  if not file then return nil end
  local value=file:read(128) or ""
  file:close()
  return value:match("^%s*(.-)%s*$"):lower()
end
function M.perform(action, target, report)
  local production=action=="delete_queue" or action=="stop_turn"
  local attempts, observation = 0, {}
  local pendingTask
  local function uuid(value)
    return type(value)=="string" and #value==36 and value:match("^%x+%-%x+%-%x+%-%x+%-%x+$")
  end
  local function scan(window)
    local count,candidates,stops,labels=0,{},{},{}
    local previewNodes,deleteNodes={},{}
    local function bounds(el)
      local p,s=el.AXPosition,el.AXSize
      if not p or not s or s.w<=0 or s.h<=0 then return nil end
      return {x=p.x,y=p.y,w=s.w,h=s.h}
    end
    local roles,buttons,structure,composerTextLengths,composerContentLengths={},{},{},{},{}
    local function visit(el,depth)
      count=count+1
      assert(count<=15000 and depth<=100,"AX tree exceeds scan limit")
      local role=el.AXRole or "unknown"
      roles[role]=(roles[role] or 0)+1
      if depth<=4 and #structure<80 then
        structure[#structure+1]={role=role,depth=depth,children=#(el.AXChildren or {}),
          contents=#(el.AXContents or {})}
      end
      if role=="AXTextArea" then
        local value=el.AXValue
        composerTextLengths[#composerTextLengths+1]=type(value)=="string" and #value or -1
        -- Empty contenteditable fields may expose a newline through AXValue.
        local content=type(value)=="string" and value:gsub("\194\160"," "):gsub("%s","") or nil
        composerContentLengths[#composerContentLengths+1]=content and #content or -1
      end
      local text={}
      for _,key in ipairs({"AXTitle","AXValue","AXDescription","AXHelp"}) do
        if type(el[key])=="string" then text[#text+1]=el[key] end
      end
      local own=table.concat(text," ")
      if (role=="AXButton" or role=="AXPopUpButton" or role=="AXTextArea") and #buttons<60 then
        buttons[#buttons+1]={role=role,label=(el.AXTitle or "").." | "..(el.AXDescription or ""),enabled=el.AXEnabled}
      end
      local marker=own:find(target.marker,1,true)~=nil
      if production and action=="stop_turn" then
        marker=marker or own:find(target.requestId,1,true)~=nil
      end
      -- Desktop exposes this aria-label even when the preview is line-clamped.
      -- A marker in the transcript must never select a different queued row.
      local preview=own:find("Preview queued message ",1,true)~=nil
      local queuedMarker=preview and marker
      if preview then previewNodes[#previewNodes+1]={element=el,matched=marker,rect=bounds(el)} end
      if preview and #labels<8 then labels[#labels+1]=own:sub(1,180) end
      local deletes,fragments={},{}
      for _,child in ipairs(el.AXChildren or {}) do
        local found,queued,buttons,fragment=visit(child,depth+1)
        fragments[#fragments+1]=fragment
        marker=marker or found
        queuedMarker=queuedMarker or queued
        for _,button in ipairs(buttons) do deletes[#deletes+1]=button end
      end
      local leafText=#fragments>0 and table.concat(fragments,"") or own
      assert(#leafText<=2000000,"AX text exceeds scan limit")
      if production and action=="stop_turn" then
        marker=marker or leafText:gsub("%s",""):find(target.requestId,1,true)~=nil
      end
      if el.AXRole=="AXButton" then
        for _,key in ipairs({"AXTitle","AXDescription","AXValue"}) do
          if el[key]=="Delete queued message" then deletes={el}; deleteNodes[#deleteNodes+1]=el; break end
        end
        if el.AXTitle=="Stop" or el.AXDescription=="Stop" or el.AXValue=="Stop" then stops[#stops+1]=el end
      end
      if queuedMarker and #deletes==1 then candidates[#candidates+1]={button=deletes[1],depth=depth} end
      return marker,queuedMarker,deletes,leafText
    end
    local found,queuedMarker,deletes=visit(window,0)
    observation={attempt=attempts,visited=count,markerFound=found,queueMarkerFound=queuedMarker,
      deleteButtons=#deletes,stopButtons=#stops,queuePreviews=labels,roles=roles,controls=buttons,structure=structure,composerTextLengths=composerTextLengths,composerContentLengths=composerContentLengths}
    local geometry={previews={},deletes={}}
    for _,node in ipairs(previewNodes) do geometry.previews[#geometry.previews+1]={matched=node.matched,rect=node.rect} end
    for _,node in ipairs(deleteNodes) do geometry.deletes[#geometry.deletes+1]=bounds(node) or {} end
    observation.queueGeometry=geometry
    if target.inspectOnly then return nil end
    if action=="test_delete_queue" or action=="delete_queue" then
      table.sort(candidates,function(a,b)return a.depth>b.depth end)
      if not candidates[1] or production then
        -- AX may flatten DOM rows: pair only a unique button to the right of
        -- the exact preview, with its centre inside that preview's vertical span.
        local function sameRow(preview,button)
          if not preview or not button then return false end
          local cy=button.y+button.h/2
          return button.x>=preview.x+preview.w-1 and cy>=preview.y and cy<=preview.y+preview.h
        end
        local matches={}
        for _,button in ipairs(deleteNodes) do
          local matched,foreign=false,false
          for _,node in ipairs(previewNodes) do
            if sameRow(node.rect,bounds(button)) then
              if node.matched then matched=true else foreign=true end
            end
          end
          if matched and not foreign then matches[#matches+1]=button end
        end
        observation.geometryMatches=#matches
        if #matches==1 then observation.matchMethod="row_geometry";return matches[1] end
        return nil,"No unique Delete button associated with target queue preview"
      end
      assert(not candidates[2] or candidates[2].depth~=candidates[1].depth or candidates[2].button==candidates[1].button,"Ambiguous queued message")
      return candidates[1].button
    end
    assert(action=="test_stop_turn" or action=="stop_turn","Unknown test action")
    if production and (composerContentLengths[1] or -1)~=0 then error("Сохраните и очистите черновик в Desktop, затем повторите остановку") end
    assert(#stops<=1,"Ambiguous Stop buttons")
    if #stops~=1 then return nil,"Stop button is not visible" end
    if not found and not (production and target.allowTitleGuard==true) then
      return nil,"Request marker is not visible; no alternative identity check available"
    end
    observation.identityMethod=found and "marker" or "unique_title"
    return stops[1]
  end
  local step
  step=function()
    local ok,err=pcall(function()
      attempts=attempts+1
      if production then
        assert(target and uuid(target.threadId) and uuid(target.requestId) and uuid(target.operationId),"Invalid cancellation identity")
        assert(target.marker=="[CP:"..target.requestId.."]" or target.marker=="[Codex Panel request: "..target.requestId.."]","Invalid request marker")
        assert(type(target.title)=="string" and target.title~="","Missing target chat title")
      else
        local testChat=configuredTestChat()
        assert(uuid(testChat) and testChat~="00000000-0000-0000-0000-000000000000","Set .local/test-chat-id to the dedicated test chat UUID")
        assert(target and target.threadId==testChat,"Only the dedicated test chat is allowed")
        assert(type(target.marker)=="string" and target.marker:match("^PANEL_CANCEL_TEST_[%w_%-]+$"),"Missing test marker")
      end
      assert(type(target.expiresAt)=="number" and os.time()<=target.expiresAt,"Test command expired")
      local app=hs.application.get("com.openai.codex")
      assert(app and app:isFrontmost(),"Codex must be focused on the test chat")
      local ax=hs.axuielement.applicationElement(app)
      ax:setAttributeValue("AXManualAccessibility",true)
      ax:setAttributeValue("AXEnhancedUserInterface",true)
      local window=ax.AXFocusedWindow or ax.AXMainWindow
      assert(window,"No Codex window")
      if production then assert(window.AXTitle==target.title,"Открыт другой чат; отмена не выполнена") end
      if target.inspectOnly then
        local windows={}
        for _,candidate in ipairs(ax.AXWindows or {window}) do
          scan(candidate)
          observation.title=candidate.AXTitle
          observation.focused=candidate==ax.AXFocusedWindow
          observation.main=candidate==ax.AXMainWindow
          windows[#windows+1]=observation
        end
        report("verified_ui","Read-only AX inspection; no buttons pressed",{windows=windows})
        return
      end
      local button,reason=scan(window)
      if not button then
        assert(attempts<12 and os.time()+1<target.expiresAt,reason)
        report("waiting_ui",reason,observation)
        hs.timer.doAfter(.25,step)
        return
      end
      assert(os.time()<=target.expiresAt,"Test expired during AX scan")
      assert(app:isFrontmost() and button.AXEnabled~=false,"Target is no longer available")
      local function press()
        assert(os.time()<=target.expiresAt,"Cancellation expired")
        assert(app:isFrontmost() and (ax.AXFocusedWindow or ax.AXMainWindow)==window,"Chat window changed before cancellation")
        if production then assert(window.AXTitle==target.title,"Chat changed before cancellation") end
        assert(button.AXEnabled~=false,"Cancellation button unavailable")
        local result,reason=button:performAction("AXPress")
        assert(result,"AXPress failed: "..tostring(reason))
        observation.action=action;observation.marker=target.marker
        report("verified_ui","AXPress dispatched; database confirmation still required",observation)
      end
      if production then
        local source=debug.getinfo(M.perform,"S").source:sub(2)
        local root=source:match("^(.*)/integrations/hammerspoon/[^/]+$")
        assert(root and target.guardArgs and target.guardArgs[1]==root,"Invalid cancellation guard path")
        local args={root.."/src/cancellation.py","--guard"}
        for _,value in ipairs(target.guardArgs) do args[#args+1]=value end
        args[#args+1]=observation.identityMethod or "marker"
        pendingTask=hs.task.new("/usr/bin/python3",function(code,stdout,stderr)
          local success,problem=pcall(function()
            assert(code==0 and stdout:match("^OK%s*$"),"Cancellation guard: "..(stdout or "")..(stderr or ""))
            press()
          end)
          if not success then report("failed",tostring(problem),observation) end
          pendingTask=nil
        end,args)
        assert(pendingTask and pendingTask:start(),"Cannot start cancellation guard")
      else press() end
    end)
    if not ok then report("failed",tostring(err),observation) end
  end
  -- Allow Desktop to publish newly queued messages and initialize its AX tree.
  hs.timer.doAfter(.25,step)
  return true
end
return M
